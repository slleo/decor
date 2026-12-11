"""Parallel swimlane session: schedule stages by start_at_s across lanes."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from app.core.models import DeviceId
from app.missions.completion import CompletionWatcher
from app.missions.link_watch import is_link_ok, looks_like_link_failure
from app.missions.models import MissionDoc, OnFail, OnOffline, OnTimeout, Stage
from app.missions.script_player import ScriptPlayer, device_of_script
from app.missions.timeline import (
    LaneItemSnap,
    TimelineView,
    estimate_stage_duration_s,
    lane_device_key,
    stage_lane,
    stage_start_at_s,
)
from app.scripts.engine import ScriptEngine

log = logging.getLogger("decor.mission")

EnsureOnlineFn = Callable[[DeviceId], bool]
ReadinessFn = Callable[[list[DeviceId]], tuple[bool, list[str]]]
ResolveDocFn = Callable[[Stage], dict[str, Any]]


@dataclass
class _Task:
    stage: Stage
    lane: str
    start_at: float
    duration_est: float
    status: str = "pending"  # pending|running|waiting_complete|waiting_online|done|failed|skipped|delay_after
    progress: float = 0.0
    detail: str = ""
    device: Optional[DeviceId] = None
    player: Optional[ScriptPlayer] = None
    watcher: Optional[CompletionWatcher] = None
    t_run: float = 0.0
    duration_timer: Optional[QTimer] = None
    delay_timer: Optional[QTimer] = None
    reconnect_since: float = 0.0
    reconnect_attempts: int = 0
    token: int = 0  # identity for callbacks (stable even if stage.id colliding)
    doc: Optional[dict[str, Any]] = None

class TimelineSession(QObject):
    """One mission run under timeline/swimlane semantics."""

    changed = Signal()
    finished = Signal(str)  # ok|failed|aborted
    log_line = Signal(str)
    method_started = Signal(str, str, object)
    method_stopped = Signal(str)
    relay_changed = Signal(str)
    device_event = Signal(str, str, object)

    def __init__(
        self,
        mission: MissionDoc,
        stages: list[Stage],
        hub_get: Callable[[DeviceId], Any],
        resolve_doc: ResolveDocFn,
        *,
        ensure_online: Optional[EnsureOnlineFn] = None,
        readiness: Optional[ReadinessFn] = None,
        device_io: Any = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.mission = mission
        self._get = hub_get
        self._resolve = resolve_doc
        self._ensure_online = ensure_online
        self._readiness = readiness
        self._io = device_io
        self._aborting = False
        self._emitted_finish = False
        self._t0 = time.monotonic()
        self._device_lock = bool(mission.concurrency.device_lock)
        self._busy_devices: dict[str, int] = {}  # device key → task.token
        self._busy_adapters: dict[str, int] = {}  # adapter key → task.token
        self._busy_lanes: dict[str, int] = {}  # lane → task.token

        self._tasks: list[_Task] = []
        for i, st in enumerate(stages):
            if st.skip:
                continue
            self._tasks.append(
                _Task(
                    stage=st,
                    lane=stage_lane(st),
                    start_at=stage_start_at_s(st),
                    duration_est=estimate_stage_duration_s(st),
                    token=i + 1,
                )
            )
        # motor+relay co-present ⇒ treat as shared RS485 adapter (paper3 / 共口)
        stage_devs = {
            (t.stage.device or "").strip().lower()
            for t in self._tasks
            if (t.stage.device or "").strip()
        }
        self._assume_shared_rs485 = "motor" in stage_devs and "relay" in stage_devs

        self._clock = QTimer(self)
        self._clock.setInterval(100)
        self._clock.timeout.connect(self._on_clock)
        self._ui_interval_s = 0.30
        self._last_ui_emit = 0.0
        self._reconnect = QTimer(self)
        iv_ms = int(max(0.5, float(mission.reconnect_interval_s or 3)) * 1000)
        self._reconnect.setInterval(iv_ms)
        self._reconnect.timeout.connect(self._on_reconnect_poll)

    @property
    def elapsed_s(self) -> float:
        return max(0.0, time.monotonic() - self._t0)

    def view(self) -> TimelineView:
        lanes: list[str] = []
        items: list[LaneItemSnap] = []
        span = 1.0
        for t in self._tasks:
            if t.lane not in lanes:
                lanes.append(t.lane)
            span = max(span, t.start_at + t.duration_est)
            progress = t.progress
            if t.status == "running" and t.duration_est > 0 and t.t_run:
                wall = (time.monotonic() - t.t_run) / t.duration_est
                progress = max(progress, min(0.99, wall))
            elif t.status in ("done", "failed", "skipped", "delay_after"):
                progress = 1.0 if t.status in ("done", "delay_after") else progress
            items.append(
                LaneItemSnap(
                    stage_id=t.stage.id,
                    label=t.stage.display_label,
                    lane=t.lane,
                    start_at_s=t.start_at,
                    duration_est_s=t.duration_est,
                    status=t.status,
                    progress=progress,
                    detail=t.detail,
                )
            )
        span = max(span, self.elapsed_s, 1.0)
        return TimelineView(
            elapsed_s=self.elapsed_s, span_s=span, lanes=lanes, items=items
        )

    def start(self) -> None:
        self._t0 = time.monotonic()
        self._clock.start()
        self._reconnect.start()
        self._log("timeline started")
        self._on_clock()

    def abort(self) -> None:
        self._halt("aborted")

    def _halt(self, result: str) -> None:
        if self._emitted_finish:
            return
        self._aborting = True
        self._emitted_finish = True
        self._clock.stop()
        self._reconnect.stop()
        for t in self._tasks:
            self._teardown_task(t, stop_device=True)
            if t.status in ("pending", "running", "waiting_complete", "waiting_online", "delay_after"):
                t.status = "skipped"
                t.detail = "aborted" if result == "aborted" else "stopped"
        self.finished.emit(result)

    def _log(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        self.log_line.emit(line)
        log.info("%s", msg)

    def _on_clock(self) -> None:
        if self._aborting or self._emitted_finish:
            return
        elapsed = self.elapsed_s
        dirty = False
        for t in self._tasks:
            if t.status != "pending":
                continue
            if elapsed + 1e-6 < t.start_at:
                continue
            if not self._lane_ready(t):
                if t.detail != "waiting for prior lane stage":
                    t.detail = "waiting for prior lane stage"
                    dirty = True
                continue
            if not self._device_ready(t):
                if t.detail != "waiting for device idle":
                    t.detail = "waiting for device idle"
                    dirty = True
                continue
            self._try_start(t)
            dirty = True
        now = time.monotonic()
        # 调度仍 100ms；界面快照约 300ms，状态变化则立即刷新
        if dirty or (now - self._last_ui_emit) >= self._ui_interval_s:
            self._last_ui_emit = now
            self.changed.emit()
        if self._all_terminal():
            self._finish_mission()

    def _lane_ready(self, t: _Task) -> bool:
        """Same lane: earlier tasks (by start_at, then list order) must be terminal."""
        for other in self._tasks:
            if other is t or other.lane != t.lane:
                continue
            if (other.start_at, self._tasks.index(other)) >= (
                t.start_at,
                self._tasks.index(t),
            ):
                continue
            if other.status not in ("done", "failed", "skipped"):
                return False
        holder = self._busy_lanes.get(t.lane)
        return holder is None or holder == t.token

    def _adapter_key(self, stage: Stage) -> Optional[str]:
        """Shared half-duplex adapter key for motor/relay on one RS485 port."""
        if not self._device_lock:
            return None
        dev = (stage.device or "").strip().lower()
        if dev not in ("motor", "relay"):
            return None
        port = ""
        try:
            drv = self._get(DeviceId(dev))
            if bool(getattr(drv, "simulate", False)):
                return None  # simulated devices share no physical half-duplex bus
            port = str(
                getattr(drv, "port_name", None) or getattr(drv, "port", None) or ""
            ).strip().upper()
        except Exception:
            port = ""
        if port:
            return f"rs485:{port}"
        if getattr(self, "_assume_shared_rs485", False):
            return "rs485:shared"
        return None

    def _device_ready(self, t: _Task) -> bool:
        if not self._device_lock:
            return True
        key = lane_device_key(t.stage)
        if key is not None:
            holder = self._busy_devices.get(key)
            if holder is not None and holder != t.token:
                return False
        ak = self._adapter_key(t.stage)
        if ak is not None:
            holder = self._busy_adapters.get(ak)
            if holder is not None and holder != t.token:
                return False
        return True

    def _claim_slots(self, t: _Task, *, lane: bool = True, device: bool = True) -> None:
        if lane:
            self._busy_lanes[t.lane] = t.token
        if device and self._device_lock:
            key = lane_device_key(t.stage)
            if key:
                self._busy_devices[key] = t.token
            ak = self._adapter_key(t.stage)
            if ak:
                self._busy_adapters[ak] = t.token

    def _try_start(self, t: _Task) -> None:
        stage = t.stage
        try:
            doc = self._resolve(stage)
            ScriptEngine.validate(doc)
            device = device_of_script(doc)
        except Exception as e:
            self._fail_task(t, str(e), allow_reconnect=False)
            return
        t.device = device
        t.doc = doc

        if device is not None and not self._device_online(device):
            try:
                drv = self._get(device)
                if getattr(drv, 'simulate', False):
                    pass
                else:
                    raise RuntimeError("offline")
            except:
                policy = self._on_offline(stage)
                if policy == OnOffline.WAIT_RECONNECT:
                    t.status = "waiting_online"
                    t.detail = f"{device.value} offline, waiting..."
                    t.reconnect_since = time.time()
                    t.reconnect_attempts = 0
                    self._claim_slots(t, lane=True, device=True)
                    self._log(t.detail)
                    self.changed.emit()
                    return
                if policy == OnOffline.CONTINUE:
                    t.status = "skipped"
                    t.detail = "device offline, skipping"
                    self._log(f"skipping {stage.display_label}: offline")
                    self.changed.emit()
                    if self._all_terminal():
                        self._finish_mission()
                    return
                self._fail_task(t, f"{device.value} offline", allow_reconnect=False)
                return

        if device is not None and self._readiness is not None:
            ok, bad = self._readiness([device])
            if not ok:
                detail = ",".join(bad) if bad else "not ready"
                policy = self._on_offline(stage)
                if policy == OnOffline.WAIT_RECONNECT:
                    t.status = "waiting_online"
                    t.detail = f"readiness failed ({detail})"
                    t.reconnect_since = time.time()
                    self._claim_slots(t, lane=True, device=True)
                    self.changed.emit()
                    return
                if policy == OnOffline.CONTINUE:
                    t.status = "skipped"
                    t.detail = f"readiness skip {detail}"
                    self.changed.emit()
                    if self._all_terminal():
                        self._finish_mission()
                    return
                self._fail_task(t, f"readiness check failed: {detail}", allow_reconnect=False)
                return

        player = ScriptPlayer(self._get, self)
        if self._io is not None:
            player.set_device_io(self._io)
        watcher = CompletionWatcher(self._get, self)
        if self._io is not None:
            watcher.set_device_io(self._io)
        tok = t.token
        player.finished_ok.connect(lambda _n, k=tok: self._on_script_ok(k))
        player.failed.connect(lambda err, k=tok: self._on_script_fail(k, err))
        player.progress.connect(
            lambda name, i, total, op, k=tok: self._on_progress(k, name, i, total, op)
        )
        player.method_started.connect(self.method_started.emit)
        player.method_stopped.connect(self.method_stopped.emit)
        player.relay_changed.connect(self.relay_changed.emit)
        player.device_event.connect(self.device_event.emit)
        watcher.satisfied.connect(lambda reason, k=tok: self._on_complete(k, reason))
        watcher.tick.connect(lambda detail, k=tok: self._on_watch_tick(k, detail))

        t.player = player
        t.watcher = watcher
        t.status = "running"
        t.progress = 0.0
        t.detail = "executing"
        t.t_run = time.monotonic()
        self._claim_slots(t, lane=True, device=True)

        if stage.max_duration_s and stage.max_duration_s > 0:
            dt = QTimer(self)
            dt.setSingleShot(True)
            dt.timeout.connect(lambda k=tok: self._on_timeout(k))
            dt.start(int(stage.max_duration_s * 1000))
            t.duration_timer = dt

        self._log(f"lane {t.lane} · start {stage.display_label} @ {t.start_at:.1f}s")
        try:
            player.play(doc)
        except Exception as e:
            self._fail_task(t, str(e))
        self.changed.emit()

    def _task_by_token(self, token: int) -> Optional[_Task]:
        for t in self._tasks:
            if t.token == token:
                return t
        return None

    def _on_progress(
        self, token: int, name: str, i: int, total: int, op: str
    ) -> None:
        if self._emitted_finish or self._aborting:
            return
        t = self._task_by_token(token)
        if not t or t.status not in ("running", "waiting_complete"):
            return
        if total > 0:
            t.progress = min(0.99, float(i) / float(total))
        t.detail = f"{name} {i}/{total} · {op}"
        self.changed.emit()

    def _on_script_ok(self, token: int) -> None:
        if self._emitted_finish or self._aborting:
            return
        t = self._task_by_token(token)
        if not t or t.status != "running":
            return
        stage = t.stage
        # 即使没有 complete_when，也要等待设备返回 IDLE 状态
        if t.device is not None and t.watcher:
            if stage.complete_when is None:
                # 创建默认的完成条件：等待设备返回 IDLE
                # 对于 Motor/CTD/Analyzer 等异步设备，应等待 exp_end 而不仅仅是 script_done
                from app.missions.models import CompleteWhen, Condition, CompleteMode
                default_when = CompleteWhen(
                    mode=CompleteMode.ANY,
                    conditions=[
                        Condition(type="exp_end")
                    ]
                )
                t.status = "waiting_complete"
                t.detail = "waiting for device idle"
                t.watcher.start(t.device, default_when, script_done=True)
                self.changed.emit()
                return
            else:
                t.status = "waiting_complete"
                t.detail = "waiting for completion"
                t.watcher.start(t.device, stage.complete_when, script_done=True)
                self.changed.emit()
                return
        self._succeed_task(t, "script_done")

    def _on_script_fail(self, token: int, err: str) -> None:
        if self._emitted_finish or self._aborting:
            return
        t = self._task_by_token(token)
        if not t or t.status not in ("running", "waiting_complete"):
            return
        self._fail_task(t, err)

    def _on_complete(self, token: int, reason: str) -> None:
        if self._emitted_finish or self._aborting:
            return
        t = self._task_by_token(token)
        if not t or t.status != "waiting_complete":
            return
        self._succeed_task(t, reason)

    def _on_watch_tick(self, token: int, detail: str) -> None:
        if self._emitted_finish or self._aborting:
            return
        t = self._task_by_token(token)
        if t and t.status == "waiting_complete":
            t.detail = f"complete condition {detail}"
            self.changed.emit()

    def _on_timeout(self, token: int) -> None:
        if self._emitted_finish or self._aborting:
            return
        t = self._task_by_token(token)
        if not t or t.status not in (
            "running",
            "waiting_complete",
            "waiting_online",
        ):
            return
        self._log(f"lane timeout {t.stage.display_label}")
        self._teardown_task(t, stop_device=True)
        policy = t.stage.on_timeout
        if policy in (OnTimeout.STOP_THEN_ABORT, OnTimeout.ABORT):
            t.status = "failed"
            t.detail = "hard timeout"
            self._release_slots(t)
            if self.mission.on_fail == OnFail.ABORT:
                self._halt("failed")
                return
            self.changed.emit()
            if self._all_terminal():
                self._finish_mission()
            return
        t.status = "done"
        t.progress = 1.0
        t.detail = "timeout, continuing"
        self._release_slots(t)
        self.changed.emit()
        if self._all_terminal():
            self._finish_mission()

    def _succeed_task(self, t: _Task, reason: str) -> None:
        if self._emitted_finish or self._aborting:
            return
        if t.status not in ("running", "waiting_complete"):
            return
        if t.duration_timer:
            t.duration_timer.stop()
        if t.watcher:
            t.watcher.stop()
        delay = float(t.stage.delay_after_s or 0)
        self._teardown_task(t, stop_device=self._stop_device_on_success(t))
        self._log(f"lane done {t.stage.display_label} ({reason})")
        if delay > 0:
            # Keep lane/device busy so same-lane next waits (matches serial delay_after)
            t.status = "delay_after"
            t.progress = 1.0
            t.detail = f"{reason} · delay {delay:.1f}s"
            if t.delay_timer is None:
                t.delay_timer = QTimer(self)
                t.delay_timer.setSingleShot(True)
            try:
                t.delay_timer.timeout.disconnect()
            except (TypeError, RuntimeError):
                pass
            t.delay_timer.timeout.connect(lambda task=t: self._after_stage_delay(task))
            t.delay_timer.start(int(delay * 1000))
            self.changed.emit()
            return
        self._release_slots(t)
        t.status = "done"
        t.progress = 1.0
        t.detail = reason
        self.changed.emit()
        if self._all_terminal():
            self._finish_mission()

    def _stop_device_on_success(self, t: _Task) -> bool:
        """Only stop device for gated analyzer stages without script-side end/stop.

        This keeps normal timeline stages behavior unchanged while ensuring
        table-6 gated CV stages are properly stopped on complete_when.
        """
        if t.device != DeviceId.ANALYZER:
            return False
        if t.stage.complete_when is None:
            return False
        steps = ((t.doc or {}).get("steps") or []) if isinstance(t.doc, dict) else []
        ops = {str(s.get("op", "")).strip().lower() for s in steps if isinstance(s, dict)}
        return "wait_end" not in ops and "stop" not in ops

    def _after_stage_delay(self, t: _Task) -> None:
        if self._emitted_finish or self._aborting:
            return
        if t.status != "delay_after":
            return
        self._release_slots(t)
        t.status = "done"
        t.detail = (t.detail or "").split(" · delay")[0] or "done"
        if t.delay_timer:
            t.delay_timer.stop()
        self.changed.emit()
        if self._all_terminal():
            self._finish_mission()

    def _fail_task(self, t: _Task, err: str, *, allow_reconnect: bool = True) -> None:
        if self._emitted_finish or self._aborting:
            return
        if t.status in ("done", "failed", "skipped", "delay_after"):
            return
        st = None
        if t.device is not None:
            try:
                st = self._get(t.device).status
            except Exception:
                st = None
        if (
            allow_reconnect
            and self._on_offline(t.stage) == OnOffline.WAIT_RECONNECT
            and looks_like_link_failure(err, status=st)
        ):
            self._teardown_task(t, stop_device=True)
            # Keep slot ownership during reconnect (matches serial runner)
            self._claim_slots(t, lane=True, device=True)
            t.status = "waiting_online"
            t.detail = f"offline reconnect: {err}"
            t.reconnect_since = time.time()
            t.reconnect_attempts = 0
            self._log(t.detail)
            self.changed.emit()
            return
        if (
            allow_reconnect
            and self._on_offline(t.stage) == OnOffline.CONTINUE
            and looks_like_link_failure(err, status=st)
        ):
            self._teardown_task(t, stop_device=True)
            self._release_slots(t)
            t.status = "skipped"
            t.detail = f"offline skip: {err}"
            self.changed.emit()
            if self._all_terminal():
                self._finish_mission()
            return

        self._teardown_task(t, stop_device=True)
        self._release_slots(t)
        t.status = "failed"
        t.detail = err
        self._log(f"lane failed {t.stage.display_label}: {err}")
        self.changed.emit()
        if self.mission.on_fail == OnFail.ABORT:
            for other in self._tasks:
                if other is t:
                    continue
                if other.status in (
                    "pending",
                    "running",
                    "waiting_complete",
                    "waiting_online",
                    "delay_after",
                ):
                    self._teardown_task(other, stop_device=True)
                    self._release_slots(other)
                    other.status = "skipped"
                    other.detail = "aborted due to failure"
            self._halt("failed")
            return
        if self._all_terminal():
            self._finish_mission()

    def _on_reconnect_poll(self) -> None:
        if self._aborting or self._emitted_finish:
            return
        for t in list(self._tasks):
            if t.status != "waiting_online" or t.device is None:
                continue
            max_wait = self._reconnect_max(t.stage)
            if max_wait > 0 and (time.time() - t.reconnect_since) >= max_wait:
                self._fail_task(
                    t,
                    f"{t.device.value} reconnect timeout (>{max_wait:.0f}s)",
                    allow_reconnect=False,
                )
                continue
            t.reconnect_attempts += 1
            if self._ensure_online is not None:
                try:
                    self._ensure_online(t.device)
                except Exception as e:
                    log.warning("ensure_online: %s", e)
            if self._device_online(t.device):
                # Keep ownership; clock will re-start via _try_start
                t.status = "pending"
                t.detail = "reconnected, retrying"
                t.reconnect_since = 0.0
                self._log(f"reconnected · retrying {t.stage.display_label}")
            else:
                elapsed = time.time() - t.reconnect_since
                t.detail = (
                    f"waiting for {t.device.value} · attempt {t.reconnect_attempts}"
                    f" · {elapsed:.0f}s"
                )
        self.changed.emit()

    def _finish_mission(self) -> None:
        if self._emitted_finish or self._aborting:
            return
        self._emitted_finish = True
        self._clock.stop()
        self._reconnect.stop()
        failed = any(t.status == "failed" for t in self._tasks)
        self.finished.emit("failed" if failed else "ok")

    def _all_terminal(self) -> bool:
        return all(t.status in ("done", "failed", "skipped") for t in self._tasks)

    def _release_slots(self, t: _Task) -> None:
        if self._busy_lanes.get(t.lane) == t.token:
            self._busy_lanes.pop(t.lane, None)
        key = lane_device_key(t.stage)
        if key and self._busy_devices.get(key) == t.token:
            self._busy_devices.pop(key, None)
        ak = self._adapter_key(t.stage)
        if ak and self._busy_adapters.get(ak) == t.token:
            self._busy_adapters.pop(ak, None)

    def _teardown_task(self, t: _Task, *, stop_device: bool) -> None:
        if t.duration_timer:
            t.duration_timer.stop()
            t.duration_timer = None
        if t.delay_timer:
            t.delay_timer.stop()
        if t.watcher:
            try:
                t.watcher.satisfied.disconnect()
            except (TypeError, RuntimeError):
                pass
            try:
                t.watcher.tick.disconnect()
            except (TypeError, RuntimeError):
                pass
            t.watcher.stop()
        if t.player:
            try:
                t.player.finished_ok.disconnect()
            except (TypeError, RuntimeError):
                pass
            try:
                t.player.failed.disconnect()
            except (TypeError, RuntimeError):
                pass
            try:
                t.player.progress.disconnect()
            except (TypeError, RuntimeError):
                pass
            t.player.abort(emit_fail=False)
            if stop_device:
                try:
                    t.player.stop_stage_device()
                except Exception:
                    pass
            try:
                t.player.deleteLater()
            except Exception:
                pass
            t.player = None
        t.watcher = None

    def _on_offline(self, stage: Stage) -> OnOffline:
        if stage.on_offline is not None:
            return stage.on_offline
        return self.mission.on_offline

    def _reconnect_max(self, stage: Stage) -> float:
        if stage.reconnect_max_wait_s is not None:
            return max(0.0, float(stage.reconnect_max_wait_s))
        return max(0.0, float(self.mission.reconnect_max_wait_s or 0))

    def _device_online(self, did: DeviceId) -> bool:
        try:
            return is_link_ok(self._get(did).status)
        except Exception:
            return False

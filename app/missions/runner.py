from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from app.core.bus import bus
from app.core.models import DeviceId
from app.missions.completion import CompletionWatcher
from app.missions.link_watch import is_link_ok, looks_like_link_failure
from app.missions.loader import (
    load_mission,
    resolve_script_path,
    stage_to_script_doc,
)
from app.missions.models import (
    Concurrency,
    ConcurrencyMode,
    MissionDoc,
    OnFail,
    OnOffline,
    OnTimeout,
    RunState,
    Stage,
    SuiteDoc,
)
from app.missions.script_player import ScriptPlayer, device_of_script
from app.missions.timeline import TimelineView, mission_uses_timeline
from app.missions.timeline_session import TimelineSession
from app.scripts.engine import ScriptEngine
from app.scripts.jsonc import loads_jsonc

log = logging.getLogger("decor.mission")

EnsureOnlineFn = Callable[[DeviceId], bool]
ReadinessFn = Callable[[list[DeviceId]], tuple[bool, list[str]]]


@dataclass
class RunRequest:
    mission: MissionDoc
    trigger: str  # manual | schedule
    queued_at: float = field(default_factory=time.time)
    # When set, this request belongs to an expanded suite pack
    suite_name: str = ""
    suite_on_fail: Optional[OnFail] = None


@dataclass
class RunSnapshot:
    state: str = RunState.IDLE.value
    mission: str = ""
    experiment: str = ""
    trigger: str = ""
    stage_id: str = ""
    stage_index: int = 0
    stage_total: int = 0
    detail: str = ""
    queue_len: int = 0
    started_at: str = ""
    history: list[str] = field(default_factory=list)
    execution: str = "serial"
    timeline: Optional[TimelineView] = None


class MissionRunner(QObject):
    """Mission queue: serial stages or parallel timeline swimlanes."""

    status_changed = Signal(object)  # RunSnapshot
    mission_finished = Signal(str, str)  # name, result ok|failed|aborted|skipped
    log_message = Signal(str)
    # Aggregated from serial player + timeline lane players
    method_started = Signal(str, str, object)
    method_stopped = Signal(str)
    relay_changed = Signal(str)
    device_event = Signal(str, str, object)

    def __init__(
        self,
        hub_get: Callable[[DeviceId], Any],
        script_root: Path,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._get = hub_get
        self.script_root = Path(script_root)
        self._ensure_online: Optional[EnsureOnlineFn] = None
        self._readiness: Optional[ReadinessFn] = None
        self._io: Any = None
        self._queue: list[RunRequest] = []
        self._current: Optional[RunRequest] = None
        self._stages: list[Stage] = []
        self._stage_i = -1
        self._stage: Optional[Stage] = None
        self._script_doc: Optional[dict[str, Any]] = None
        self._device: Optional[DeviceId] = None
        self._locks: set[DeviceId] = set()
        self._had_failure = False
        self._started_wall = ""
        self._history: list[str] = []
        self._waiting_complete = False
        self._waiting_online = False
        self._reconnect_since = 0.0
        self._reconnect_attempts = 0
        self._aborting = False
        self._timeline: Optional[TimelineSession] = None
        self._timeline_mode = False
        self._run_seq = 0  # incremented each start/finish; rejects stale callbacks
        self._finish_armed = False  # True while a run is active until _finish_run
        self._detail = ""
        self._used_devices: set[DeviceId] = set()  # devices actually used in this mission

        self.player = ScriptPlayer(hub_get, self)
        self.watcher = CompletionWatcher(hub_get, self)
        self.player.finished_ok.connect(self._on_script_ok)
        self.player.failed.connect(self._on_script_fail)
        self.player.progress.connect(self._on_script_progress)
        self.player.method_started.connect(self.method_started.emit)
        self.player.method_stopped.connect(self.method_stopped.emit)
        self.player.relay_changed.connect(self.relay_changed.emit)
        self.player.device_event.connect(self.device_event.emit)
        self.watcher.satisfied.connect(self._on_complete)
        self.watcher.tick.connect(self._on_watch_tick)

        self._duration_timer = QTimer(self)
        self._duration_timer.setSingleShot(True)
        self._duration_timer.timeout.connect(self._on_stage_timeout)

        self._delay_timer = QTimer(self)
        self._delay_timer.setSingleShot(True)
        self._delay_timer.timeout.connect(self._after_delay)

        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._on_reconnect_tick)

    def set_device_io(self, io: Any) -> None:
        self._io = io
        self.player.set_device_io(io)
        self.watcher.set_device_io(io)

    def _serial_timeline_view(self) -> TimelineView:
        """Project classic serial run onto swimlanes for the runtime panel."""
        from app.missions.timeline import (
            LaneItemSnap,
            estimate_stage_duration_s,
            stage_lane,
            stage_start_at_s,
        )

        items: list[LaneItemSnap] = []
        lanes: list[str] = []
        cursor = 0.0
        span = 1.0
        for i, st in enumerate(self._stages):
            lane = stage_lane(st)
            if lane not in lanes:
                lanes.append(lane)
            # Prefer explicit start_at; else chain by estimates for display
            start = (
                stage_start_at_s(st)
                if st.start_at_s is not None
                else cursor
            )
            dur = estimate_stage_duration_s(st)
            if i < self._stage_i:
                status, progress, detail = "done", 1.0, "done"
            elif i == self._stage_i:
                if self._waiting_online:
                    status, progress, detail = "waiting_online", 0.2, self._detail
                elif self._waiting_complete:
                    status, progress, detail = "waiting_complete", 0.85, self._detail
                else:
                    status, progress, detail = "running", 0.35, self._detail
            else:
                status, progress, detail = "pending", 0.0, ""
            items.append(
                LaneItemSnap(
                    stage_id=st.id,
                    label=st.display_label,
                    lane=lane,
                    start_at_s=start,
                    duration_est_s=dur,
                    status=status,
                    progress=progress,
                    detail=detail,
                )
            )
            cursor = start + dur + float(st.delay_after_s or 0)
            span = max(span, cursor)
        return TimelineView(
            elapsed_s=0.0, span_s=span, lanes=lanes, items=items
        )

    def set_ensure_online(self, cb: Optional[EnsureOnlineFn]) -> None:
        """UI-thread reconnect attempt for one device; return True if link-OK."""
        self._ensure_online = cb

    def set_readiness(self, cb: Optional[ReadinessFn]) -> None:
        """Optional safety gate before starting a device stage."""
        self._readiness = cb

    @property
    def busy(self) -> bool:
        return self._current is not None

    @property
    def queue_len(self) -> int:
        return len(self._queue)

    @property
    def has_pending_work(self) -> bool:
        """True while a mission runs or anything remains queued."""
        return self.busy or bool(self._queue)

    @property
    def locks(self) -> set[DeviceId]:
        return set(self._locks)

    def snapshot(self) -> RunSnapshot:
        st = RunState.IDLE.value
        timeline_view: Optional[TimelineView] = None
        execution = "serial"
        stage_id = self._stage.id if self._stage else ""
        stage_index = self._stage_i + 1 if self._stage_i >= 0 else 0
        stage_total = len(self._stages)
        if self._current:
            execution = (
                "timeline"
                if self._timeline_mode
                or mission_uses_timeline(
                    self._current.mission.execution, self._stages
                )
                else "serial"
            )
            if self._timeline is not None:
                timeline_view = self._timeline.view()
                running = [
                    it
                    for it in timeline_view.items
                    if it.status
                    in ("running", "waiting_complete", "waiting_online")
                ]
                if any(it.status == "waiting_online" for it in timeline_view.items):
                    st = RunState.WAITING_ONLINE.value
                elif any(
                    it.status == "waiting_complete" for it in timeline_view.items
                ):
                    st = RunState.WAITING_COMPLETE.value
                else:
                    st = RunState.RUNNING.value
                if running:
                    stage_id = running[0].stage_id
                stage_index = sum(
                    1
                    for it in timeline_view.items
                    if it.status in ("done", "failed", "skipped", "running", "waiting_complete", "waiting_online")
                )
                stage_total = len(timeline_view.items)
            elif self._waiting_online:
                st = RunState.WAITING_ONLINE.value
            elif self._waiting_complete:
                st = RunState.WAITING_COMPLETE.value
            else:
                st = RunState.RUNNING.value
            if timeline_view is None and self._stages:
                timeline_view = self._serial_timeline_view()
        elif self._queue:
            st = RunState.QUEUED.value
            # Peek next so UI does not flash empty mission between items
            nxt = self._queue[0]
            return RunSnapshot(
                state=st,
                mission=nxt.mission.name,
                experiment=(nxt.mission.experiment or "").strip(),
                trigger=nxt.trigger,
                stage_id="",
                stage_index=0,
                stage_total=0,
                detail=self._detail or f"queued · remaining {len(self._queue)}",
                queue_len=len(self._queue),
                started_at="",
                history=list(self._history[-20:]),
                execution=(
                    "timeline"
                    if mission_uses_timeline(nxt.mission.execution, nxt.mission.stages)
                    else "serial"
                ),
                timeline=None,
            )
        return RunSnapshot(
            state=st,
            mission=self._current.mission.name if self._current else "",
            experiment=(
                (self._current.mission.experiment or "").strip()
                if self._current
                else ""
            ),
            trigger=self._current.trigger if self._current else "",
            stage_id=stage_id,
            stage_index=stage_index,
            stage_total=stage_total,
            detail=self._detail,
            queue_len=len(self._queue),
            started_at=self._started_wall,
            history=list(self._history[-20:]),
            execution=execution,
            timeline=timeline_view,
        )

    def _emit(self, detail: str | None = None) -> None:
        if detail is not None:
            self._detail = detail
        self.status_changed.emit(self.snapshot())

    def enqueue(
        self,
        mission: MissionDoc,
        *,
        trigger: str = "manual",
        refresh: bool = True,
        suite_name: str = "",
        suite_on_fail: Optional[OnFail] = None,
    ) -> str:
        """Queue or skip according to mission concurrency policy. Returns action.

        Pass ``refresh=False`` when the caller already applied runtime overrides
        (e.g. forced QUEUE / suite experiment) that must not be wiped by disk reload.
        """
        if refresh:
            mission = self._refresh(mission)
        if not any(not s.skip for s in mission.stages):
            raise ValueError("mission has no runnable stages (all skipped or empty)")
        req = RunRequest(
            mission=mission,
            trigger=trigger,
            suite_name=suite_name,
            suite_on_fail=suite_on_fail,
        )
        if self.busy:
            mode = mission.concurrency.mode
            if mode == ConcurrencyMode.SKIP_IF_BUSY:
                msg = f"busy, skipping {mission.name}"
                self._hist(msg)
                self.mission_finished.emit(mission.name, "skipped")
                self._emit(msg)
                return "skipped"
            self._queue.append(req)
            self._hist(f"queued {mission.name} ({trigger}) · queue {len(self._queue)}")
            self._emit(f"queued {mission.name}")
            bus.log_line.emit(
                time.strftime("%H:%M:%S"), "Mission", "SYS", f"queue {mission.name}"
            )
            return "queued"
        self._queue.append(req)
        self._start_next()
        return "started"

    def enqueue_suite(
        self,
        suite: SuiteDoc,
        missions_by_name: dict[str, MissionDoc],
        *,
        trigger: str = "manual",
    ) -> str:
        """Expand suite into an ordered mission queue (always QUEUE semantics)."""
        items = [it for it in suite.sequence if not it.skip and it.mission]
        if not items:
            raise ValueError("suite sequence is empty")
        resolved: list[MissionDoc] = []
        for it in items:
            m = missions_by_name.get(it.mission)
            if m is None:
                raise ValueError(f"suite references missing mission: {it.mission}")
            # Refresh from disk first, then apply suite overrides (do not re-refresh)
            m = self._refresh(m)
            forced = MissionDoc(
                name=m.name,
                path=m.path,
                enabled=m.enabled,
                description=m.description,
                category=m.category,
                experiment=(m.experiment or suite.experiment),
                tags=list(m.tags),
                execution=getattr(m, "execution", "serial") or "serial",
                schedule=m.schedule,
                concurrency=Concurrency(
                    mode=ConcurrencyMode.QUEUE,
                    device_lock=m.concurrency.device_lock,
                ),
                # Stage-level fail policy stays on the mission; pack abort is
                # enforced via suite_on_fail on the RunRequest (see _finish_run).
                on_fail=m.on_fail,
                on_offline=m.on_offline,
                reconnect_interval_s=m.reconnect_interval_s,
                reconnect_max_wait_s=m.reconnect_max_wait_s,
                stages=list(m.stages),
                raw=m.raw,
            )
            resolved.append(forced)
        self._hist(f"suite {suite.name} → {len(resolved)} missions [{trigger}]")
        bus.log_line.emit(
            time.strftime("%H:%M:%S"),
            "Mission",
            "SYS",
            f"suite {suite.name} expand {len(resolved)}",
        )
        # Transactional: build all requests first, then append (start once)
        reqs = [
            RunRequest(
                mission=m,
                trigger=f"{trigger}:suite:{suite.name}",
                suite_name=suite.name,
                suite_on_fail=suite.on_fail,
            )
            for m in resolved
        ]
        was_busy = self.busy
        self._queue.extend(reqs)
        self._hist(
            f"queued suite {suite.name} · +{len(reqs)} · queue {len(self._queue)}"
        )
        if was_busy:
            self._emit(f"queued suite {suite.name}")
            return "queued"
        self._start_next()
        return "started"

    def abort(self) -> None:
        if not self.busy and not self._queue:
            return
        # Queue-only: clear without emitting a fake mission_finished
        if not self.busy:
            n = len(self._queue)
            self._queue.clear()
            self._aborting = False
            self._hist(f"queue cleared ({n})")
            self._emit("idle")
            return
        self._aborting = True
        self._queue.clear()
        if self._timeline is not None:
            # finished → _on_timeline_finished → _finish_run (do not null _timeline first)
            self._timeline.abort()
            return
        self._stop_reconnect_wait()
        self._duration_timer.stop()
        self._delay_timer.stop()
        self.watcher.stop()
        self.player.abort(emit_fail=False)
        self.player.stop_stage_device()
        self._finish_run("aborted")

    def _refresh(self, mission: MissionDoc) -> MissionDoc:
        if mission.path:
            try:
                return load_mission(Path(mission.path))
            except Exception as e:
                log.warning("reload mission failed: %s", e)
        return mission

    def _resolve_stage_doc(self, stage: Stage) -> dict[str, Any]:
        if stage.is_inline:
            return stage_to_script_doc(stage)
        if not stage.script:
            raise ValueError(f"stage {stage.id} missing script or inline steps")
        path = resolve_script_path(self.script_root, stage.script)
        raw = loads_jsonc(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"script root must be an object: {stage.script}")
        return raw

    def _dispose_timeline(self) -> None:
        sess = self._timeline
        self._timeline = None
        if sess is None:
            return
        try:
            sess.changed.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            sess.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            sess.log_line.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            sess.deleteLater()
        except Exception:
            pass

    def _start_next(self) -> None:
        if self._current is not None:
            return
        if not self._queue:
            self._emit("idle")
            return
        self._aborting = False
        self._current = self._queue.pop(0)
        self._stages = [s for s in self._current.mission.stages if not s.skip]
        self._stage_i = -1
        self._stage = None
        self._had_failure = False
        self._finish_armed = True
        self._run_seq += 1
        run_seq = self._run_seq
        self._timeline_mode = mission_uses_timeline(
            self._current.mission.execution, self._stages
        )
        self._started_wall = datetime.now().isoformat(timespec="seconds")
        mode = "timeline" if self._timeline_mode else "serial"
        self._hist(
            f"start {self._current.mission.name} [{self._current.trigger}] · {mode}"
        )
        bus.log_line.emit(
            time.strftime("%H:%M:%S"),
            "Mission",
            "SYS",
            f"start {self._current.mission.name} ({mode})",
        )
        self._emit("starting")
        
        # 检测本任务使用的设备并启动数据轮询
        self._used_devices = set()
        for stage in self._stages:
            try:
                raw = self._resolve_stage_doc(stage)
                dev = device_of_script(raw)
                if dev:
                    self._used_devices.add(dev)
            except Exception:
                pass
        
        
        try:
            if self._timeline_mode:
                self._start_timeline()
            else:
                self._next_stage()
        except Exception as e:
            log.exception("start mission")
            if self._run_seq == run_seq and self._finish_armed:
                self._hist(f"start error: {e}")
                self._finish_run("failed")

    def _start_timeline(self) -> None:
        if self._current is None:
            return
        if not self._stages:
            self._finish_run("ok")
            return
        sess = TimelineSession(
            self._current.mission,
            self._stages,
            self._get,
            self._resolve_stage_doc,
            ensure_online=self._ensure_online,
            readiness=self._readiness,
            device_io=self._io,
            parent=self,
        )
        self._timeline = sess
        sess.changed.connect(lambda: self._emit(None))
        sess.log_line.connect(self._on_timeline_log)
        sess.method_started.connect(self.method_started.emit)
        sess.method_stopped.connect(self.method_stopped.emit)
        sess.relay_changed.connect(self.relay_changed.emit)
        sess.device_event.connect(self.device_event.emit)
        sess.finished.connect(self._on_timeline_finished)
        sess.start()
        self._emit("timeline running")

    def _on_timeline_log(self, line: str) -> None:
        self._history.append(line)
        if len(self._history) > 100:
            self._history = self._history[-100:]
        self.log_message.emit(line)

    def _on_timeline_finished(self, result: str) -> None:
        self._dispose_timeline()
        self._timeline_mode = False
        self._finish_run(result)

    def _next_stage(self) -> None:
        if self._aborting:
            self._finish_run("aborted")
            return
        self._stop_reconnect_wait()
        self._stage_i += 1
        self._waiting_complete = False
        self._duration_timer.stop()
        self.watcher.stop()
        self._release_locks()
        if self._stage_i >= len(self._stages):
            self._finish_run("failed" if self._had_failure else "ok")
            return
        self._stage = self._stages[self._stage_i]
        try:
            raw = self._resolve_stage_doc(self._stage)
            ScriptEngine.validate(raw)
            self._script_doc = raw
            self._device = device_of_script(raw)
        except Exception as e:
            self._stage_failed(str(e), allow_reconnect=False)
            return
        if self._current and self._current.mission.concurrency.device_lock and self._device:
            self._locks.add(self._device)
        self._begin_or_wait_stage()

    def _begin_or_wait_stage(self) -> None:
        """Start stage play, or wait for device online first."""
        if self._aborting:
            self._finish_run("aborted")
            return
        stage = self._stage
        if stage is None or self._script_doc is None:
            self._stage_failed("internal state error", allow_reconnect=False)
            return
        # Timer / pure-wait nodes need no instrument
        if self._device is not None and not self._device_is_online(self._device):
            policy = self._effective_on_offline()
            if policy == OnOffline.WAIT_RECONNECT:
                self._enter_reconnect_wait(
                    f"{self._device.value} offline before stage, waiting for reconnect..."
                )
                return
            if policy == OnOffline.CONTINUE:
                self._hist(f"device offline, skipping stage {stage.display_label}")
                self._after_stage_hooks()
                return
            self._stage_failed(f"{self._device.value} offline", allow_reconnect=False)
            return
        if self._device is not None and self._readiness is not None:
            ok, bad = self._readiness([self._device])
            if not ok:
                policy = self._effective_on_offline()
                detail = ",".join(bad) if bad else "not ready"
                if policy == OnOffline.WAIT_RECONNECT:
                    self._enter_reconnect_wait(
                        f"readiness check failed ({detail}), waiting..."
                    )
                    return
                if policy == OnOffline.CONTINUE:
                    self._hist(f"readiness failed, skipping stage {stage.display_label} · {detail}")
                    self._after_stage_hooks()
                    return
                self._stage_failed(f"readiness check failed: {detail}", allow_reconnect=False)
                return
        src = (
            f"inline:{stage.device}" if stage.is_inline else stage.script
        )
        self._hist(f"stage {stage.display_label} → {src}")
        self._emit(f"executing {stage.display_label}")
        if stage.max_duration_s and stage.max_duration_s > 0:
            self._duration_timer.start(int(stage.max_duration_s * 1000))
        try:
            self.player.play(self._script_doc)
        except Exception as e:
            self._stage_failed(str(e))

    def _replay_current_stage(self) -> None:
        """After reconnect: re-run the same stage from the first step."""
        self._stop_reconnect_wait()
        self._waiting_complete = False
        self.watcher.stop()
        self.player.abort(emit_fail=False)
        self._hist(f"reconnected · retrying stage {self._stage.display_label if self._stage else ''}")
        bus.log_line.emit(
            time.strftime("%H:%M:%S"),
            "Mission",
            "SYS",
            f"replay stage {self._stage.id if self._stage else ''}",
        )
        self._begin_or_wait_stage()


    def _effective_on_offline(self) -> OnOffline:
        stage = self._stage
        if stage and stage.on_offline is not None:
            return stage.on_offline
        if self._current:
            return self._current.mission.on_offline
        return OnOffline.WAIT_RECONNECT

    def _reconnect_interval(self) -> float:
        stage = self._stage
        if stage and stage.reconnect_interval_s is not None:
            return max(1.0, float(stage.reconnect_interval_s))
        if self._current:
            return max(1.0, float(self._current.mission.reconnect_interval_s or 3))
        return 3.0

    def _reconnect_max_wait(self) -> float:
        stage = self._stage
        if stage and stage.reconnect_max_wait_s is not None:
            return max(0.0, float(stage.reconnect_max_wait_s))
        if self._current:
            return max(0.0, float(self._current.mission.reconnect_max_wait_s or 0))
        return 0.0

    def _device_is_online(self, did: DeviceId) -> bool:
        try:
            return is_link_ok(self._get(did).status)
        except Exception:
            return False

    def _device_status(self, did: Optional[DeviceId]):
        if did is None:
            return None
        try:
            return self._get(did).status
        except Exception:
            return None

    def _enter_reconnect_wait(self, reason: str) -> None:
        if self._aborting:
            self._finish_run("aborted")
            return
        self._duration_timer.stop()
        self.watcher.stop()
        self.player.abort(emit_fail=False)
        try:
            self.player.stop_stage_device()
        except Exception:
            pass
        if not self._waiting_online:
            self._waiting_online = True
            self._reconnect_since = time.time()
            self._reconnect_attempts = 0
            self._hist(reason)
            bus.log_line.emit(
                time.strftime("%H:%M:%S"), "Mission", "WARN", reason
            )
        self._emit(reason)
        # First attempt immediately
        self._on_reconnect_tick()

    def _stop_reconnect_wait(self) -> None:
        self._waiting_online = False
        self._reconnect_timer.stop()
        self._reconnect_since = 0.0
        self._reconnect_attempts = 0

    def _on_reconnect_tick(self) -> None:
        if self._aborting:
            self._finish_run("aborted")
            return
        if not self._waiting_online or self._device is None:
            return
        max_wait = self._reconnect_max_wait()
        if max_wait > 0 and (time.time() - self._reconnect_since) >= max_wait:
            self._stop_reconnect_wait()
            self._stage_failed(
                f"{self._device.value} reconnect timeout (>{max_wait:.0f}s)",
                allow_reconnect=False,
            )
            return
        self._reconnect_attempts += 1
        if self._ensure_online is not None:
            try:
                self._ensure_online(self._device)
            except Exception as e:
                log.warning("ensure_online: %s", e)
        if self._device_is_online(self._device):
            self._replay_current_stage()
            return
        elapsed = time.time() - self._reconnect_since
        msg = (
            f"waiting for {self._device.value} · attempt {self._reconnect_attempts}"
            f" · waited {elapsed:.0f}s"
        )
        self._emit(msg)
        interval_ms = int(self._reconnect_interval() * 1000)
        self._reconnect_timer.start(interval_ms)

    def _on_script_progress(self, name: str, i: int, total: int, op: str) -> None:
        self._emit(f"{name} {i}/{total} · {op}")

    def _on_script_ok(self, name: str) -> None:
        if not self._finish_armed or self._current is None:
            return
        if self._aborting:
            self._finish_run("aborted")
            return
        if self._waiting_online:
            return
        stage = self._stage
        if stage is None:
            return
        if stage.complete_when is not None and self._device is not None:
            self._waiting_complete = True
            self._emit("waiting for completion")
            self.watcher.start(
                self._device, stage.complete_when, script_done=True
            )
        else:
            self._stage_succeeded("script_done")

    def _on_script_fail(self, err: str) -> None:
        if not self._finish_armed or self._current is None:
            return
        if self._aborting:
            self._finish_run("aborted")
            return
        if self._waiting_online:
            return
        self._stage_failed(err)

    def _on_complete(self, reason: str) -> None:
        if not self._finish_armed or self._current is None:
            return
        if self._aborting:
            self._finish_run("aborted")
            return
        if not self._waiting_complete:
            return
        self._stage_succeeded(reason)

    def _on_watch_tick(self, detail: str) -> None:
        if not self._finish_armed or self._current is None:
            return
        self._emit(f"complete condition {detail}")

    def _on_stage_timeout(self) -> None:
        if not self._finish_armed or self._current is None or self._stage is None:
            return
        if self._waiting_online:
            # Wall-clock stage timeout while waiting: treat as give-up reconnect
            self._stop_reconnect_wait()
            self._hist(f"stage timeout (reconnect wait) {self._stage.id}")
            self.player.abort(emit_fail=False)
            self.player.stop_stage_device()
            self._stage_failed("stage hard timeout (includes reconnect wait)", allow_reconnect=False)
            return
        self._hist(f"stage timeout {self._stage.id}")
        self._waiting_complete = False
        self.watcher.stop()
        self.player.abort(emit_fail=False)
        self.player.stop_stage_device()
        policy = self._stage.on_timeout
        if policy in (OnTimeout.STOP_THEN_ABORT, OnTimeout.ABORT):
            self._finish_run("failed")
            return
        self._after_stage_hooks()

    def _stop_device_on_success(self) -> bool:
        """Stop analyzer only for gated stages without script-side wait_end/stop."""
        if self._device != DeviceId.ANALYZER:
            return False
        if self._stage is None or self._stage.complete_when is None:
            return False
        steps = (
            (self._script_doc or {}).get("steps") or []
            if isinstance(self._script_doc, dict)
            else []
        )
        ops = {
            str(s.get("op", "")).strip().lower()
            for s in steps
            if isinstance(s, dict)
        }
        return "wait_end" not in ops and "stop" not in ops

    def _stage_succeeded(self, reason: str) -> None:
        self._waiting_complete = False
        self._duration_timer.stop()
        self.watcher.stop()
        self._stop_reconnect_wait()
        if self._stop_device_on_success():
            self.player.stop_stage_device()
        self._hist(f"stage OK ({reason})")
        self._after_stage_hooks()

    def _after_stage_hooks(self) -> None:
        delay = float(self._stage.delay_after_s) if self._stage else 0.0
        self._release_locks()
        if delay > 0:
            self._emit(f"stage delay {delay:.1f}s")
            self._delay_timer.start(int(delay * 1000))
        else:
            self._next_stage()

    def _after_delay(self) -> None:
        self._next_stage()

    def _stage_failed(self, err: str, *, allow_reconnect: bool = True) -> None:
        if not self._finish_armed or self._current is None:
            return
        self._duration_timer.stop()
        self.watcher.stop()
        st = self._device_status(self._device)
        if (
            allow_reconnect
            and self._effective_on_offline() == OnOffline.WAIT_RECONNECT
            and looks_like_link_failure(err, status=st)
        ):
            self._enter_reconnect_wait(
                f"device offline/comm error, waiting to reconnect and retry: {err}"
            )
            return
        if (
            allow_reconnect
            and self._effective_on_offline() == OnOffline.CONTINUE
            and looks_like_link_failure(err, status=st)
        ):
            self._hist(f"offline skip stage: {err}")
            self.player.stop_stage_device()
            self._release_locks()
            self._emit(f"offline skip: {err}")
            self._next_stage()
            return

        self._hist(f"stage FAIL: {err}")
        bus.log_line.emit(time.strftime("%H:%M:%S"), "Mission", "ERR", err)
        on_fail = self._current.mission.on_fail if self._current else OnFail.ABORT
        self.player.stop_stage_device()
        self._release_locks()
        self._stop_reconnect_wait()
        if on_fail == OnFail.CONTINUE:
            self._had_failure = True
            self._emit(f"stage failed, continuing: {err}")
            self._next_stage()
        else:
            self._finish_run("failed")

    def _finish_run(self, result: str) -> None:
        # Latch: one finish per armed run (blocks late ScriptPlayer callbacks)
        if not self._finish_armed:
            return
        self._finish_armed = False
        finished_req = self._current
        name = finished_req.mission.name if finished_req else ""
        self._duration_timer.stop()
        self._delay_timer.stop()
        self._stop_reconnect_wait()
        self.watcher.stop()
        # Soft-abort shared player so in-flight I/O cannot fail the next mission
        try:
            self.player.abort(emit_fail=False)
        except Exception:
            pass
        self._dispose_timeline()
        self._release_locks()
        self._current = None
        self._stage = None
        self._stage_i = -1
        self._stages = []
        self._waiting_complete = False
        self._aborting = False
        self._timeline_mode = False
        self._had_failure = False
        # Suite pack policy: abort remaining expanded items of the same pack
        if (
            result in ("failed", "aborted")
            and finished_req is not None
            and finished_req.suite_name
            and (finished_req.suite_on_fail or OnFail.ABORT) == OnFail.ABORT
        ):
            dropped = [
                r
                for r in self._queue
                if r.suite_name == finished_req.suite_name
            ]
            if dropped:
                self._queue = [
                    r
                    for r in self._queue
                    if r.suite_name != finished_req.suite_name
                ]
                self._hist(
                    f"suite {finished_req.suite_name} aborted, "
                    f"removed {len(dropped)} remaining items"
                )
        self._hist(f"finished {name} → {result}")
        bus.log_line.emit(
            time.strftime("%H:%M:%S"), "Mission", "SYS", f"{name} {result}"
        )
        self.mission_finished.emit(name, result)
        self._emit(f"finished {result}")
        QTimer.singleShot(0, self._start_next)

    def _release_locks(self) -> None:
        self._locks.clear()

    def _hist(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        self._history.append(line)
        if len(self._history) > 100:
            self._history = self._history[-100:]
        self.log_message.emit(line)
        log.info("%s", msg)

    def is_device_locked(self, device: DeviceId | str) -> bool:
        did = device if isinstance(device, DeviceId) else DeviceId(str(device))
        return did in self._locks
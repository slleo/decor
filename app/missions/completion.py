from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from app.core.device_io import PRIORITY_POLL
from app.core.models import DeviceId, WorkState
from app.drivers.analyzer import AnalyzerDriver
from app.missions.models import CompleteMode, CompleteWhen, Condition

log = logging.getLogger("decor.mission")


class CompletionWatcher(QObject):
    """阶段完成后轮询 complete_when 条件。"""

    satisfied = Signal(str)  # 满足原因
    tick = Signal(str)  # UI 状态文本

    def __init__(
        self,
        hub_get: Callable[[DeviceId], Any],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._get = hub_get
        self._io: Any = None
        self._when: Optional[CompleteWhen] = None
        self._device: Optional[DeviceId] = None
        self._script_done = False
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._poll)
        self._stall_hits = 0
        self._last_fp = ""
        self._stall_window = 30.0
        self._min_stable = 5
        self._active = False
        # 缓存：分析仪 COM 必须经 STA worker，禁止 GUI 线程直调
        self._probe_busy = False
        self._cached_end: Optional[bool] = None
        self._cached_fp: Optional[str] = None

    def set_device_io(self, io: Any) -> None:
        self._io = io

    @property
    def active(self) -> bool:
        return self._active

    # 启动完成条件监视
    def start(
        self,
        device: DeviceId,
        when: Optional[CompleteWhen],
        *,
        script_done: bool = False,
    ) -> None:
        self.stop()
        self._device = device
        self._when = when
        self._script_done = script_done
        self._stall_hits = 0
        self._last_fp = ""
        self._cached_end = None
        self._cached_fp = None
        self._probe_busy = False
        if when is None:
            # 无需等待 — 脚本已完成则直接满足
            if script_done:
                self.satisfied.emit("script_done")
            return
        # 取首个 data_stall 条件的参数
        for c in when.conditions:
            if c.type == "data_stall":
                self._stall_window = c.window_s
                self._min_stable = c.min_stable
                break
        self._active = True
        self._timer.start()
        self._poll()

    def mark_script_done(self) -> None:
        self._script_done = True
        if self._when is None:
            self.satisfied.emit("script_done")
            return
        self._poll()

    def stop(self) -> None:
        self._timer.stop()
        self._active = False
        self._probe_busy = False

    def _poll(self) -> None:
        if not self._active or self._when is None or self._device is None:
            return
        # 分析仪条件：异步取样（有缓存亦可刷新）；回调里只评估不重复 kick
        if self._device == DeviceId.ANALYZER and self._needs_analyzer_probe():
            self._kick_analyzer_probe()
        self._evaluate_conditions()

    def _evaluate_conditions(self) -> None:
        if not self._active or self._when is None or self._device is None:
            return
        results: list[tuple[str, bool]] = []
        for c in self._when.conditions:
            ok = self._eval(c)
            results.append((c.type, ok))
        if not results:
            if self._script_done:
                self._finish("script_done")
            return
        flags = [ok for _, ok in results]
        if self._when.mode == CompleteMode.ALL:
            done = all(flags)
        else:
            done = any(flags)
        detail = ", ".join(f"{t}={'Y' if o else 'n'}" for t, o in results)
        self.tick.emit(detail)
        if done:
            why = "+".join(t for t, o in results if o) or "complete"
            self._finish(why)

    def _needs_analyzer_probe(self) -> bool:
        if self._when is None:
            return False
        return any(c.type in ("exp_end", "data_stall") for c in self._when.conditions)

    def _kick_analyzer_probe(self) -> None:
        """经 DeviceIoService 在 STA 线程读取 is_end / 末点指纹。"""
        if self._probe_busy:
            return
        need_end = any(c.type == "exp_end" for c in (self._when.conditions if self._when else []))
        need_stall = any(
            c.type == "data_stall" for c in (self._when.conditions if self._when else [])
        )
        if not need_end and not need_stall:
            return

        drv: AnalyzerDriver = self._get(DeviceId.ANALYZER)

        def work() -> tuple[Optional[bool], Optional[str]]:
            ended: Optional[bool] = None
            fp: Optional[str] = None
            if need_end:
                try:
                    if (
                        drv.status.work != WorkState.RUNNING
                        and drv.status.work != WorkState.PAUSED
                    ):
                        ended = bool(self._script_done or drv.is_end())
                    else:
                        ended = bool(drv.is_end())
                except Exception as e:
                    log.debug("exp_end probe: %s", e)
                    ended = False
            if need_stall:
                try:
                    fp = drv.peek_progress_fingerprint()
                except Exception:
                    fp = None
            return ended, fp

        def on_ok(result: object) -> None:
            self._probe_busy = False
            if not self._active:
                return
            ended, fp = result if isinstance(result, tuple) else (None, None)
            if ended is not None:
                self._cached_end = bool(ended)
            if fp is not None:
                self._cached_fp = str(fp)
            self._evaluate_conditions()

        def on_err(msg: str) -> None:
            self._probe_busy = False
            log.debug("completion probe err: %s", msg)

        if self._io is not None and hasattr(self._io, "submit_analyzer"):
            self._probe_busy = True
            self._io.submit_analyzer(
                work,
                on_ok=on_ok,
                on_err=on_err,
                priority=PRIORITY_POLL,
                name="mission.completion_probe",
                timeout_s=8.0,
                coalesce_key="mission.completion_probe",
            )
            return

        # 无 IO 服务时回退（单测/旧路径）— 仍尽量避免，但保持可用
        try:
            ended, fp = work()
            if ended is not None:
                self._cached_end = bool(ended)
            if fp is not None:
                self._cached_fp = str(fp)
        except Exception as e:
            log.debug("completion sync probe: %s", e)

    def _finish(self, reason: str) -> None:
        self.stop()
        self.satisfied.emit(reason)

    def _eval(self, c: Condition) -> bool:
        if c.type == "script_done":
            return self._script_done
        if c.type == "exp_end":
            return self._eval_exp_end()
        if c.type == "data_stall":
            return self._eval_data_stall(c)
        return False

    def _eval_exp_end(self) -> bool:
        if self._device != DeviceId.ANALYZER:
            st = self._get(self._device).status
            return st.work != WorkState.RUNNING
        if self._cached_end is None:
            return False
        return bool(self._cached_end)

    def _eval_data_stall(self, c: Condition) -> bool:
        if self._device != DeviceId.ANALYZER:
            return self._script_done
        fp = self._cached_fp
        if not fp:
            return False
        if fp == self._last_fp:
            self._stall_hits += 1
        else:
            self._stall_hits = 0
            self._last_fp = fp
        # 与 _timer 间隔一致（默认 1s），勿按 0.5s 估算导致窗口被放大一倍
        poll_s = max(0.2, float(self._timer.interval()) / 1000.0)
        need = max(int(c.min_stable), int(round(float(c.window_s) / poll_s)))
        return self._stall_hits >= need

"""Run device JSON scripts without blocking the GUI thread.

Serial ops → SerialIo worker; Analyzer COM → dedicated STA worker.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from app.core.bus import bus
from app.core.models import ConnState, DeviceId
from app.core.device_io import PRIORITY_CONTROL, PRIORITY_ESTOP, PRIORITY_POLL
from app.drivers.analyzer import AnalyzerDriver
from app.drivers.ctd import CtdDriver
from app.drivers.motor import MotorDriver
from app.drivers.relay import (
    CMD_ALL_CLOSE,
    CMD_ALL_OPEN,
    CMD_CLOSE,
    CMD_DELAY,
    CMD_INTERLOCK,
    CMD_JOG,
    CMD_LATCH,
    CMD_OPEN,
    RelayDriver,
)

if TYPE_CHECKING:
    from app.core.device_io import DeviceIoService

log = logging.getLogger("decor.mission")


class ScriptPlayer(QObject):
    """Non-blocking step player; device I/O runs on DeviceIoService workers."""

    finished_ok = Signal(str)
    failed = Signal(str)
    progress = Signal(str, int, int, str)  # name, idx, total, op
    script_done_flag = Signal()  # script steps exhausted (may still be experiment running)
    method_started = Signal(str, str, object)
    method_stopped = Signal(str)
    relay_changed = Signal(str)
    # (device, event, payload) - motor command events for mission recording
    device_event = Signal(str, str, object)

    def __init__(self, hub_get: Callable[[DeviceId], Any], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._get = hub_get
        self._io: Optional["DeviceIoService"] = None
        self._doc: Optional[dict[str, Any]] = None
        self._steps: list[dict[str, Any]] = []
        self._runnable: list[dict[str, Any]] = []
        self._idx = 0
        self._abort = False
        self._playing = False
        self._op_busy = False
        self._soft_abort = False  # abort(emit_fail=False): never emit fail for this gen
        self._gen = 0  # bumped on play/abort; stale I/O callbacks ignore mismatch
        self._name = ""
        self._device = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self._wait_deadline = 0.0
        self._phase = ""  # "" | delay | wait_end
        self.script_finished = False

    def set_device_io(self, io: "DeviceIoService") -> None:
        self._io = io

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def generation(self) -> int:
        return self._gen

    def _bump_gen(self) -> int:
        self._gen += 1
        return self._gen

    def play(self, doc: dict[str, Any]) -> None:
        if self._playing:
            raise RuntimeError("script player busy")
        self._bump_gen()
        self._doc = doc
        self._device = str(doc.get("device", "")).lower()
        self._name = str(doc.get("name") or self._device)
        self._steps = list(doc.get("steps") or [])
        self._runnable = [s for s in self._steps if not bool(s.get("skip"))]
        self._idx = 0
        self._abort = False
        self._soft_abort = False
        self._playing = True
        self._op_busy = False
        self.script_finished = False
        self._phase = ""
        self._advance()

    def abort(self, *, emit_fail: bool = True) -> None:
        self._bump_gen()
        self._abort = True
        self._soft_abort = not emit_fail
        self._timer.stop()
        self._op_busy = False
        if self._playing:
            self._playing = False
            if emit_fail:
                self.failed.emit("user abort")

    def _alive(self, gen: int) -> bool:
        """True if gen still belongs to the active play (not aborted/replayed)."""
        return gen == self._gen and not self._soft_abort

    def _fail(self, msg: str, *, gen: int | None = None) -> None:
        if gen is not None and gen != self._gen:
            return
        if self._soft_abort:
            self._playing = False
            self._op_busy = False
            self._timer.stop()
            return
        self._timer.stop()
        self._playing = False
        self._op_busy = False
        self.failed.emit(msg)

    def _ok(self, *, gen: int | None = None) -> None:
        if gen is not None and gen != self._gen:
            return
        if self._abort or self._soft_abort:
            return
        self._timer.stop()
        self._playing = False
        self._op_busy = False
        self.script_finished = True
        self.script_done_flag.emit()
        self.finished_ok.emit(self._name)

    def _advance(self) -> None:
        gen = self._gen
        if self._abort or self._soft_abort:
            return
        if self._op_busy:
            return
        if self._idx >= len(self._runnable):
            self._ok(gen=gen)
            return
        step = self._runnable[self._idx]
        op = str(step.get("op", "")).lower()
        self.progress.emit(self._name, self._idx + 1, len(self._runnable), op)
        bus.script_progress.emit(self._name, self._idx + 1, len(self._runnable), op)
        try:
            if op == "delay_s":
                ms = max(0, int(float(step.get("value", 1)) * 1000))
                self._phase = "delay"
                self._timer.start(ms)
                return
            if op == "wait_end":
                self._wait_deadline = time.time() + float(step.get("timeout_s", 3600))
                self._phase = "wait_end"
                self._timer.start(400)
                return
            if op == "log":
                bus.log_line.emit(
                    time.strftime("%H:%M:%S"), "Script", "INFO", str(step.get("message", ""))
                )
                self._idx += 1
                QTimer.singleShot(0, lambda g=gen: self._advance_if(g))
                return
            self._submit_device_op(step, gen=gen)
        except Exception as e:
            log.exception("script step")
            self._fail(str(e), gen=gen)

    def _advance_if(self, gen: int) -> None:
        if gen != self._gen or self._abort or self._soft_abort:
            return
        self._advance()

    def _tick(self) -> None:
        gen = self._gen
        if self._abort or self._soft_abort:
            return
        if self._phase == "delay":
            self._phase = ""
            self._idx += 1
            # 添加小延迟确保设备完成前一个操作
            QTimer.singleShot(50, lambda g=gen: self._advance_if(g))
            return
        if self._phase == "wait_end":
            self._poll_wait_end(gen)
            return

    def _poll_wait_end(self, gen: int | None = None) -> None:
        if gen is None:
            gen = self._gen
        if gen != self._gen or self._op_busy:
            return
        drv: AnalyzerDriver = self._get(DeviceId.ANALYZER)

        def work() -> bool:
            self._require_link(drv, "analyzer")
            return bool(drv.is_end())

        def on_ok(ended: object, g: int = gen) -> None:
            self._op_busy = False
            if g != self._gen or self._soft_abort:
                return
            if self._abort:
                self._fail("user abort", gen=g)
                return
            if ended:
                self._phase = ""
                self._idx += 1
                self._advance()
                return
            if time.time() > self._wait_deadline:
                self._fail("wait_end timeout", gen=g)
                return
            self._timer.start(400)

        def on_err(msg: str, g: int = gen) -> None:
            self._op_busy = False
            self._fail(f"wait_end: {msg}", gen=g)

        self._op_busy = True
        self._run_on_device(
            work,
            on_ok=on_ok,
            on_err=on_err,
            analyzer=True,
            priority=PRIORITY_POLL,
            name="script.wait_end",
            timeout_s=8.0,
        )

    def _submit_device_op(self, step: dict[str, Any], *, gen: int) -> None:
        op = str(step.get("op", "")).lower()
        device = self._device
        if device in ("timer", "delay", "system"):
            raise ValueError(f"timer does not support op={op!r} (only delay_s / log)")

        started_op: Optional[str] = None
        relay_ev: Optional[str] = None
        evt: dict[str, Any] = {}

        if device == "relay":
            drv: RelayDriver = self._get(DeviceId.RELAY)

            def work() -> None:
                self._require_link(drv, "relay")
                ch = int(step.get("channel", 1))
                delay = int(step.get("delay", 0))
                mapping = {
                    "open": CMD_OPEN,
                    "close": CMD_CLOSE,
                    "jog": CMD_JOG,
                    "delay": CMD_DELAY,
                    "latch": CMD_LATCH,
                    "interlock": CMD_INTERLOCK,
                    "all_open": CMD_ALL_OPEN,
                    "all_close": CMD_ALL_CLOSE,
                }
                if op not in mapping:
                    raise ValueError(f"unknown relay op {op}")
                if not drv.control(
                    ch if op not in ("all_open", "all_close") else 0, mapping[op], delay
                ):
                    raise RuntimeError(f"relay {op} failed")

            relay_ev = op
            analyzer = False
        elif device == "motor":
            drv_m: MotorDriver = self._get(DeviceId.MOTOR)

            def work() -> None:
                self._require_link(drv_m, "motor")
                ok = True
                if op == "set_speed":
                    ok = bool(drv_m.set_speed_rpm(float(step["rpm"])))
                elif op == "move_deg":
                    ok = bool(
                        drv_m.move_degrees(
                            float(step["deg"]), forward=bool(step.get("forward", True))
                        )
                    )
                elif op == "move_counts":
                    ok = bool(
                        drv_m.move_counts(
                            int(step["counts"]), forward=bool(step.get("forward", True))
                        )
                    )
                elif op == "stop":
                    ok = bool(drv_m.stop())
                else:
                    raise ValueError(f"unknown motor op {op}")
                if not ok:
                    raise RuntimeError(f"motor {op} failed")
                evt["snap"] = drv_m.snapshot()

            analyzer = False
        elif device == "ctd":
            drv_c: CtdDriver = self._get(DeviceId.CTD)

            def work() -> str:
                self._require_link(drv_c, "ctd")
                if op == "scan":
                    duration = float(step.get("duration_s", 0.0))
                    drv_c.scan(duration_s=duration)
                    return "scan"
                if op == "command":
                    drv_c.send_command(str(step["cmd"]))
                    return ""
                if op == "monitor_start":
                    drv_c.start_monitor()
                    return "monitor_start"
                if op == "monitor_stop":
                    drv_c.stop_monitor()
                    return "monitor_stop"
                raise ValueError(f"unknown ctd op {op}")

            analyzer = False
        elif device in ("analyzer", "cs100m"):
            drv_e: AnalyzerDriver = self._get(DeviceId.ANALYZER)

            def work() -> str:
                self._require_link(drv_e, "analyzer")
                rel = drv_e.rel_ocp_enabled(step)
                if op == "ocp":
                    drv_e.start_ocp(float(step.get("time", 10)), float(step.get("freq", 1)))
                    return "started"
                if op == "pot":
                    (pot,) = drv_e.resolve_vs_ocp(float(step["pot"]), rel_ocp=rel)
                    drv_e.start_pot(
                        float(step.get("wait", 0)),
                        pot,
                        float(step.get("time", 10)),
                        float(step.get("freq", 1)),
                    )
                    return "started"
                if op == "gal":
                    drv_e.start_gal(
                        float(step.get("wait", 0)),
                        float(step["current"]),
                        float(step.get("time", 10)),
                        float(step.get("freq", 1)),
                    )
                    return "started"
                if op == "lsv":
                    init_e, final_e = drv_e.resolve_vs_ocp(
                        float(step["init"]), float(step["final"]), rel_ocp=rel
                    )
                    drv_e.start_lsv(
                        float(step.get("wait", 0)),
                        init_e,
                        final_e,
                        float(step["rate"]),
                        float(step.get("freq", 1)),
                    )
                    return "started"
                if op == "cv":
                    e1, e2, e3, e4 = drv_e.resolve_vs_ocp(
                        float(step["e1"]),
                        float(step["e2"]),
                        float(step["e3"]),
                        float(step["e4"]),
                        rel_ocp=rel,
                    )
                    drv_e.start_cv(
                        float(step.get("wait", 0)),
                        e1,
                        e2,
                        e3,
                        e4,
                        float(step["rate"]),
                        float(step.get("freq", 1)),
                        int(step.get("cycles", 1)),
                    )
                    return "started"
                if op == "eis":
                    (bias,) = drv_e.resolve_vs_ocp(
                        float(step.get("bias", 0)), rel_ocp=rel
                    )
                    drv_e.start_eis(
                        float(step["init_f"]),
                        float(step["final_f"]),
                        bias,
                        float(step.get("amp", 0.01)),
                        int(step.get("points", 10)),
                    )
                    return "started"
                if op == "dpv":
                    init_e, final_e = drv_e.resolve_vs_ocp(
                        float(step["init"]), float(step["final"]), rel_ocp=rel
                    )
                    drv_e.start_dpv(
                        float(step.get("wait", 0)),
                        init_e,
                        final_e,
                        float(step["inc"]),
                        float(step.get("amp", 0.05)),
                        float(step.get("width", 0.05)),
                        float(step.get("period", 0.5)),
                        float(step.get("sample", 10)),
                    )
                    return "started"
                if op == "impe":
                    init_e, final_e = drv_e.resolve_vs_ocp(
                        float(step["init"]), float(step["final"]), rel_ocp=rel
                    )
                    drv_e.start_impe(
                        float(step.get("freq", 1000)),
                        float(step.get("amp", 0.01)),
                        init_e,
                        final_e,
                        float(step.get("inc", 0.05)),
                    )
                    return "started"
                if op == "stop":
                    drv_e.stop()
                    return "stopped"
                if op == "pause":
                    drv_e.pause()
                    return ""
                if op == "resume":
                    drv_e.resume()
                    return ""
                raise ValueError(f"unknown analyzer op {op}")

            started_op = op
            analyzer = True
        else:
            raise ValueError(f"unknown device {device}")

        def on_ok(result: object, g: int = gen) -> None:
            self._op_busy = False
            if g != self._gen or self._soft_abort:
                return
            if self._abort:
                self._fail("user abort", gen=g)
                return
            if relay_ev:
                self.relay_changed.emit(relay_ev)
            if device == "motor" and evt.get("snap") is not None:
                self.device_event.emit("motor", op, evt["snap"])
            if device == "ctd":
                if result == "scan":
                    self.method_started.emit("ctd", "scan", step)
                elif result == "monitor_start":
                    self.method_started.emit("ctd", "monitor_start", step)
                elif result == "monitor_stop":
                    self.method_stopped.emit("ctd")
            if device in ("analyzer", "cs100m"):
                if result == "started" and started_op:
                    self.method_started.emit("analyzer", started_op, step)
                elif result == "stopped":
                    self.method_stopped.emit("analyzer")
            self._idx += 1
            QTimer.singleShot(0, lambda gg=g: self._advance_if(gg))

        def on_err(msg: str, g: int = gen) -> None:
            self._op_busy = False
            self._fail(msg, gen=g)

        self._op_busy = True
        self._run_on_device(work, on_ok=on_ok, on_err=on_err, analyzer=analyzer)

    @staticmethod
    def _require_link(drv: Any, name: str) -> None:
        conn = getattr(getattr(drv, "status", None), "conn", None)
        if conn in (
            ConnState.DISCONNECTED,
            ConnState.OFFLINE,
            ConnState.ERROR,
        ):
            raise RuntimeError(f"{name} not connected ({conn.value if conn else '?'})")
        bus_obj = getattr(drv, "_bus", None)
        if bus_obj is not None and not getattr(bus_obj, "is_open", True):
            raise RuntimeError(f"{name} serial port closed")
        ser = getattr(drv, "ser", None)
        if ser is not None and hasattr(ser, "is_open") and not ser.is_open:
            if not getattr(drv, "simulate", False):
                raise RuntimeError(f"{name} serial port closed")

    def stop_stage_device(self) -> None:
        """Best-effort stop for timeout / abort (queued on workers)."""

        def _done(_r=None) -> None:
            pass

        def _err(msg: str) -> None:
            log.warning("stop_stage_device: %s", msg)

        try:
            if self._device in ("analyzer", "cs100m"):
                drv = self._get(DeviceId.ANALYZER)

                def work() -> None:
                    drv.stop()

                self._run_on_device(
                    work,
                    on_ok=_done,
                    on_err=_err,
                    analyzer=True,
                    priority=PRIORITY_ESTOP,
                    name="estop.analyzer",
                    timeout_s=8.0,
                )
                self.method_stopped.emit("analyzer")
            elif self._device == "motor":
                drv_m = self._get(DeviceId.MOTOR)

                def work() -> None:
                    drv_m.stop()

                self._run_on_device(
                    work,
                    on_ok=_done,
                    on_err=_err,
                    analyzer=False,
                    priority=PRIORITY_ESTOP,
                    name="estop.motor",
                    timeout_s=8.0,
                )
            elif self._device == "ctd":
                drv_c = self._get(DeviceId.CTD)

                def work() -> None:
                    try:
                        drv_c.stop_monitor()
                    except Exception:
                        pass

                self._run_on_device(
                    work,
                    on_ok=_done,
                    on_err=_err,
                    analyzer=False,
                    priority=PRIORITY_ESTOP,
                    name="estop.ctd",
                    timeout_s=8.0,
                )
        except Exception as e:
            log.warning("stop_stage_device: %s", e)

    def _run_on_device(
        self,
        work: Callable[[], Any],
        *,
        on_ok: Callable[[Any], None],
        on_err: Callable[[str], None],
        analyzer: bool,
        priority: int = PRIORITY_CONTROL,
        name: str = "script",
        timeout_s: float = 60.0,
    ) -> None:
        io = self._io
        if io is None:
            try:
                on_ok(work())
            except Exception as e:
                on_err(str(e))
            return
        if analyzer:
            io.submit_analyzer(
                work,
                on_ok=on_ok,
                on_err=on_err,
                name=name,
                priority=priority,
                timeout_s=timeout_s,
            )
        else:
            io.submit_serial(
                work,
                on_ok=on_ok,
                on_err=on_err,
                name=name,
                priority=priority,
                timeout_s=timeout_s,
            )


def device_of_script(doc: dict[str, Any]) -> DeviceId | None:
    """Map leaf script device to hub DeviceId; timer/system nodes return None."""
    d = str(doc.get("device", "")).lower()
    if d in ("analyzer", "cs100m"):
        return DeviceId.ANALYZER
    if d == "motor":
        return DeviceId.MOTOR
    if d == "relay":
        return DeviceId.RELAY
    if d == "ctd":
        return DeviceId.CTD
    return None

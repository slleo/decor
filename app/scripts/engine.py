from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.core.bus import bus
from app.core.models import DeviceId
from app.drivers.analyzer import AnalyzerDriver
from app.drivers.ctd import CtdDriver
from app.drivers.motor import MotorDriver
from app.drivers.relay import RelayDriver
from app.drivers.relay import (
    CMD_ALL_CLOSE,
    CMD_ALL_OPEN,
    CMD_CLOSE,
    CMD_DELAY,
    CMD_INTERLOCK,
    CMD_JOG,
    CMD_LATCH,
    CMD_OPEN,
)
from app.scripts.jsonc import loads_jsonc

if TYPE_CHECKING:
    from app.core.device_io import DeviceIoService

log = logging.getLogger("decor.script")

_COMMON_OPS = frozenset({"delay_s", "log"})
_RELAY_OPS = frozenset(
    {"open", "close", "jog", "delay", "latch", "interlock", "all_open", "all_close"}
)
_MOTOR_OPS = frozenset({"set_speed", "move_deg", "move_counts", "stop"})
_CTD_OPS = frozenset({"scan", "command", "monitor_start", "monitor_stop"})
_ANALYZER_OPS = frozenset(
    {
        "ocp",
        "pot",
        "gal",
        "lsv",
        "cv",
        "eis",
        "dpv",
        "impe",
        "stop",
        "pause",
        "resume",
        "wait_end",
    }
)


class ScriptWorker(QThread):
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        hub_get: Callable[[DeviceId], Any],
        doc: dict[str, Any],
        parent=None,
        *,
        io: Optional["DeviceIoService"] = None,
    ) -> None:
        super().__init__(parent)
        self._get = hub_get
        self._io = io
        self.doc = doc
        self._abort = False

    def abort(self) -> None:
        self._abort = True

    def _serial(self, fn: Callable[[], Any]) -> Any:
        if self._io is None:
            return fn()
        return self._io.call_serial_sync(fn)

    def _analyzer(self, fn: Callable[[], Any]) -> Any:
        if self._io is None:
            return fn()
        return self._io.call_analyzer_sync(fn)

    def run(self) -> None:
        try:
            device = str(self.doc.get("device", "")).lower()
            steps = self.doc.get("steps") or []
            name = self.doc.get("name") or device
            # only count runnable steps for progress
            runnable = [s for s in steps if not bool(s.get("skip"))]
            total = len(runnable)
            done = 0
            for step in steps:
                if self._abort:
                    raise RuntimeError("用户中止")
                if bool(step.get("skip")):
                    continue
                op = str(step.get("op", "")).lower()
                done += 1
                bus.script_progress.emit(str(name), done, total, op)
                self._run_step(device, step)
            self.finished_ok.emit(str(name))
        except Exception as e:
            log.exception("script")
            self.failed.emit(str(e))

    def _run_step(self, device: str, step: dict[str, Any]) -> None:
        op = str(step.get("op", "")).lower()
        if op == "delay_s":
            time.sleep(float(step.get("value", 1)))
            return
        if op == "log":
            bus.log_line.emit(
                time.strftime("%H:%M:%S"), "Script", "INFO", str(step.get("message", ""))
            )
            return

        if device == "relay":
            drv: RelayDriver = self._get(DeviceId.RELAY)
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

            def work() -> None:
                if not drv.control(
                    ch if op not in ("all_open", "all_close") else 0, mapping[op], delay
                ):
                    raise RuntimeError(f"relay {op} failed")

            self._serial(work)
            return

        if device == "motor":
            drv_m: MotorDriver = self._get(DeviceId.MOTOR)

            def work() -> None:
                if op == "set_speed":
                    drv_m.set_speed_rpm(float(step["rpm"]))
                elif op == "move_deg":
                    drv_m.move_degrees(
                        float(step["deg"]), forward=bool(step.get("forward", True))
                    )
                elif op == "move_counts":
                    drv_m.move_counts(
                        int(step["counts"]), forward=bool(step.get("forward", True))
                    )
                elif op == "stop":
                    drv_m.stop()
                else:
                    raise ValueError(f"unknown motor op {op}")

            self._serial(work)
            return

        if device == "ctd":
            drv_c: CtdDriver = self._get(DeviceId.CTD)

            def work() -> None:
                if op == "scan":
                    drv_c.scan()
                elif op == "command":
                    drv_c.send_command(str(step["cmd"]))
                elif op == "monitor_start":
                    drv_c.start_monitor()
                elif op == "monitor_stop":
                    drv_c.stop_monitor()
                else:
                    raise ValueError(f"unknown ctd op {op}")

            self._serial(work)
            return

        if device in ("analyzer", "cs100m"):
            drv_e: AnalyzerDriver = self._get(DeviceId.ANALYZER)

            def work() -> None:
                rel = drv_e.rel_ocp_enabled(step)
                if op == "ocp":
                    drv_e.start_ocp(float(step.get("time", 10)), float(step.get("freq", 1)))
                elif op == "pot":
                    (pot,) = drv_e.resolve_vs_ocp(float(step["pot"]), rel_ocp=rel)
                    drv_e.start_pot(
                        float(step.get("wait", 0)),
                        pot,
                        float(step.get("time", 10)),
                        float(step.get("freq", 1)),
                    )
                elif op == "gal":
                    drv_e.start_gal(
                        float(step.get("wait", 0)),
                        float(step["current"]),
                        float(step.get("time", 10)),
                        float(step.get("freq", 1)),
                    )
                elif op == "lsv":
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
                elif op == "cv":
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
                elif op == "eis":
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
                elif op == "dpv":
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
                elif op == "impe":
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
                elif op == "stop":
                    drv_e.stop()
                elif op == "pause":
                    drv_e.pause()
                elif op == "resume":
                    drv_e.resume()
                else:
                    raise ValueError(f"unknown analyzer op {op}")

            if op == "wait_end":
                timeout = float(step.get("timeout_s", 3600))
                t0 = time.time()
                while True:
                    if self._abort or time.time() - t0 > timeout:
                        raise RuntimeError("wait_end timeout/abort")
                    if self._analyzer(lambda: bool(drv_e.is_end())):
                        break
                    time.sleep(0.5)
            else:
                self._analyzer(work)
            return

        raise ValueError(f"unknown device {device}")


class ScriptEngine(QObject):
    def __init__(
        self,
        hub_get: Callable[[DeviceId], Any],
        parent=None,
        *,
        io: Optional["DeviceIoService"] = None,
    ) -> None:
        super().__init__(parent)
        self._get = hub_get
        self._io = io
        self._worker: ScriptWorker | None = None

    def load_file(self, path: Path) -> dict[str, Any]:
        doc = loads_jsonc(path.read_text(encoding="utf-8"))
        self.validate(doc)
        return doc

    @staticmethod
    def validate(doc: dict[str, Any]) -> None:
        if "device" not in doc:
            raise ValueError("缺少 device")
        if "steps" not in doc or not isinstance(doc["steps"], list):
            raise ValueError("缺少 steps 数组")
        device = str(doc["device"]).lower()
        if device not in ("relay", "motor", "ctd", "analyzer", "cs100m", "timer"):
            raise ValueError("device 必须是 relay|motor|ctd|analyzer|timer")
        allowed = _COMMON_OPS | {
            "relay": _RELAY_OPS,
            "motor": _MOTOR_OPS,
            "ctd": _CTD_OPS,
            "analyzer": _ANALYZER_OPS,
            "cs100m": _ANALYZER_OPS,
            "timer": frozenset(),  # only delay_s / log
        }[device]
        for i, step in enumerate(doc["steps"]):
            if not isinstance(step, dict):
                raise ValueError(f"steps[{i}] 必须是对象")
            if step.get("skip"):
                continue
            op = str(step.get("op", "")).lower()
            if not op:
                raise ValueError(f"steps[{i}] 缺少 op")
            if op not in allowed:
                raise ValueError(f"steps[{i}] 不支持的 op={op!r}（device={device}）")

    def run(self, doc: dict[str, Any]) -> None:
        if self._worker and self._worker.isRunning():
            raise RuntimeError("已有脚本在执行")
        self.validate(doc)
        self._worker = ScriptWorker(self._get, doc, self, io=self._io)
        self._worker.finished_ok.connect(
            lambda n: bus.log_line.emit(time.strftime("%H:%M:%S"), "Script", "OK", n)
        )
        self._worker.failed.connect(
            lambda e: bus.log_line.emit(time.strftime("%H:%M:%S"), "Script", "ERR", e)
        )
        self._worker.start()

    def abort(self) -> None:
        if self._worker:
            self._worker.abort()

    def list_scripts(self, root: Path) -> list[Path]:
        if not root.exists():
            return []
        files: list[Path] = []
        # missions/ 由流程编排页单独加载（kind=mission），勿当设备脚本枚举
        for sub in ("analyzer", "motor", "relay", "ctd", "template"):
            d = root / sub
            if d.is_dir():
                files.extend(sorted(d.glob("*.json")))
                files.extend(sorted(d.glob("*.jsonc")))
        files.extend(sorted(root.glob("*.json")))
        files.extend(sorted(root.glob("*.jsonc")))
        seen = set()
        out = []
        for f in files:
            key = f.resolve()
            if key not in seen:
                seen.add(key)
                out.append(f)
        return out

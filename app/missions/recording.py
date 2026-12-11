"""Writes mission data to CSV without any GUI.

``MissionRecorder`` listens to the signals of a ``MissionRunner`` and turns them
into recorded files through a ``DataRecorder``. The main window and the headless
entry point both use it, so a run produces the same files either way.

What it records:

* CTD scan stage      one row per second from the (simulated) sensor
* analyzer methods    samples drained from the driver while a method runs
* motor commands      one row per command the mission issues
* relay changes       one row per open / close
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer

from app.core.data_recorder import DataRecorder
from app.core.models import ConnState, DeviceId, WorkState

log = logging.getLogger("decor.recording")

# Analyzer operations that start a recorded measurement, and the method name used in file names.
ANALYZER_METHODS = {
    "ocp": "OCP",
    "pot": "Pot",
    "gal": "Gal",
    "lsv": "LSV",
    "cv": "CV",
    "eis": "EIS",
    "dpv": "DPV",
    "impe": "IMPE",
}

CTD_SCAN_PERIOD_S = 1.0
ANALYZER_POLL_PERIOD_MS = 1000

# Methods whose samples are impedance points instead of (E, I, t) triples.
_AC_METHODS = ("EIS", "IMPE")


def inverse_capacitance_squared(freq_hz: float, imag: float) -> float:
    """Return 1/C^2 for a Mott-Schottky point, or NaN when it cannot be computed."""
    if freq_hz <= 0 or abs(imag) <= 1e-30:
        return float("nan")
    capacitance = -1.0 / (2.0 * math.pi * freq_hz * imag)
    if capacitance == 0 or capacitance != capacitance:
        return float("nan")
    return 1.0 / (capacitance * capacitance)


class MissionRecorder(QObject):
    """Connects a MissionRunner to a DataRecorder.

    ``get_driver`` maps a ``DeviceId`` to its driver (normally ``hub.get``).
    ``on_analyzer_sample`` and ``on_analyzer_state`` are optional hooks for a GUI
    that wants to draw the data it is recording; the headless entry leaves them unset.
    """

    def __init__(
        self,
        runner: Any,
        recorder: DataRecorder,
        get_driver: Callable[[DeviceId], Any],
        *,
        simulate: Callable[[], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.runner = runner
        self.recorder = recorder
        self._get = get_driver
        self._simulate = simulate

        self.on_analyzer_sample: Optional[Callable[[str, dict[str, Any]], bool]] = None
        self.on_analyzer_state: Optional[Callable[[str, bool], None]] = None

        self._analyzer_method = ""
        self._analyzer_last_t: Optional[float] = None

        self._scan_end_ts = 0.0
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(int(CTD_SCAN_PERIOD_S * 1000))
        self._scan_timer.timeout.connect(self._ctd_scan_tick)

        self._analyzer_timer = QTimer(self)
        self._analyzer_timer.setInterval(ANALYZER_POLL_PERIOD_MS)
        self._analyzer_timer.timeout.connect(self.poll_analyzer)

        self._connect_runner()

    def _connect_runner(self) -> None:
        """Subscribe to every runner signal that carries data worth recording."""
        self.runner.status_changed.connect(self._on_status)
        self.runner.mission_finished.connect(self._on_mission_finished)
        self.runner.method_started.connect(self._on_method_started)
        self.runner.method_stopped.connect(self._on_method_stopped)
        self.runner.relay_changed.connect(self._on_relay_changed)
        self.runner.device_event.connect(self._on_device_event)

    @property
    def analyzer_method(self) -> str:
        """Name of the analyzer method being recorded, or an empty string."""
        return self._analyzer_method

    def stop(self) -> None:
        """Stop both timers. Open files are closed by the caller (``DataRecorder.close_all``)."""
        self._scan_timer.stop()
        self._analyzer_timer.stop()

    # ---- run scope ----

    def _on_status(self, snap: Any) -> None:
        """Point the recorder at the running mission's folder and experiment name."""
        mission_id = (getattr(snap, "mission", "") or "").strip()
        label = (getattr(snap, "experiment", "") or "").strip() or mission_id
        idle = getattr(snap, "state", "") in ("idle", "") and not getattr(snap, "queue_len", 0)
        if mission_id and not idle:
            self.recorder.set_run_id(mission_id)
            self.recorder.set_experiment_name(label)
        elif idle:
            self.recorder.clear_experiment_name()
            self.recorder.clear_run_id()

    def _on_mission_finished(self, name: str, result: str) -> None:
        """Close the files a mission leaves open, marking them by the mission result."""
        status = "complete" if result == "ok" else "interrupted"
        if self._scan_timer.isActive() or self.recorder.ctd_scan is not None:
            self._finish_ctd_scan(status)
        self.recorder.close_motor(status=status)
        self.recorder.close_relay(status=status)
        if not self.runner.busy and self.runner.snapshot().queue_len == 0:
            self.recorder.clear_experiment_name()
            self.recorder.clear_run_id()

    # ---- stage start and stop ----

    def _on_method_started(self, device: str, op: str, step: object) -> None:
        params = dict(step) if isinstance(step, dict) else {}
        if device == "ctd":
            self._start_ctd(op, params)
        elif op in ANALYZER_METHODS:
            self._start_analyzer(ANALYZER_METHODS[op], params)

    def _on_method_stopped(self, device: str) -> None:
        if device == "ctd":
            self.recorder.close_ctd_monitor(status="complete")
            return
        self._stop_analyzer(status="complete")

    # ---- CTD ----

    def _start_ctd(self, op: str, params: dict[str, Any]) -> None:
        """Open the CTD file for a timed scan or a monitoring stage."""
        try:
            if op == "scan":
                duration = float(params.get("duration_s", 0.0) or 0.0)
                self.recorder.start_ctd_scan(duration_s=duration, period_s=CTD_SCAN_PERIOD_S)
                first = getattr(self._get(DeviceId.CTD), "last_scan", None) or {}
                if first:
                    self.recorder.append_ctd_scan_row(first)
                self._scan_end_ts = time.time() + duration if duration > 0 else 0.0
                self._scan_timer.start()
            elif op == "monitor_start":
                self.recorder.start_ctd_monitor()
        except Exception as exc:
            log.warning("ctd recording: %s", exc)

    def _ctd_scan_tick(self) -> None:
        """Take one CTD sample per period and close the scan when its duration is up."""
        try:
            driver = self._get(DeviceId.CTD)
            if self._simulate():
                scan = driver.sim_scan_tick()
            else:
                scan = dict(getattr(driver, "last_scan", None) or {})
            if scan:
                self.recorder.append_ctd_scan_row(scan)
            if self._scan_end_ts > 0 and time.time() >= self._scan_end_ts:
                self._finish_ctd_scan("complete")
        except Exception as exc:
            log.warning("ctd scan tick: %s", exc)

    def _finish_ctd_scan(self, status: str) -> None:
        self._scan_timer.stop()
        self._scan_end_ts = 0.0
        self.recorder.close_ctd_scan(status=status)
        driver = self._get(DeviceId.CTD)
        if self._simulate() and hasattr(driver, "sim_scan_finish"):
            try:
                driver.sim_scan_finish()
            except Exception as exc:
                log.debug("sim scan finish: %s", exc)

    # ---- motor and relay ----

    def _on_device_event(self, device: str, event: str, snap: object) -> None:
        """Record a motor command issued by the mission."""
        if device != "motor" or not isinstance(snap, dict):
            return
        try:
            self.recorder.ensure_motor_session(snap)
            self.recorder.append_motor(snap, event=event)
        except Exception as exc:
            log.warning("motor recording: %s", exc)

    def _on_relay_changed(self, event: str) -> None:
        """Record the relay's channel state after an open or close."""
        try:
            driver = self._get(DeviceId.RELAY)
            slave = int(getattr(driver, "slave", 0) or 0)
            port = str(getattr(driver, "port_name", "") or "")
            if self.recorder.relay is None:
                self.recorder.start_relay(port=port, slave=slave)
            status = driver.status
            self.recorder.append_relay(
                event=event or "script",
                channel_state=list(getattr(driver, "channel_state", []) or []),
                status=getattr(status.conn, "value", str(status.conn)),
                slave=slave,
                port=port,
                message=str(status.message or ""),
            )
        except Exception as exc:
            log.warning("relay recording: %s", exc)

    # ---- analyzer ----

    def _start_analyzer(self, method: str, params: dict[str, Any]) -> None:
        """Open the analyzer file and begin draining samples from the driver."""
        driver = self._get(DeviceId.ANALYZER)
        self._analyzer_method = method
        self._analyzer_last_t = None
        try:
            self.recorder.start_analyzer(method, params, sn=getattr(driver, "serial_number", "") or "")
        except Exception as exc:
            log.warning("analyzer recording: %s", exc)
            self._analyzer_method = ""
            return
        self._analyzer_timer.start()
        if self.on_analyzer_state:
            self.on_analyzer_state(method, True)

    def _stop_analyzer(self, status: str) -> None:
        """Close the analyzer file and stop draining."""
        self._analyzer_timer.stop()
        self.recorder.close_analyzer(status=status)
        method = self._analyzer_method
        self._analyzer_method = ""
        self._analyzer_last_t = None
        if method and self.on_analyzer_state:
            self.on_analyzer_state(method, False)

    def poll_analyzer(self) -> None:
        """Drain the driver once and write whatever it returned.

        Runs on the Qt thread, like the rest of the recorder. Draining the driver
        takes its lock for a moment only; the simulated driver returns at once.
        """
        method = self._analyzer_method
        if not method:
            return
        driver = self._get(DeviceId.ANALYZER)
        simulate = bool(self._simulate())
        if driver.status.conn == ConnState.DISCONNECTED and not simulate:
            self._stop_analyzer(status="interrupted")
            return
        try:
            if method.upper() in _AC_METHODS:
                self._write_impedance(driver, method, driver.get_eis_values())
            else:
                self._write_dc(driver, method, driver.get_values())
            ended = bool(driver.is_end())
        except Exception as exc:
            log.debug("analyzer poll: %s", exc)
            return
        if ended:
            if not simulate:
                self._mark_analyzer_idle(driver)
            self._stop_analyzer(status="complete")

    @staticmethod
    def _mark_analyzer_idle(driver: Any) -> None:
        """Return a real analyzer to idle once its experiment has ended."""
        try:
            driver.mark_experiment_idle()
        except Exception:
            driver.status.work = WorkState.IDLE
            driver.status.conn = ConnState.ONLINE

    def _write_dc(self, driver: Any, method: str, points: list[tuple[float, float, float]]) -> None:
        """Write (E, I, t) samples, skipping repeats and anything that goes back in time."""
        if not points:
            return
        driver.note_data_received()
        sn = getattr(driver, "serial_number", "") or ""
        for volt, amp, t in sorted(points, key=lambda p: float(p[2])):
            t = float(t)
            last = self._analyzer_last_t
            if last is not None and (abs(t - last) < 1e-9 or t < last):
                continue
            self._analyzer_last_t = t
            if self.on_analyzer_sample:
                self.on_analyzer_sample(method, {"v": volt, "i": amp, "t": t})
            self.recorder.append_analyzer(t_s=t, e_v=volt, i_a=amp, method=method, sn=sn)

    def _write_impedance(self, driver: Any, method: str, points: list[dict[str, float]]) -> None:
        """Write EIS or Mott-Schottky points."""
        if not points:
            return
        driver.note_data_received()
        sn = getattr(driver, "serial_number", "") or ""
        for point in points:
            if not isinstance(point, dict):
                continue
            point = dict(point)
            if method.upper() == "IMPE":
                point["inv_c2"] = inverse_capacitance_squared(
                    float(point.get("freq", 0)), float(point.get("imag", 0))
                )
                t_s = e_v = float(point.get("bias", 0))
                i_a = 0.0
            else:
                t_s = float(point.get("freq", 0))
                e_v = float(point.get("real", 0))
                i_a = float(point.get("imag", 0))
            if self.on_analyzer_sample and not self.on_analyzer_sample(method, point):
                continue
            self.recorder.append_analyzer(t_s=t_s, e_v=e_v, i_a=i_a, method=method, sn=sn, eis=point)

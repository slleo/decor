from __future__ import annotations
from app.i18n import tr

import logging
import re
import time
from typing import Any, Optional

from app.core.bus import bus
from app.core.device_log import api_call
from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState
from app.drivers.base import BaseDriver
from app.drivers.serial_port import SerialSession

log = logging.getLogger("decor.ctd")

# AML column-name aliases → canonical keys (site layout / DISPLAY SENSORS)
_COL_ALIASES: dict[str, str] = {
    "date": "Date",
    "time": "Time",
    "vbat": "Vbat",
    "battery": "Vbat",
    "bat": "Vbat",
    "cond": "Cond",
    "conductivity": "Cond",
    "tempct": "TempCT",
    "tempsvt": "TempCT",
    "temp": "TempCT",
    "temperature": "TempCT",
    "do": "DO",
    "do2": "DO",
    "dissolvedoxygen": "DO",
    "oxygen": "DO",
    "o2": "DO",
    "tempdo": "TempDO",
    "pressure": "Pressure",
    "pres": "Pressure",
    "amtv": "AMT_V",
    "ampph": "AMP_PH",
    "ph": "AMP_PH",
    "salinity": "Salinity",
    "sal": "Salinity",
    "density": "Density",
    "den": "Density",
    "depth": "Depth",
    "dep": "Depth",
    # legacy names from older UI / CSV
    "soundvelocity": "SoundVelocity",
    "sv": "SoundVelocity",
    "sound": "SoundVelocity",
    "turbidity": "Turbidity",
}

# UI display order & labels — matches site Columns after Date,Time
_MEASURE_ORDER = (
    "Vbat",
    "Cond",
    "TempCT",
    "DO",
    "TempDO",
    "Pressure",
    "AMT_V",
    "AMP_PH",
    "Salinity",
    "Density",
    "Depth",
)

_LABEL_UI: dict[str, str] = {
    "Vbat": "Vbat",
    "Cond": "Cond",
    "TempCT": "TempCT",
    "DO": "DO",
    "TempDO": "TempDO",
    "Pressure": "Pressure",
    "AMT_V": "AMT_V",
    "AMP_PH": "AMP_PH",
    "Salinity": "Salinity",
    "Density": "Density",
    "Depth": "Depth",
    "Date": "日期",
    "Time": "时间",
    "SoundVelocity": "SoundVelocity",
    "Turbidity": "Turbidity",
}

# When metadata missing but Date,Time prefix detected — site sensor layout
_DEFAULT_AFTER_DATETIME = _MEASURE_ORDER

_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$")
_TIME_RE = re.compile(r"^\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?$")


def canonicalize_column(name: str) -> str:
    key = re.sub(r"[^A-Za-z0-9]+", "", (name or "").strip()).lower()
    return _COL_ALIASES.get(key, (name or "").strip() or "Unknown")


def looks_like_date(token: str) -> bool:
    return bool(_DATE_RE.match((token or "").strip()))


def looks_like_time(token: str) -> bool:
    return bool(_TIME_RE.match((token or "").strip()))


class CtdDriver(BaseDriver):
    """AML-3 / AML-6 XC ASCII CLI over serial.

    Column-based SCAN/MONITOR lines (factory default) start with Date,Time then
    sensor columns as reported by DISPLAY SENSORS → [MeasurementMetadata] Columns=…
    See AML XC user manual Appendix B / Measurement Metadata.
    """

    device_id = DeviceId.CTD

    def __init__(self, simulate: bool = False) -> None:
        super().__init__(simulate)
        self.ser = SerialSession(baud=115200, timeout=1.5)
        self._monitoring = False
        self.last_scan: dict[str, str] = {}
        # Canonical column names for the measurement stream (includes Date/Time if present)
        self.scan_columns: list[str] = []
        self.sensor_meta_raw: str = ""
        self._sim_scan_end_ts = 0.0  # simulation: when CTD scan completes

    def connect(self, **kwargs: Any) -> None:
        port = str(kwargs.get("port", "") or "")
        baud = int(kwargs.get("baud", 115200))
        with api_call("CTD", "connect", port=port, baud=baud) as call:
            with self._lock:
                if self.simulate:
                    self.scan_columns = ["Date", "Time", *_DEFAULT_AFTER_DATETIME]
                    self._mark(ConnState.ONLINE, "Sim connected", work=WorkState.IDLE)
                    call.set_detail("simulate")
                    return
                self.ser.open(port, baud)
                try:
                    self.ser.write(b"\r")
                    time.sleep(0.2)
                    self.ser.read(256)
                except Exception:
                    pass
                # 握手：要求 VERSION 应答，避免空口假在线
                try:
                    self.ser.write(b"DISPLAY VERSION\r")
                    time.sleep(0.4)
                    resp = self.ser.read(512) or b""
                except Exception as e:
                    resp = b""
                    log.debug("CTD version probe: %s", e)
                text = resp.decode("ascii", errors="ignore")
                if not text.strip():
                    try:
                        self.ser.close()
                    except Exception:
                        pass
                    self._mark(ConnState.DISCONNECTED, tr("drv.no_response"), work=WorkState.IDLE)
                    raise RuntimeError(
                        f"CTD no-response: {port}@{baud} (check power/baud/interface)"
                    )
                self._mark(ConnState.ONLINE, f"Connected {port}@{baud}", work=WorkState.IDLE)
                bus.log_line.emit(time.strftime("%H:%M:%S"), "CTD", "SYS", f"open {port}")
                call.set_detail(f"open {port}@{baud}")
        # Outside lock: query column metadata (may take a moment)
        try:
            self.refresh_column_metadata()
        except Exception as e:
            log.warning("CTD metadata refresh failed: %s", e)

    def disconnect(self) -> None:
        with self._lock:
            self._monitoring = False
            self.ser.close()
            self.scan_columns = []
            self._mark(ConnState.DISCONNECTED, "Disconnected", work=WorkState.IDLE)

    def send_command(self, cmd: str, wait: float = 0.3, read_size: int = 4096) -> str:
        with api_call("CTD", "send_command", cmd=cmd, wait=wait) as call:
            with self._lock:
                cmd = cmd.strip()
                if self.simulate:
                    if cmd.upper() in ("SCAN", "MSCAN"):
                        # 模拟模式下返回带变化的传感器数据
                        out = self._generate_sim_scan_line()
                        self._parse_scan_line(out)
                    elif "SENSOR" in cmd.upper():
                        cols = "Date,Time," + ",".join(_DEFAULT_AFTER_DATETIME)
                        out = (
                            "[MeasurementMetadata]\r\n"
                            f"Columns={cols}\r\n"
                            "Units=yyyy-mm-dd,hh:mm:ss.ss,V,mS/cm,C,umol/L,C,dbar,"
                            "V,pH,PSU,kg/m3,m"
                        )
                        self._apply_columns_line(cols)
                    elif "VERSION" in cmd.upper() or cmd.upper() == "DISPLAY VERSION":
                        out = "AML-3 XC FW-DEMO SN-SIM"
                    else:
                        out = f"OK ({cmd})"
                    bus.log_line.emit(time.strftime("%H:%M:%S"), "CTD", "TX", cmd)
                    bus.log_line.emit(time.strftime("%H:%M:%S"), "CTD", "RX", out[:200])
                    call.set_detail(out[:80])
                    return out

                bus.log_line.emit(time.strftime("%H:%M:%S"), "CTD", "TX", cmd)
                self.ser.write((cmd + "\r").encode("ascii", errors="ignore"))
                time.sleep(wait)
                raw = self.ser.read(read_size)
                text = raw.decode("ascii", errors="replace").strip()
                bus.log_line.emit(time.strftime("%H:%M:%S"), "CTD", "RX", text[:200])
                call.set_detail(text[:80] if text else "(empty)")
                return text

    def refresh_column_metadata(self) -> list[str]:
        """Query DISPLAY SENSORS and parse MeasurementMetadata Columns=…"""
        text = self.send_command("DISPLAY SENSORS", wait=0.6, read_size=8192)
        self.sensor_meta_raw = text
        cols = self._parse_measurement_columns(text)
        if cols:
            self.scan_columns = cols
            log.info("CTD columns: %s", ",".join(cols))
            bus.log_line.emit(
                time.strftime("%H:%M:%S"),
                "CTD",
                "SYS",
                "columns " + ",".join(cols),
            )
        return list(self.scan_columns)

    def scan(self, duration_s: float = 0.0) -> str:
        if self.simulate:
            with self._lock:
                self._monitoring = False  # a timed scan supersedes an idle MONITOR session
        if self.simulate and duration_s > 0:
            self._sim_scan_end_ts = time.time() + duration_s
            self._mark(ConnState.BUSY, f"Scanning {duration_s}s...", work=WorkState.RUNNING)
        text = self.send_command("SCAN", wait=0.5, read_size=4096)
        self._parse_scan_line(text)
        if self.simulate:
            self._sim_scan_start_ts = time.time()
            self.sim_scan_tick()
        return text

    def sim_scan_tick(self) -> dict[str, str]:
        """Simulate mode: advance the synthetic sensor by one sample and return it.

        Called by the mission recorder at its fixed sampling period, so each tick
        yields a new, time-varying row (independent of health_check cadence).
        """
        with self._lock:
            if not self.simulate:
                return dict(self.last_scan)
            self._parse_scan_line(self._generate_sim_scan_line())
            return dict(self.last_scan)

    def sim_scan_active(self) -> bool:
        """True while a simulated timed scan has not yet reached its end time."""
        return self.simulate and self._sim_scan_end_ts > 0 and time.time() < self._sim_scan_end_ts

    def sim_scan_finish(self) -> None:
        """Simulate mode: mark the timed scan complete so the stage ends on duration."""
        with self._lock:
            if not self.simulate:
                return
            self._sim_scan_end_ts = 0.0
            self._mark(ConnState.ONLINE, "Sim scan complete", work=WorkState.IDLE, latency_ms=self.sim_latency())

    def _generate_sim_scan_line(self) -> str:
        """Generate sim scan data with gentle time-varying sensor values."""
        t = time.time()
        # Base offsets drift with a ~1 min period so a 50 s scan shows a clear trend
        s = t * 0.35  # drift index (rad/s scale)
        import math
        vbat     = 12.6  - 0.02 * math.sin(s * 0.3)
        cond     = 5.873 + 0.012 * math.sin(s * 0.7 + 1.0)
        temp_ct  = 26.28 + 0.15  * math.sin(s * 0.4 + 0.5)
        do       = 258.2 + 1.8   * math.sin(s * 0.5 + 2.0)
        temp_do  = 26.15 + 0.10  * math.sin(s * 0.35 + 1.5)
        pressure = 1.234 + 0.008 * math.sin(s * 0.6)
        amp_v    = 0.512 - 0.005 * math.sin(s * 0.8 + 0.3)
        amp_ph   = -0.742 + 0.03 * math.sin(s * 0.45 + 2.5)
        salinity = 35.12 + 0.30  * math.sin(s * 0.55 + 1.2)
        density  = 1024.5 + 0.40 * math.sin(s * 0.25 + 0.8)
        depth    = 2.15  + 0.20  * math.sin(s * 0.65 + 1.8)
        return (
            f"{time.strftime('%Y-%m-%d')},{time.strftime('%H:%M:%S')},"
            f"{vbat:.3f},{cond:.6f},{temp_ct:.5f},{do:.5f},{temp_do:.2f},"
            f"{pressure:.3f},{amp_v:.3f},{amp_ph:.6f},{salinity:.2f},{density:.1f},{depth:.2f}"
        )

    def start_monitor(self) -> None:
        with self._lock:
            self._monitoring = True
            self.status.work = WorkState.RUNNING
        self.send_command("MONITOR", wait=0.2)

    def stop_monitor(self) -> None:
        """Send Enter to stop (robust mode may need 3x)."""
        with self._lock:
            self._monitoring = False
            self.status.work = WorkState.IDLE
            if self.simulate:
                return
            for _ in range(3):
                try:
                    self.ser.write(b"\r")
                    time.sleep(0.15)
                    self.ser.read(512)
                except Exception:
                    break

    def read_monitor_chunk(self) -> str:
        with self._lock:
            if self.simulate:
                line = (
                    f"{time.strftime('%Y-%m-%d')},{time.strftime('%H:%M:%S')},"
                    "12.6,5.873436,26.28241,258.26001,26.15,1.234,"
                    "0.512,-0.742517,35.12,1024.5,2.15"
                )
                self._parse_scan_line(line)
                return line
            if not self.ser.is_open:
                return ""
            raw = self.ser.read(1024)
            text = raw.decode("ascii", errors="replace")
            for line in text.splitlines():
                if line.strip() and not line.strip().startswith(">"):
                    self._parse_scan_line(line.strip())
            return text

    def display_scan(self) -> dict[str, str]:
        """Ordered UI labels (Date/Time omitted from primary table)."""
        out: dict[str, str] = {}
        for key in _MEASURE_ORDER:
            if key in self.last_scan:
                out[_LABEL_UI.get(key, key)] = self.last_scan[key]
        # Any extra sensor not in preferred order
        for key, val in self.last_scan.items():
            if key in ("Date", "Time") or key.startswith("_"):
                continue
            label = _LABEL_UI.get(key, key)
            if label not in out:
                out[label] = val
        return out

    def _parse_measurement_columns(self, text: str) -> list[str]:
        """Extract Columns=… under MeasurementMetadata (AML manual)."""
        lines = [ln.strip() for ln in text.replace("\r", "\n").split("\n")]
        in_meas = False
        for ln in lines:
            low = ln.lower()
            if "[measurementmetadata]" in low.replace(" ", ""):
                in_meas = True
                continue
            if in_meas and ln.startswith("[") and "measurementmetadata" not in low.replace(" ", ""):
                break
            if low.startswith("columns="):
                return self._apply_columns_line(ln.split("=", 1)[1])
            # Some FW prints without being inside the section header we saw
            if "columns=" in low and ("date" in low or "time" in low or "temp" in low):
                return self._apply_columns_line(ln.split("=", 1)[1])
        return []

    def _apply_columns_line(self, csv_names: str) -> list[str]:
        names = [canonicalize_column(p) for p in csv_names.split(",") if p.strip()]
        self.scan_columns = names
        return names

    def _infer_columns(self, parts: list[str]) -> list[str]:
        has_dt = len(parts) >= 2 and looks_like_date(parts[0]) and looks_like_time(parts[1])
        meta = self.scan_columns
        meta_has_dt = bool(meta) and meta[0] == "Date" and (len(meta) < 2 or meta[1] == "Time")
        # Prefer DISPLAY SENSORS metadata when it matches the line shape (esp. Date,Time prefix)
        if meta and len(meta) <= len(parts) and (not has_dt or meta_has_dt):
            return meta
        if has_dt:
            n_vals = len(parts) - 2
            sensors = list(_DEFAULT_AFTER_DATETIME)
            if n_vals > len(sensors):
                sensors.extend(f"Value{i}" for i in range(len(sensors), n_vals))
            cols = ["Date", "Time", *sensors[:n_vals]]
            if not self.scan_columns or not meta_has_dt:
                self.scan_columns = cols
            return cols
        # Legacy minimal fallback (no Date/Time prefix)
        n = len(parts)
        legacy = list(_DEFAULT_AFTER_DATETIME)
        return (legacy + [f"Value{i}" for i in range(len(legacy), n)])[:n]

    def _parse_scan_line(self, text: str) -> None:
        lines = [ln.strip() for ln in text.replace("\r", "\n").split("\n") if ln.strip()]
        # Prefer last numeric-looking CSV line (skip prompts / headers)
        line = ""
        for ln in reversed(lines):
            if ln.startswith(">") or ln.startswith("["):
                continue
            if "Columns=" in ln or "Units=" in ln:
                continue
            if "," in ln:
                line = ln
                break
        if not line:
            return
        if "*" in line:
            line = line.split("*", 1)[0]
        parts = [p.strip() for p in line.split(",") if p.strip() != ""]
        if len(parts) < 1:
            return
        cols = self._infer_columns(parts)
        mapped: dict[str, str] = {}
        for i, raw in enumerate(parts):
            name = cols[i] if i < len(cols) else f"Value{i}"
            mapped[name] = raw
        # Measurement dict excludes Date/Time (wrongly treated as Cond/Temp before)
        measure = {k: v for k, v in mapped.items() if k not in ("Date", "Time")}
        if measure:
            self.last_scan = measure
            # Keep stamp separately when present
            if "Date" in mapped:
                self.last_scan["_date"] = mapped["Date"]
            if "Time" in mapped:
                self.last_scan["_time"] = mapped["Time"]

    def health_check(self, timeout_s: float = 1.5) -> DeviceStatus:
        with self._lock:
            if self.status.conn == ConnState.DISCONNECTED and not self.simulate:
                return self.status
            if self.simulate:
                # Check if simulated scan has completed
                if self.status.work == WorkState.RUNNING:
                    if self._sim_scan_end_ts > 0 and time.time() >= self._sim_scan_end_ts:
                        self._sim_scan_end_ts = 0.0
                        return self._mark(
                            ConnState.ONLINE, "Sim scan complete", work=WorkState.IDLE, latency_ms=self.sim_latency()
                        )
                    # 在模拟扫描时定期更新数据（每次 health_check 调用生成新行）
                    sim_line = self._generate_sim_scan_line()
                    self._parse_scan_line(sim_line)
                    return self._mark(
                        ConnState.BUSY, "Sim SCAN active", work=WorkState.RUNNING, latency_ms=self.sim_latency()
                    )
                if self._monitoring:
                    return self._mark(
                        ConnState.BUSY, "Sim MONITOR active", work=WorkState.RUNNING, latency_ms=self.sim_latency()
                    )
                return self._mark(
                    ConnState.ONLINE, "Sim idle", work=WorkState.IDLE, latency_ms=self.sim_latency()
                )
            if not self.ser.is_open:
                return self.apply_health_result(False, "Serial closed", 0)
            if self._monitoring:
                return self._mark(
                    ConnState.BUSY, "MONITOR active", work=WorkState.RUNNING
                )
            old = self.ser.timeout
            self.ser.timeout = timeout_s
            try:
                t0 = time.perf_counter()
                self.ser.write(b"DISPLAY VERSION\r")
                time.sleep(0.25)
                raw = self.ser.read(512)
                ms = (time.perf_counter() - t0) * 1000
                text = raw.decode("ascii", errors="replace")
                ok = len(raw) > 0
                if not ok:
                    return self.apply_health_result(False, "No heartbeat", ms)
                ver = text.strip().splitlines()[0][:80] if text.strip() else "OK"
                return self._mark(
                    ConnState.ONLINE,
                    tr("drv.ctd_idle").format(ver=ver),
                    work=WorkState.IDLE,
                    latency_ms=ms,
                )
            except Exception as e:
                log.warning("ctd health: %s", e)
                return self.apply_health_result(False, str(e), 0)
            finally:
                self.ser.timeout = old

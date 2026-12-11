from __future__ import annotations
from app.i18n import tr

import time
import atexit
import csv
import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, TextIO

log = logging.getLogger("decor.data")

_DATA_ROOT: Optional[Path] = None
_OPEN_WRITERS: list["CrashSafeCsvSession"] = []
_REGISTRY_LOCK = threading.Lock()
_ATEXIT_DONE = False

# Shown in CSV first column when not running under a mission/flow
_DEFAULT_EXPERIMENT = "none"
_DEFAULT_RUN_ID = "default"
_DEVICE_KINDS = ("analyzer", "ctd", "motor", "relay")


def set_data_root(root: str | Path) -> Path:
    """Configure and create ROOT/data with default/<device> and logs/."""
    global _DATA_ROOT
    path = Path(root)
    path.mkdir(parents=True, exist_ok=True)
    (path / "logs").mkdir(parents=True, exist_ok=True)
    for kind in _DEVICE_KINDS:
        (path / _DEFAULT_RUN_ID / kind).mkdir(parents=True, exist_ok=True)
    _DATA_ROOT = path
    _ensure_atexit()
    log.info("data root ready · %s", path.resolve())
    return path


def data_root() -> Path:
    return _DATA_ROOT or Path("data")


def _ensure_atexit() -> None:
    global _ATEXIT_DONE
    if _ATEXIT_DONE:
        return
    _ATEXIT_DONE = True
    atexit.register(close_all_sessions)


def close_all_sessions() -> None:
    """Best-effort flush on process exit / crash teardown."""
    with _REGISTRY_LOCK:
        writers = list(_OPEN_WRITERS)
    for w in writers:
        try:
            w.close(status="interrupted")
        except Exception:
            log.exception("close session failed")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _safe_token(text: str, fallback: str = "NA") -> str:
    s = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (text or "").strip())
    return s[:48] if s else fallback


class CrashSafeCsvSession:
    """
    Line-append CSV with flush + fsync after every row so abrupt exits keep data.

    Sidecar JSON records session meta and status (recording/complete/interrupted).
    """

    def __init__(
        self,
        path: Path,
        fieldnames: list[str],
        *,
        meta: Optional[dict[str, Any]] = None,
        fsync_every: int = 1,
        defaults: Optional[dict[str, Any]] = None,
    ) -> None:
        self.path = path
        self.fieldnames = fieldnames
        self.meta = dict(meta or {})
        self.defaults = dict(defaults or {})
        self.fsync_every = max(1, int(fsync_every))
        self._fp: Optional[TextIO] = None
        self._writer: Optional[csv.DictWriter] = None
        self._rows = 0
        self._lock = threading.RLock()
        self._closed = False
        self._sidecar_mono = 0.0  # monotonic time of the last sidecar write
        self.meta.setdefault("started_at", datetime.now().isoformat(timespec="seconds"))
        self.meta["csv"] = str(path.name)
        self.meta["status"] = "recording"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = open(path, "a", encoding="utf-8", newline="", buffering=1)
        self._writer = csv.DictWriter(self._fp, fieldnames=fieldnames, extrasaction="ignore")
        if path.stat().st_size == 0:
            self._writer.writeheader()
            self._persist(force_fsync=True)
        self._write_sidecar()
        with _REGISTRY_LOCK:
            _OPEN_WRITERS.append(self)
        log.info("recording → %s", path)

    @property
    def rows(self) -> int:
        return self._rows

    def append(self, row: dict[str, Any]) -> None:
        with self._lock:
            if self._closed or self._writer is None or self._fp is None:
                return
            out = {k: row.get(k, self.defaults.get(k, "")) for k in self.fieldnames}
            for k, v in self.defaults.items():
                if k in out and out[k] in ("", None):
                    out[k] = v
            if "wall_time" in self.fieldnames and out.get("wall_time") in ("", None):
                out["wall_time"] = datetime.now().isoformat(timespec="milliseconds")
            self._writer.writerow(out)
            self._rows += 1
            self._persist(force_fsync=(self._rows % self.fsync_every == 0))
            # Keep `rows`/`updated_at` in the sidecar current for long-lived sessions
            # (e.g. the daily run log) without rewriting it for every sample.
            if time.monotonic() - self._sidecar_mono >= self.SIDECAR_REFRESH_S:
                self._write_sidecar()

    def _persist(self, *, force_fsync: bool) -> None:
        if self._fp is None:
            return
        try:
            self._fp.flush()
            if force_fsync:
                os.fsync(self._fp.fileno())
        except OSError as e:
            log.warning("fsync failed %s: %s", self.path, e)

    def _sidecar_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".meta.json")

    SIDECAR_REFRESH_S = 2.0

    def _write_sidecar(self) -> None:
        self._sidecar_mono = time.monotonic()
        payload = dict(self.meta)
        payload["rows"] = self._rows
        payload["updated_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            tmp = self._sidecar_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._sidecar_path())
        except OSError as e:
            log.warning("sidecar write failed: %s", e)

    def close(self, status: str = "complete") -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.meta["status"] = status
            self.meta["ended_at"] = datetime.now().isoformat(timespec="seconds")
            self.meta["rows"] = self._rows
            try:
                self._persist(force_fsync=True)
            except Exception:
                pass
            if self._fp is not None:
                try:
                    self._fp.close()
                except Exception:
                    pass
            self._fp = None
            self._writer = None
            self._write_sidecar()
        with _REGISTRY_LOCK:
            if self in _OPEN_WRITERS:
                _OPEN_WRITERS.remove(self)
        log.info("recording closed (%s) rows=%s · %s", status, self._rows, self.path)


class DataRecorder:
    """Facade used by MainWindow for Analyzer / CTD / Motor / Relay sessions.

    Layout::

        data/<run_id>/analyzer|ctd|motor|relay/*.csv   # run_id = mission unique id
        data/default/...                              # idle / no mission
        data/logs/YYYYMMDD_runlog.csv                 # health / link run log
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = set_data_root(root or data_root())
        self.analyzer: Optional[CrashSafeCsvSession] = None
        self.ctd_monitor: Optional[CrashSafeCsvSession] = None
        self.ctd_scan: Optional[CrashSafeCsvSession] = None
        self.motor: Optional[CrashSafeCsvSession] = None
        self.relay: Optional[CrashSafeCsvSession] = None
        self.status_log: Optional[CrashSafeCsvSession] = None
        self._experiment_name = _DEFAULT_EXPERIMENT
        self._run_id = _DEFAULT_RUN_ID
        self._last_ctd_fingerprint = ""
        self._last_motor_fingerprint = ""
        self._last_relay_fingerprint = ""
        self._last_status_fp: dict[str, str] = {}
        self._status_day = ""

    def set_experiment_name(self, name: str) -> None:
        """Active experiment label for the first CSV column (名称/样品, or 无)."""
        text = (name or "").strip()
        self._experiment_name = text if text else _DEFAULT_EXPERIMENT

    def clear_experiment_name(self) -> None:
        self._experiment_name = _DEFAULT_EXPERIMENT

    @property
    def experiment_name(self) -> str:
        return self._experiment_name or _DEFAULT_EXPERIMENT

    def set_run_id(self, run_id: str | None) -> None:
        """Directory bucket under data/: mission unique id, or default when idle."""
        text = (run_id or "").strip()
        new_id = _safe_token(text, fallback=_DEFAULT_RUN_ID) if text else _DEFAULT_RUN_ID
        if new_id == self._run_id:
            return
        prev = self._run_id
        self._run_id = new_id
        self._ensure_run_dirs(new_id)
        log.info("data run scope %s → %s", prev, new_id)
        # Long-lived sessions: close so next sample opens under the new folder
        self._rotate_scope_sessions()

    def clear_run_id(self) -> None:
        self.set_run_id(None)

    @property
    def run_id(self) -> str:
        return self._run_id or _DEFAULT_RUN_ID

    def _ensure_run_dirs(self, run_id: str) -> None:
        base = self.root / run_id
        base.mkdir(parents=True, exist_ok=True)
        for kind in _DEVICE_KINDS:
            (base / kind).mkdir(parents=True, exist_ok=True)

    def _device_dir(self, kind: str) -> Path:
        path = self.root / self.run_id / kind
        path.mkdir(parents=True, exist_ok=True)
        return path

    def device_dir(self, kind: str) -> Path:
        """Public path for device CSVs under the current run bucket."""
        return self._device_dir(kind)

    def _rotate_scope_sessions(self) -> None:
        """Close open device CSVs when run bucket changes (except daily logs)."""
        self.close_analyzer(status="interrupted")
        self.close_ctd_monitor(status="interrupted")
        self.close_ctd_scan(status="interrupted")
        self.close_motor(status="interrupted")
        self.close_relay(status="interrupted")

    def _exp_defaults(self) -> dict[str, Any]:
        return {"experiment_name": self.experiment_name}


    def start_analyzer(
        self,
        method: str,
        params: dict[str, Any],
        *,
        sn: str = "",
    ) -> Path:
        self.close_analyzer(status="interrupted")
        sn_tok = _safe_token(sn or "SIM")
        name = f"{_stamp()}_{_safe_token(method)}_{sn_tok}.csv"
        path = self._device_dir("analyzer") / name
        fields = [
            "experiment_name",
            "wall_time",
            "t_s",
            "E_V",
            "I_A",
            "method",
            "sn",
        ]
        if method.upper() in ("EIS", "IMPE"):
            fields = [
                "experiment_name",
                "wall_time",
                "t_s",
                "E_V",
                "I_A",
                "freq_Hz",
                "Z_real",
                "Z_imag",
                "Z_mod",
                "phase_deg",
                "method",
                "sn",
            ]
            if method.upper() == "IMPE":
                fields = [
                    "experiment_name",
                    "wall_time",
                    "bias_V",
                    "freq_Hz",
                    "Z_real",
                    "Z_imag",
                    "Z_mod",
                    "phase_deg",
                    "inv_C2",
                    "method",
                    "sn",
                ]
        self.analyzer = CrashSafeCsvSession(
            path,
            fields,
            meta={
                "device": "analyzer",
                "method": method,
                "params": params,
                "sn": sn,
                "experiment_name": self.experiment_name,
            },
            defaults=self._exp_defaults(),
            fsync_every=1,
        )
        return path

    def append_analyzer(
        self,
        *,
        t_s: float,
        e_v: float,
        i_a: float,
        method: str = "",
        sn: str = "",
        eis: Optional[dict[str, float]] = None,
    ) -> None:
        if self.analyzer is None:
            return
        row: dict[str, Any] = {
            "experiment_name": self.experiment_name,
            "t_s": f"{t_s:.6g}",
            "E_V": f"{e_v:.8g}",
            "I_A": f"{i_a:.8g}",
            "method": method,
            "sn": sn,
        }
        if eis:
            row.update(
                {
                    "freq_Hz": f"{eis.get('freq', float('nan')):.8g}",
                    "Z_real": f"{eis.get('real', float('nan')):.8g}",
                    "Z_imag": f"{eis.get('imag', float('nan')):.8g}",
                    "Z_mod": f"{eis.get('z', float('nan')):.8g}",
                    "phase_deg": f"{eis.get('phase', float('nan')):.8g}",
                }
            )
            if "bias" in eis:
                row["bias_V"] = f"{eis.get('bias', float('nan')):.8g}"
            if "inv_c2" in eis:
                row["inv_C2"] = f"{eis.get('inv_c2', float('nan')):.8g}"
        self.analyzer.append(row)

    def close_analyzer(self, status: str = "complete") -> None:
        if self.analyzer is not None:
            self.analyzer.close(status=status)
            self.analyzer = None


    _CTD_FIELDS = [
        "experiment_name",
        "wall_time",
        "date",
        "time",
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
    ]

    def start_ctd_monitor(self) -> Path:
        self.close_ctd_monitor(status="interrupted")
        path = self._device_dir("ctd") / f"{_stamp()}_monitor.csv"
        self.ctd_monitor = CrashSafeCsvSession(
            path,
            list(self._CTD_FIELDS),
            meta={
                "device": "ctd",
                "mode": "monitor",
                "experiment_name": self.experiment_name,
            },
            defaults=self._exp_defaults(),
            fsync_every=1,
        )
        self._last_ctd_fingerprint = ""
        return path

    def _ctd_row_from_scan(self, data: dict[str, str]) -> dict[str, Any]:
        """Map driver last_scan → CSV row. Ignore Date/Time as sensors."""
        row: dict[str, Any] = {
            "experiment_name": self.experiment_name,
            "date": data.get("_date", data.get("Date", "")),
            "time": data.get("_time", data.get("Time", "")),
        }
        for key in (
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
        ):
            row[key] = data.get(key, "")
        return row

    def append_ctd_scan_dict(self, data: dict[str, str], *, to_monitor: bool = False) -> None:
        """Write a parsed last_scan; skip exact duplicates for monitor stream."""
        if to_monitor and self.ctd_monitor is None:
            return
        row = self._ctd_row_from_scan(data)
        fp = "|".join(
            str(row.get(k, ""))
            for k in (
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
        )
        if to_monitor and fp and fp == self._last_ctd_fingerprint:
            return
        if to_monitor:
            self._last_ctd_fingerprint = fp
            if self.ctd_monitor is not None:
                self.ctd_monitor.append(row)
            return
        if self.ctd_scan is None:
            path = self._device_dir("ctd") / f"{_stamp()}_scan.csv"
            self.ctd_scan = CrashSafeCsvSession(
                path,
                list(self._CTD_FIELDS),
                meta={
                    "device": "ctd",
                    "mode": "scan",
                    "experiment_name": self.experiment_name,
                },
                defaults=self._exp_defaults(),
                fsync_every=1,
            )
        self.ctd_scan.append(row)

    def start_ctd_scan(self, *, duration_s: float = 0.0, period_s: float = 1.0) -> Path:
        """Open a fresh timed-scan CSV (mission CTD scan stage)."""
        self.close_ctd_scan(status="interrupted")
        path = self._device_dir("ctd") / f"{_stamp()}_scan.csv"
        self.ctd_scan = CrashSafeCsvSession(
            path,
            list(self._CTD_FIELDS),
            meta={
                "device": "ctd",
                "mode": "scan",
                "sample_period_s": float(period_s),
                "duration_s": float(duration_s),
                "experiment_name": self.experiment_name,
            },
            defaults=self._exp_defaults(),
            fsync_every=1,
        )
        return path

    def append_ctd_scan_row(self, data: dict[str, str]) -> None:
        """Fixed-rate scan sample: every call writes a row (no duplicate filter)."""
        if self.ctd_scan is None or not data:
            return
        self.ctd_scan.append(self._ctd_row_from_scan(data))

    def close_ctd_monitor(self, status: str = "complete") -> None:
        if self.ctd_monitor is not None:
            self.ctd_monitor.close(status=status)
            self.ctd_monitor = None
        self._last_ctd_fingerprint = ""

    def close_ctd_scan(self, status: str = "complete") -> None:
        if self.ctd_scan is not None:
            self.ctd_scan.close(status=status)
            self.ctd_scan = None


    _MOTOR_FIELDS = [
        "experiment_name",
        "wall_time",
        "event",
        "rpm",
        "direction",
        "deg",
        "counts",
        "speed_param",
        "work",
        "message",
        "slave",
        "port",
    ]

    def start_motor(self, *, port: str = "", slave: int = 1) -> Path:
        self.close_motor(status="interrupted")
        path = self._device_dir("motor") / f"{_stamp()}_status.csv"
        self.motor = CrashSafeCsvSession(
            path,
            list(self._MOTOR_FIELDS),
            meta={
                "device": "motor",
                "mode": "status",
                "port": port,
                "slave": slave,
                "experiment_name": self.experiment_name,
            },
            defaults=self._exp_defaults(),
            fsync_every=1,
        )
        self._last_motor_fingerprint = ""
        return path

    def ensure_motor_session(self, snap: dict[str, Any] | None = None) -> None:
        """Open the motor CSV for the current run bucket if not already open."""
        if self.motor is not None:
            return
        snap = snap or {}
        self.start_motor(
            port=str(snap.get("port") or ""),
            slave=int(snap.get("slave") or 0),
        )

    def append_motor(self, snap: dict[str, Any], *, event: str = "sample") -> None:
        """Append commanded motor state. Skip identical consecutive sample rows."""
        if self.motor is None:
            return
        row = {
            "experiment_name": self.experiment_name,
            "event": event,
            "rpm": f"{float(snap.get('rpm', 0) or 0):.4g}",
            "direction": snap.get("direction", ""),
            "deg": f"{float(snap.get('deg', 0) or 0):.4g}",
            "counts": int(snap.get("counts", 0) or 0),
            "speed_param": int(snap.get("speed_param", 0) or 0),
            "work": snap.get("work", ""),
            "message": snap.get("message", ""),
            "slave": int(snap.get("slave", 0) or 0),
            "port": snap.get("port", ""),
        }
        if event == "sample":
            fp = "|".join(
                str(row[k])
                for k in ("rpm", "direction", "deg", "counts", "speed_param", "work")
            )
            if fp == self._last_motor_fingerprint:
                return
            self._last_motor_fingerprint = fp
        else:
            self._last_motor_fingerprint = ""
        self.motor.append(row)

    def close_motor(self, status: str = "complete") -> None:
        if self.motor is not None:
            self.motor.close(status=status)
            self.motor = None
        self._last_motor_fingerprint = ""


    _RELAY_FIELDS = [
        "experiment_name",
        "wall_time",
        "event",
        "status",
        "on_count",
        "open_channels",
        "slave",
        "port",
        "message",
    ]

    def start_relay(self, *, port: str = "", slave: int = 2) -> Path:
        self.close_relay(status="interrupted")
        path = self._device_dir("relay") / f"{_stamp()}_channels.csv"
        self.relay = CrashSafeCsvSession(
            path,
            list(self._RELAY_FIELDS),
            meta={
                "device": "relay",
                "mode": "channels",
                "port": port,
                "slave": slave,
                "experiment_name": self.experiment_name,
            },
            defaults=self._exp_defaults(),
            fsync_every=1,
        )
        self._last_relay_fingerprint = ""
        return path

    def append_relay(
        self,
        *,
        event: str,
        channel_state: list[int] | None = None,
        status: str = "",
        slave: int = 0,
        port: str = "",
        message: str = "",
        skip_duplicate_sample: bool = False,
    ) -> None:
        """Record relay snapshot. open_channels = comma-separated 1-based indices that are ON."""
        if self.relay is None:
            return
        state = list(channel_state or [])
        open_chs = [str(i + 1) for i, on in enumerate(state) if on]
        on_count = len(open_chs)
        row = {
            "experiment_name": self.experiment_name,
            "event": event,
            "status": status,
            "on_count": on_count,
            "open_channels": ",".join(open_chs),
            "slave": int(slave or 0),
            "port": port or "",
            "message": message or "",
        }
        if skip_duplicate_sample and event == "sample":
            fp = f"{on_count}|{row['open_channels']}|{status}"
            if fp == self._last_relay_fingerprint:
                return
            self._last_relay_fingerprint = fp
        else:
            self._last_relay_fingerprint = ""
        self.relay.append(row)

    def close_relay(self, status: str = "complete") -> None:
        if self.relay is not None:
            self.relay.close(status=status)
            self.relay = None
        self._last_relay_fingerprint = ""


    _STATUS_FIELDS = [
        "experiment_name",
        "wall_time",
        "device",
        "conn",
        "work",
        "latency_ms",
        "message",
    ]

    _DEVICE_LABELS = {
        "analyzer": tr("device.analyzer_label"),
        "ctd": "CTD",
        "motor": tr("device.motor_label"),
        "relay": tr("device.relay_label"),
    }

    def _ensure_status_log(self) -> CrashSafeCsvSession:
        """One CSV per calendar day under data/logs/."""
        day = datetime.now().strftime("%Y%m%d")
        if self.status_log is not None and self._status_day == day:
            return self.status_log
        if self.status_log is not None:
            self.status_log.close(status="complete")
            self.status_log = None
        self._status_day = day
        logs_dir = self.root / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        path = logs_dir / f"{day}_runlog.csv"
        self.status_log = CrashSafeCsvSession(
            path,
            list(self._STATUS_FIELDS),
            meta={"device": "logs", "mode": "runlog", "day": day},
            defaults=self._exp_defaults(),
            fsync_every=5,
        )
        return self.status_log

    def append_device_status(
        self,
        *,
        device: str,
        conn: str,
        work: str,
        latency_ms: float | None = None,
        message: str = "",
        force: bool = False,
    ) -> None:
        """
        Append a run-status row from health poll / connect events.
        Dedupes identical conn+work+message for the same device (latency ignored).
        """
        did = str(device or "").lower()
        conn_s = str(conn or "")
        work_s = str(work or "")
        msg = str(message or "")
        fp = f"{conn_s}|{work_s}|{msg}"
        if not force and self._last_status_fp.get(did) == fp:
            return
        self._last_status_fp[did] = fp
        sess = self._ensure_status_log()
        lat = ""
        if latency_ms is not None and latency_ms > 0:
            lat = f"{float(latency_ms):.1f}"
        sess.append(
            {
                "experiment_name": self.experiment_name,
                "device": self._DEVICE_LABELS.get(did, did),
                "conn": conn_s,
                "work": work_s,
                "latency_ms": lat,
                "message": msg,
            }
        )

    def close_status_log(self, status: str = "complete") -> None:
        if self.status_log is not None:
            self.status_log.close(status=status)
            self.status_log = None
        self._status_day = ""
        self._last_status_fp.clear()

    def close_all(self, status: str = "interrupted", *, status_log_status: str | None = None) -> None:
        """Close every open recording.

        ``status_log_status`` lets the daily run log be closed differently from the mission
        data files: on a normal application exit the run log is a finished day's journal
        (``complete``) while a mission file cut short by the exit stays ``interrupted``.
        Crash teardown (``close_all_sessions``) does not use this and marks everything
        ``interrupted``.
        """
        self.close_analyzer(status=status)
        self.close_ctd_monitor(status=status)
        self.close_ctd_scan(status=status)
        self.close_motor(status=status)
        self.close_relay(status=status)
        self.close_status_log(status=status_log_status or status)
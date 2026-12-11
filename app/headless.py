"""Run a mission from the command line, without a window.

    python main.py --simulate --run manuscript_mission

The run uses the same scheduler, drivers and recorder as the desktop application.
Data goes to ``<root>/data`` unless ``--data-dir`` is given. The exit status is
0 when the mission ends with result ``ok``, 1 when it fails or is aborted, and
2 when the mission cannot be found or does not pass validation.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QTimer

from app.core.data_recorder import DataRecorder
from app.core.device_io import DeviceIoService
from app.core.hub import DeviceHub
from app.core.models import AppSettings, DeviceId
from app.missions.loader import load_mission
from app.missions.recording import MissionRecorder
from app.missions.runner import MissionRunner
from app.missions.validator import format_issues, validate_document
from app.scripts.jsonc import loads_jsonc

log = logging.getLogger("decor.headless")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_MISSION = 2

# Longest a headless run may take beyond the mission's own planned length.
GRACE_S = 120.0

_SIM_CONNECT = {
    DeviceId.ANALYZER: {"name": "", "prefer_com": True},
    DeviceId.MOTOR: {"port": "COM1", "baud": 9600, "slave": 1},
    DeviceId.RELAY: {"port": "COM1", "baud": 9600, "slave": 2},
    DeviceId.CTD: {"port": "COM1", "baud": 115200},
}


def find_mission_file(script_root: Path, name: str) -> Path | None:
    """Return the mission file for ``name`` (a path, or a file name in ``missions/``)."""
    candidate = Path(name)
    if candidate.is_file():
        return candidate
    missions = script_root / "missions"
    for suffix in (".json", ".jsonc"):
        path = missions / f"{name}{suffix}"
        if path.is_file():
            return path
    return None


def check_mission_file(path: Path) -> str:
    """Validate the mission document; return an empty string when it is acceptable."""
    try:
        issues = validate_document(loads_jsonc(path.read_text(encoding="utf-8")))
    except Exception as exc:
        return f"cannot read {path}: {exc}"
    return format_issues(issues) if issues else ""


def planned_length_s(mission) -> float:
    """Planned end of the last stage, used only to bound the wait."""
    end = 0.0
    for stage in mission.stages:
        if stage.skip:
            continue
        end = max(end, float(getattr(stage, "start_at_s", 0.0) or 0.0) + float(getattr(stage, "max_duration_s", 0.0) or 0.0))
    return end


def connect_simulated_devices(hub: DeviceHub) -> None:
    """Bring every simulated driver online, as the desktop application does at start-up."""
    for device_id, kwargs in _SIM_CONNECT.items():
        try:
            hub.get(device_id).connect(**kwargs)
        except Exception as exc:
            log.warning("simulated connect %s: %s", device_id.value, exc)


def run_mission(
    name: str,
    *,
    root: Path,
    data_dir: Path | None = None,
    simulate: bool = True,
    out=print,
) -> int:
    """Run one mission to its end and return the process exit status."""
    if not simulate:
        out("headless run needs --simulate: real instruments are connected from the desktop application")
        return EXIT_BAD_MISSION

    settings = AppSettings(simulate=True)
    script_root = root / settings.script_root
    path = find_mission_file(script_root, name)
    if path is None:
        out(f"mission not found: {name}")
        return EXIT_BAD_MISSION
    problems = check_mission_file(path)
    if problems:
        out(f"mission does not pass validation:\n{problems}")
        return EXIT_BAD_MISSION
    mission = load_mission(path)

    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    io_service = DeviceIoService()
    hub = DeviceHub(settings, None, io=io_service)
    hub.set_simulate(True)
    connect_simulated_devices(hub)

    data_root = Path(data_dir) if data_dir else root / settings.data_dir
    recorder = DataRecorder(data_root)
    runner = MissionRunner(hub.get, script_root, None)
    runner.set_ensure_online(hub.is_link_ok)
    runner.set_readiness(hub.readiness)
    runner.set_device_io(io_service)
    mission_recorder = MissionRecorder(runner, recorder, hub.get, simulate=lambda: True)

    outcome: dict[str, str] = {}

    def on_finished(finished_name: str, result: str) -> None:
        outcome["result"] = result
        out(f"{finished_name} finished: {result}")
        QTimer.singleShot(0, app.quit)

    runner.mission_finished.connect(on_finished)
    runner.log_message.connect(lambda text: log.info("%s", text))

    try:
        action = runner.enqueue(mission, trigger="headless")
        out(f"{mission.name}: {action}, data in {recorder.root}")
        limit_s = planned_length_s(mission) + GRACE_S
        QTimer.singleShot(int(limit_s * 1000), lambda: (outcome.setdefault("result", "timeout"), app.quit()))
        app.exec()
    finally:
        mission_recorder.stop()
        recorder.close_all(status="interrupted", status_log_status="complete")
        hub.stop_polling()
        io_service.shutdown()

    result = outcome.get("result", "timeout")
    if result == "timeout":
        out(f"{mission.name} did not finish in time")
    return EXIT_OK if result == "ok" else EXIT_FAILED

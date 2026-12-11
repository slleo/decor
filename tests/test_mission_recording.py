"""Tests for ``MissionRecorder``, which turns runner signals into recorded files.

The runner and the drivers are small fakes, so each test drives the recorder by
emitting the same signals the real ``MissionRunner`` emits. A real ``DataRecorder``
writes into a temporary folder. No instrument, serial port or display is needed.

Run from the repository root:  python -m unittest discover -s tests -v

What is checked:

* run scope        files go to ``<data>/<mission>/<device>/`` and carry the experiment name.
* CTD scan         one row per tick, closed ``complete`` when the duration is over.
* motor, relay     one row per command / change.
* analyzer         samples are written once, in time order; a repeat or a step back is dropped.
* mission end      files left open are closed ``complete`` for ``ok`` and ``interrupted`` otherwise.
* Mott-Schottky    the 1/C^2 helper returns NaN when it cannot be computed.
"""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QObject, Signal  # noqa: E402

from app.core.data_recorder import DataRecorder  # noqa: E402
from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState  # noqa: E402
from app.missions.recording import MissionRecorder, inverse_capacitance_squared  # noqa: E402

_APP = QCoreApplication.instance() or QCoreApplication([])

CTD_COLUMNS = ("Vbat", "Cond", "TempCT", "DO", "TempDO", "Pressure", "AMT_V", "AMP_PH", "Salinity", "Density", "Depth")


class FakeRunner(QObject):
    """The signals and the two properties ``MissionRecorder`` reads from a runner."""

    status_changed = Signal(object)
    mission_finished = Signal(str, str)
    method_started = Signal(str, str, object)
    method_stopped = Signal(str)
    relay_changed = Signal(str)
    device_event = Signal(str, str, object)

    busy = False

    def snapshot(self) -> Any:
        return SimpleNamespace(queue_len=0)


class FakeCtd:
    """Simulated CTD: every tick yields a new sample."""

    def __init__(self) -> None:
        self.last_scan: dict[str, str] = {}
        self.ticks = 0
        self.finished = False

    def sim_scan_tick(self) -> dict[str, str]:
        self.ticks += 1
        self.last_scan = {name: str(self.ticks) for name in CTD_COLUMNS}
        return dict(self.last_scan)

    def sim_scan_finish(self) -> None:
        self.finished = True


class FakeAnalyzer:
    """Returns whatever samples the test queues, then reports the experiment as ended."""

    serial_number = "TEST-SN"

    def __init__(self) -> None:
        self.status = DeviceStatus(DeviceId.ANALYZER, conn=ConnState.ONLINE, work=WorkState.RUNNING)
        self.batches: list[list[tuple[float, float, float]]] = []
        self.ended = False

    def get_values(self) -> list[tuple[float, float, float]]:
        return self.batches.pop(0) if self.batches else []

    def get_eis_values(self) -> list[dict[str, float]]:
        return []

    def is_end(self) -> bool:
        return self.ended

    def note_data_received(self) -> None:
        pass


class FakeRelay:
    slave = 2
    port_name = "COM-TEST"

    def __init__(self) -> None:
        self.status = DeviceStatus(DeviceId.RELAY, conn=ConnState.ONLINE)
        self.channel_state = [0] * 32


def read_rows(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def sidecar_status(path: Path) -> str:
    return json.loads(Path(str(path) + ".meta.json").read_text(encoding="utf-8"))["status"]


class RecorderTestCase(unittest.TestCase):
    """Builds a recorder around the fakes and a temporary data folder."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="decor_recording_test_"))
        self.runner = FakeRunner()
        self.data = DataRecorder(self.tmp)
        self.ctd, self.analyzer, self.relay = FakeCtd(), FakeAnalyzer(), FakeRelay()
        drivers = {DeviceId.CTD: self.ctd, DeviceId.ANALYZER: self.analyzer, DeviceId.RELAY: self.relay}
        self.recorder = MissionRecorder(self.runner, self.data, drivers.__getitem__, simulate=lambda: True)

    def tearDown(self) -> None:
        self.recorder.stop()
        self.data.close_all(status="interrupted")
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start_mission(self, name: str = "demo") -> None:
        self.runner.status_changed.emit(SimpleNamespace(mission=name, experiment="sample-1", state="running", queue_len=0))

    def files(self, device: str) -> list[Path]:
        return sorted((self.tmp / "demo" / device).glob("*.csv"))


class RunScopeTest(RecorderTestCase):
    def test_files_go_to_the_mission_folder_with_the_experiment_name(self) -> None:
        self.start_mission()
        self.runner.method_started.emit("ctd", "scan", {"duration_s": 5.0})
        self.recorder._ctd_scan_tick()
        (path,) = self.files("ctd")
        self.assertEqual({row["experiment_name"] for row in read_rows(path)}, {"sample-1"})

    def test_idle_status_returns_to_the_default_folder(self) -> None:
        self.start_mission()
        self.runner.status_changed.emit(SimpleNamespace(mission="", experiment="", state="idle", queue_len=0))
        self.assertEqual(self.data.run_id, "default")


class CtdScanTest(RecorderTestCase):
    def test_each_tick_writes_one_new_row(self) -> None:
        self.start_mission()
        self.runner.method_started.emit("ctd", "scan", {"duration_s": 60.0})
        for _ in range(3):
            self.recorder._ctd_scan_tick()
        (path,) = self.files("ctd")
        self.assertEqual([row["Vbat"] for row in read_rows(path)], ["1", "2", "3"])

    def test_scan_closes_complete_when_its_duration_is_over(self) -> None:
        self.start_mission()
        self.runner.method_started.emit("ctd", "scan", {"duration_s": 0.05})
        self.recorder._ctd_scan_tick()
        time.sleep(0.08)
        self.recorder._ctd_scan_tick()
        (path,) = self.files("ctd")
        self.assertEqual(sidecar_status(path), "complete")
        self.assertTrue(self.ctd.finished)
        self.assertFalse(self.recorder._scan_timer.isActive())


class MotorAndRelayTest(RecorderTestCase):
    def test_motor_commands_become_rows(self) -> None:
        self.start_mission()
        snap = {"rpm": 2.0, "direction": "forward", "deg": 90.0, "counts": 8000, "speed_param": 938, "port": "COM-TEST", "slave": 1}
        self.runner.device_event.emit("motor", "move_deg", snap)
        self.runner.device_event.emit("motor", "stop", snap)
        (path,) = self.files("motor")
        self.assertEqual([row["event"] for row in read_rows(path)], ["move_deg", "stop"])

    def test_events_from_other_devices_are_ignored(self) -> None:
        self.start_mission()
        self.runner.device_event.emit("relay", "open", {})
        self.assertEqual(self.files("motor"), [])

    def test_relay_change_records_the_open_channels(self) -> None:
        self.start_mission()
        self.relay.channel_state[0] = 1
        self.runner.relay_changed.emit("open")
        self.relay.channel_state[0] = 0
        self.runner.relay_changed.emit("close")
        (path,) = self.files("relay")
        rows = read_rows(path)
        self.assertEqual([row["event"] for row in rows], ["open", "close"])
        self.assertEqual([row["open_channels"] for row in rows], ["1", ""])


class AnalyzerTest(RecorderTestCase):
    def start_ocp(self) -> Path:
        self.start_mission()
        self.runner.method_started.emit("analyzer", "ocp", {"time": 30})
        (path,) = self.files("analyzer")
        return path

    def test_samples_are_written_in_time_order(self) -> None:
        path = self.start_ocp()
        self.analyzer.batches.append([(0.3, 2e-6, 2.0), (0.1, 1e-6, 1.0)])
        self.recorder.poll_analyzer()
        self.assertEqual([float(row["t_s"]) for row in read_rows(path)], [1.0, 2.0])

    def test_a_repeated_or_earlier_sample_is_dropped(self) -> None:
        path = self.start_ocp()
        self.analyzer.batches.append([(0.1, 1e-6, 1.0), (0.2, 1e-6, 2.0)])
        self.analyzer.batches.append([(0.2, 1e-6, 2.0), (0.15, 1e-6, 1.5), (0.3, 1e-6, 3.0)])
        self.recorder.poll_analyzer()
        self.recorder.poll_analyzer()
        self.assertEqual([float(row["t_s"]) for row in read_rows(path)], [1.0, 2.0, 3.0])

    def test_the_file_closes_complete_when_the_experiment_ends(self) -> None:
        path = self.start_ocp()
        self.analyzer.batches.append([(0.1, 1e-6, 1.0)])
        self.analyzer.ended = True
        self.recorder.poll_analyzer()
        self.assertEqual(sidecar_status(path), "complete")
        self.assertEqual(self.recorder.analyzer_method, "")

    def test_polling_without_a_running_method_does_nothing(self) -> None:
        self.analyzer.batches.append([(0.1, 1e-6, 1.0)])
        self.recorder.poll_analyzer()
        self.assertEqual(len(self.analyzer.batches), 1)

    def test_stage_stop_closes_the_file(self) -> None:
        path = self.start_ocp()
        self.runner.method_stopped.emit("analyzer")
        self.assertEqual(sidecar_status(path), "complete")

    def test_gui_hooks_see_each_dc_sample(self) -> None:
        path = self.start_ocp()
        states, drawn = [], []
        self.recorder.on_analyzer_state = lambda method, running: states.append((method, running))
        self.recorder.on_analyzer_sample = lambda method, data: drawn.append(data["t"]) or True
        self.analyzer.batches.append([(0.1, 1e-6, 1.0), (0.2, 1e-6, 2.0)])
        self.recorder.poll_analyzer()
        self.assertEqual(drawn, [1.0, 2.0])
        self.assertEqual(len(read_rows(path)), 2)
        self.runner.method_stopped.emit("analyzer")
        self.assertEqual(states, [("OCP", False)])

    def test_a_rejected_impedance_point_is_not_recorded(self) -> None:
        self.start_mission()
        self.runner.method_started.emit("analyzer", "eis", {})
        (path,) = self.files("analyzer")
        points = [
            {"freq": 1000.0, "real": 80.0, "imag": -40.0, "z": 89.4, "phase": -26.0},
            {"freq": 100.0, "real": 82.0, "imag": -41.5, "z": 91.9, "phase": -26.8},
        ]
        self.analyzer.get_eis_values = lambda: points
        self.recorder.on_analyzer_sample = lambda method, data: data["freq"] != 1000.0
        self.recorder.poll_analyzer()
        self.assertEqual([float(row["freq_Hz"]) for row in read_rows(path)], [100.0])


class MissionEndTest(RecorderTestCase):
    def run_to_the_end(self, result: str) -> tuple[Path, Path]:
        self.start_mission()
        self.runner.method_started.emit("ctd", "scan", {"duration_s": 60.0})
        self.recorder._ctd_scan_tick()
        self.runner.relay_changed.emit("open")
        self.runner.device_event.emit("motor", "stop", {"port": "COM-TEST", "slave": 1})
        self.runner.mission_finished.emit("demo", result)
        return self.files("relay")[0], self.files("ctd")[0]

    def test_ok_closes_the_open_files_complete(self) -> None:
        relay, ctd = self.run_to_the_end("ok")
        self.assertEqual((sidecar_status(relay), sidecar_status(ctd)), ("complete", "complete"))

    def test_a_failed_mission_marks_them_interrupted(self) -> None:
        relay, ctd = self.run_to_the_end("failed")
        self.assertEqual((sidecar_status(relay), sidecar_status(ctd)), ("interrupted", "interrupted"))

    def test_the_scope_is_cleared_after_the_last_mission(self) -> None:
        self.run_to_the_end("ok")
        self.assertEqual(self.data.run_id, "default")


class InverseCapacitanceTest(unittest.TestCase):
    def test_value_for_a_normal_point(self) -> None:
        capacitance = -1.0 / (2.0 * math.pi * 1000.0 * -40.0)
        self.assertAlmostEqual(inverse_capacitance_squared(1000.0, -40.0), 1.0 / capacitance**2, places=3)

    def test_unusable_input_gives_nan(self) -> None:
        self.assertTrue(math.isnan(inverse_capacitance_squared(0.0, -1.0)))
        self.assertTrue(math.isnan(inverse_capacitance_squared(1000.0, 0.0)))


if __name__ == "__main__":
    unittest.main()

"""Concurrency tests for ``TimelineSession`` (the swimlane scheduler of Figure 2).

They check the *structure* of concurrent execution, not its speed: which stages may overlap,
which must not, and that none starts early. Every assertion holds regardless of how fast the
machine is, so the tests do not depend on timing margins.

Each test runs the *real* scheduler and the *real* ``ScriptPlayer`` against a fake relay that
records the time of every command; only the hardware edge is replaced. No instrument, serial
port or display is needed.

Run from the repository root:  python -m unittest discover -s tests -v

What is checked, and what is deliberately not:

* a lane runs its stages one after another, in ``start_at_s`` order
* with ``concurrency.device_lock`` two stages on the same device never overlap, even in
  different lanes; with the lock off they may
* stages on different lanes and different devices do overlap
* no stage starts before its ``start_at_s`` (a lower bound; the upper bound depends on the
  100 ms scheduler tick and on machine load, so it is not asserted)
* every stage ends ``done`` and the mission ends ``ok``, with the lane and device slots released
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from app.core.models import ConnState, DeviceId, DeviceStatus  # noqa: E402
from app.missions.loader import parse_mission, stage_to_script_doc  # noqa: E402
from app.missions.timeline_session import TimelineSession  # noqa: E402

_APP = QCoreApplication.instance() or QCoreApplication([])

OPEN, CLOSE = 1, 2  # relay command codes observed from the driver


class FakeRelay:
    """Just enough of ``RelayDriver`` for the scheduler and the script player."""

    simulate = False

    def __init__(self) -> None:
        self.status = DeviceStatus(DeviceId.RELAY, conn=ConnState.ONLINE)
        self.calls: list[tuple[float, int, int]] = []  # (monotonic time, channel, command)

    def control(self, ch: int, cmd: int, delay: int = 0) -> bool:
        self.calls.append((time.monotonic(), ch, cmd))
        return True

    def snapshot(self) -> dict[str, Any]:
        return {}

    def stop(self) -> bool:
        return True

    def all_off(self) -> bool:
        return True


def _valve(stage_id: str, channel: int, *, lane: str, start_at_s: float, hold_s: float) -> dict[str, Any]:
    """A relay stage: open a channel, hold it, close it."""
    return {
        "id": stage_id, "lane": lane, "device": "relay", "start_at_s": start_at_s,
        "steps": [{"op": "open", "channel": channel}, {"op": "delay_s", "value": hold_s},
                  {"op": "close", "channel": channel}],
        "max_duration_s": 30.0,
    }


def _pause(stage_id: str, *, lane: str, start_at_s: float, seconds: float) -> dict[str, Any]:
    """A timer stage: no device, only waits."""
    return {
        "id": stage_id, "lane": lane, "device": "timer", "start_at_s": start_at_s,
        "steps": [{"op": "delay_s", "value": seconds}], "max_duration_s": 30.0,
    }


class _Run:
    """Run one mission to its end on the Qt event loop and record when each stage was running."""

    def __init__(self, stages: list[dict[str, Any]], *, device_lock: bool = True) -> None:
        doc = {
            "kind": "mission", "name": "concurrency_test", "execution": "timeline",
            "on_fail": "abort", "on_offline": "abort",
            "concurrency": {"mode": "queue", "device_lock": device_lock},
            "stages": stages,
        }
        self.relay = FakeRelay()
        self.mission = parse_mission(doc)
        self.session = TimelineSession(self.mission, self.mission.stages, lambda _d: self.relay, stage_to_script_doc)
        self.result: str | None = None
        self.t0 = 0.0
        # stage id -> [first seen running, first seen finished], seconds since the mission started
        self.span: dict[str, list[float | None]] = {s["id"]: [None, None] for s in stages}
        self.final: dict[str, str] = {}
        self._poll = QTimer()
        self._poll.setInterval(10)
        self._poll.timeout.connect(self._snap)
        self._timeout = QTimer()
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(_APP.quit)
        self._grace = QTimer()
        self._grace.setSingleShot(True)
        self._grace.timeout.connect(_APP.quit)
        self.session.finished.connect(self._on_finished)

    def _snap(self) -> None:
        now = time.monotonic() - self.t0
        for t in self.session._tasks:
            rec = self.span[t.stage.id]
            if t.status == "running" and rec[0] is None:
                rec[0] = now
            if t.status in ("done", "failed", "skipped") and rec[1] is None:
                rec[1] = now
            self.final[t.stage.id] = t.status

    def _on_finished(self, result: str) -> None:
        self.result = result
        self._snap()
        self._grace.start(50)

    def go(self, timeout_s: float = 30.0) -> "_Run":
        self.t0 = time.monotonic()
        self._poll.start()
        self._timeout.start(int(timeout_s * 1000))
        self.session.start()
        _APP.exec()
        for t in (self._poll, self._timeout, self._grace):
            t.stop()
        self._snap()
        return self

    def started(self, stage_id: str) -> float:
        value = self.span[stage_id][0]
        assert value is not None, "stage %s never ran: %s" % (stage_id, self.final)
        return value

    def ended(self, stage_id: str) -> float:
        value = self.span[stage_id][1]
        assert value is not None, "stage %s never ended: %s" % (stage_id, self.final)
        return value

    def overlap(self, a: str, b: str) -> bool:
        """True if the two stages were running at the same time."""
        return self.started(a) < self.ended(b) and self.started(b) < self.ended(a)


class LaneAndDeviceTest(unittest.TestCase):
    def test_a_lane_keeps_its_stages_apart_even_on_different_devices(self) -> None:
        # Both stages share one lane but not one device, so only the lane rule can keep them apart:
        # the device lock has nothing to say about a relay stage and a timer stage.
        run = _Run([
            _valve("first", 1, lane="shared", start_at_s=0.0, hold_s=0.5),
            _pause("second", lane="shared", start_at_s=0.0, seconds=0.5),
        ], device_lock=True).go()
        self.assertEqual(run.result, "ok", run.final)
        self.assertFalse(run.overlap("first", "second"), "two stages of one lane ran together: %s" % run.span)
        self.assertGreaterEqual(run.started("second"), run.ended("first"))

    def test_a_lane_runs_its_stages_in_start_order_without_overlap(self) -> None:
        run = _Run([
            _valve("first", 1, lane="relay", start_at_s=0.0, hold_s=0.5),
            _valve("second", 2, lane="relay", start_at_s=0.0, hold_s=0.5),
            _valve("third", 3, lane="relay", start_at_s=0.0, hold_s=0.5),
        ]).go()
        self.assertEqual(run.result, "ok", run.final)
        self.assertEqual(set(run.final.values()), {"done"})
        # the same lane: each stage starts only after the previous one has ended
        self.assertGreaterEqual(run.started("second"), run.ended("first"))
        self.assertGreaterEqual(run.started("third"), run.ended("second"))
        # and the relay saw the commands in list order, one open and one close per stage
        self.assertEqual(run.relay.calls and [c[1:] for c in run.relay.calls],
                         [(1, OPEN), (1, CLOSE), (2, OPEN), (2, CLOSE), (3, OPEN), (3, CLOSE)])

    def test_the_device_lock_keeps_two_lanes_off_the_same_device(self) -> None:
        run = _Run([
            _valve("a", 1, lane="lane_a", start_at_s=0.0, hold_s=0.6),
            _valve("b", 2, lane="lane_b", start_at_s=0.0, hold_s=0.6),
        ], device_lock=True).go()
        self.assertEqual(run.result, "ok", run.final)
        self.assertFalse(run.overlap("a", "b"), "two stages on one device ran at the same time: %s" % run.span)
        # the relay commands of the two stages are not interleaved: open, close, open, close
        self.assertEqual([c[2] for c in run.relay.calls], [OPEN, CLOSE, OPEN, CLOSE])
        self.assertEqual(run.relay.calls[0][1], run.relay.calls[1][1], "the first stage's open and close hit one channel")

    def test_without_the_device_lock_two_lanes_may_share_the_device(self) -> None:
        run = _Run([
            _valve("a", 1, lane="lane_a", start_at_s=0.0, hold_s=0.6),
            _valve("b", 2, lane="lane_b", start_at_s=0.0, hold_s=0.6),
        ], device_lock=False).go()
        self.assertEqual(run.result, "ok", run.final)
        self.assertTrue(run.overlap("a", "b"), "with the lock off both lanes should run together: %s" % run.span)

    def test_lanes_on_different_devices_run_at_the_same_time(self) -> None:
        run = _Run([
            _valve("valve", 1, lane="relay", start_at_s=0.0, hold_s=0.8),
            _pause("wait", lane="timer", start_at_s=0.0, seconds=0.8),
        ], device_lock=True).go()
        self.assertEqual(run.result, "ok", run.final)
        self.assertTrue(run.overlap("valve", "wait"), "a relay stage and a timer stage should overlap: %s" % run.span)


class StartTimeTest(unittest.TestCase):
    def test_no_stage_starts_before_its_planned_time(self) -> None:
        stages = [
            _pause("now", lane="l0", start_at_s=0.0, seconds=0.3),
            _pause("later", lane="l1", start_at_s=1.0, seconds=0.3),
            _pause("latest", lane="l2", start_at_s=1.5, seconds=0.3),
        ]
        run = _Run(stages).go()
        self.assertEqual(run.result, "ok", run.final)
        for st in stages:
            # a lower bound only; the polling here has 10 ms resolution, hence the small slack
            self.assertGreaterEqual(run.started(st["id"]) + 0.02, st["start_at_s"], st["id"])

    def test_every_stage_ends_done_and_all_slots_are_released(self) -> None:
        run = _Run([
            _valve("a", 1, lane="relay", start_at_s=0.0, hold_s=0.3),
            _pause("b", lane="timer", start_at_s=0.0, seconds=0.3),
            _valve("c", 2, lane="relay", start_at_s=0.5, hold_s=0.3),
        ]).go()
        self.assertEqual(run.result, "ok", run.final)
        self.assertEqual(set(run.final.values()), {"done"})
        self.assertEqual(run.session._busy_lanes, {})
        self.assertEqual(run.session._busy_devices, {})
        self.assertEqual(run.session._busy_adapters, {})


if __name__ == "__main__":
    unittest.main()

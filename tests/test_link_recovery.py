"""Link-fault recovery tests for ``TimelineSession`` (the state machine of Figure 2).

Each test runs the *real* scheduler and the *real* ``ScriptPlayer`` against a fake
relay whose link can be cut and restored; only the hardware edge is replaced. No
instrument, serial port or display is needed.

Run from the repository root:  python -m unittest discover -s tests -v

What is checked, and what is deliberately not:

* ``on_offline: wait_reconnect``  running -> waiting_online -> pending -> running -> done,
  the stage is replayed from its first step, and lane / device slots are kept meanwhile.
* ``on_offline: continue``        the stage ends ``skipped`` and the mission still finishes.
* ``on_offline: abort``           the stage ends ``failed``.
* ``reconnect_max_wait_s``        a link that never returns fails the stage after the limit.
* a non-link error                is *not* retried (configuration errors must not wait forever).

A cut link is detected at the next device operation, not instantly: the player checks
the link when it issues a step, so a cut during a ``delay_s`` is noticed when that delay
ends. The tests therefore assert ordering and counts, not exact timestamps.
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
        self.calls: list[tuple[float, int, int]] = []
        self.fail_with: str | None = None  # raise this on the next command

    def control(self, ch: int, cmd: int, delay: int = 0) -> bool:
        if self.fail_with:
            raise RuntimeError(self.fail_with)
        self.calls.append((time.monotonic(), ch, cmd))
        return True

    def snapshot(self) -> dict[str, Any]:
        return {}

    def stop(self) -> bool:
        return True

    def all_off(self) -> bool:
        return True

    def cut(self) -> None:
        self.status.conn = ConnState.OFFLINE

    def restore(self) -> None:
        self.status.conn = ConnState.ONLINE

    def commands(self) -> list[int]:
        return [c[2] for c in self.calls]


def _mission(**over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "kind": "mission", "name": "link_test", "execution": "timeline",
        "on_fail": "continue", "on_offline": "wait_reconnect",
        "reconnect_interval_s": 0.5, "reconnect_max_wait_s": 0.0,
        "stages": [
            {"id": "valve", "lane": "relay", "device": "relay", "start_at_s": 0.0,
             "steps": [{"op": "open", "channel": 1}, {"op": "delay_s", "value": 0.6}, {"op": "close", "channel": 1}],
             "max_duration_s": 30.0},
        ],
    }
    doc.update(over)
    return doc


class _Run:
    """Drive one session on the Qt event loop and record every status change."""

    def __init__(self, doc: dict[str, Any], relay: FakeRelay) -> None:
        self.relay = relay
        self.mission = parse_mission(doc)
        self.session = TimelineSession(self.mission, self.mission.stages, lambda _d: relay, stage_to_script_doc)
        self.trace: list[str] = []
        self.result: str | None = None
        # Every timer is owned by this run and stopped in ``go``. A fire-and-forget
        # ``QTimer.singleShot`` left over from an earlier test could otherwise quit a
        # later test's event loop while its stage is still waiting.
        self._poll = QTimer()
        self._poll.setInterval(10)
        self._poll.timeout.connect(self._snap)
        self._timers: list[QTimer] = []
        self._timeout = QTimer()
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(_APP.quit)
        self._grace = QTimer()
        self._grace.setSingleShot(True)
        self._grace.timeout.connect(_APP.quit)
        self.session.finished.connect(self._on_finished)

    def _snap(self) -> None:
        st = self.session._tasks[0].status
        if not self.trace or self.trace[-1] != st:
            self.trace.append(st)

    def _on_finished(self, result: str) -> None:
        self.result = result
        self._snap()
        self._grace.start(50)

    def at(self, ms: int, fn: Any) -> None:
        t = QTimer()
        t.setSingleShot(True)
        t.timeout.connect(fn)
        t.setProperty("delay_ms", ms)
        self._timers.append(t)

    def go(self, timeout_s: float = 15.0) -> "_Run":
        self._poll.start()
        for t in self._timers:
            t.start(int(t.property("delay_ms")))
        self._timeout.start(int(timeout_s * 1000))
        self.session.start()
        _APP.exec()
        for t in (self._poll, self._timeout, self._grace, *self._timers):
            t.stop()
        self._snap()
        return self

    @property
    def task(self) -> Any:
        return self.session._tasks[0]


class WaitReconnectTest(unittest.TestCase):
    def test_stage_is_replayed_from_first_step_after_link_returns(self) -> None:
        relay = FakeRelay()
        run = _Run(_mission(), relay)
        run.at(200, relay.cut)       # cut while the stage is inside its delay_s
        run.at(1800, relay.restore)  # link returns well after detection
        run.go()

        self.assertEqual(run.result, "ok", run.trace)
        self.assertEqual(run.task.status, "done")
        # Figure 2: running -> waiting_online -> pending -> running -> done
        self.assertEqual(run.trace, ["running", "waiting_online", "pending", "running", "done"])
        # replay from the FIRST step: open was issued twice, close once, in this order
        self.assertEqual(relay.commands(), [OPEN, OPEN, CLOSE])

    def test_slots_are_held_while_waiting_online(self) -> None:
        relay = FakeRelay()
        run = _Run(_mission(), relay)
        seen: dict[str, Any] = {}

        def probe() -> None:
            if run.task.status == "waiting_online" and "lanes" not in seen:
                seen["lanes"] = dict(run.session._busy_lanes)
                seen["devices"] = dict(run.session._busy_devices)

        poll = QTimer()
        poll.setInterval(10)
        poll.timeout.connect(probe)
        poll.start()
        run.at(200, relay.cut)
        run.at(1800, relay.restore)
        run.go()
        poll.stop()

        self.assertIn("relay", seen.get("lanes", {}), "lane must stay owned while waiting")
        self.assertTrue(seen.get("devices"), "logical device must stay owned while waiting")
        # ...and everything is released once the stage is done
        self.assertEqual(run.session._busy_lanes, {})
        self.assertEqual(run.session._busy_devices, {})

    def test_reconnect_timeout_fails_the_stage(self) -> None:
        relay = FakeRelay()
        doc = _mission(reconnect_max_wait_s=1.0, on_fail="continue")
        run = _Run(doc, relay)
        run.at(200, relay.cut)       # and never restored
        run.go(timeout_s=12.0)

        self.assertEqual(run.task.status, "failed", run.trace)
        self.assertIn("waiting_online", run.trace)
        self.assertIn("reconnect timeout", run.task.detail)
        self.assertEqual(run.result, "failed")
        self.assertEqual(relay.commands(), [OPEN], "no replay without a link")

    def test_device_offline_before_start_waits_then_runs(self) -> None:
        relay = FakeRelay()
        relay.cut()  # offline from the very beginning
        run = _Run(_mission(), relay)
        run.at(1500, relay.restore)
        run.go()

        self.assertEqual(run.result, "ok", run.trace)
        self.assertEqual(run.trace[0], "waiting_online")
        self.assertEqual(run.trace[-1], "done")
        self.assertEqual(relay.commands(), [OPEN, CLOSE])


class OtherPoliciesTest(unittest.TestCase):
    def test_continue_skips_the_stage_and_finishes_the_mission(self) -> None:
        relay = FakeRelay()
        run = _Run(_mission(on_offline="continue"), relay)
        run.at(200, relay.cut)
        run.go()

        self.assertEqual(run.task.status, "skipped", run.trace)
        self.assertNotIn("waiting_online", run.trace)
        self.assertEqual(run.result, "ok")

    def test_abort_fails_the_stage(self) -> None:
        relay = FakeRelay()
        run = _Run(_mission(on_offline="abort"), relay)
        run.at(200, relay.cut)
        run.go()

        self.assertEqual(run.task.status, "failed", run.trace)
        self.assertNotIn("waiting_online", run.trace)
        self.assertEqual(run.result, "failed")

    def test_non_link_error_is_not_retried(self) -> None:
        """A configuration/logic error must fail at once, never wait for a reconnect."""
        relay = FakeRelay()
        relay.fail_with = "unknown relay op xyz"  # classified as a configuration error
        run = _Run(_mission(), relay)
        run.go(timeout_s=8.0)

        self.assertEqual(run.task.status, "failed", run.trace)
        self.assertNotIn("waiting_online", run.trace)
        self.assertEqual(relay.commands(), [], "nothing must be replayed")


if __name__ == "__main__":
    unittest.main()

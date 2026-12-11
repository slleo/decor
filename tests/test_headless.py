"""Tests for the headless entry point (``python main.py --simulate --run <mission>``).

These cover the parts that do not need a 50 second mission: finding the mission file,
rejecting a bad one, and the exit status. The full run is checked by
``benchmarks/check_manuscript_run.py``.

Run from the repository root:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.headless import (  # noqa: E402
    EXIT_BAD_MISSION,
    EXIT_FAILED,
    EXIT_OK,
    check_mission_file,
    find_mission_file,
    planned_length_s,
    run_mission,
)
from app.missions.loader import load_mission  # noqa: E402

MISSION = ROOT / "script" / "missions" / "manuscript_mission.json"


class MissionLookupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="decor_headless_test_"))
        (self.tmp / "missions").mkdir()
        shutil.copy2(MISSION, self.tmp / "missions" / "demo.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_name_is_looked_up_in_the_missions_folder(self) -> None:
        self.assertEqual(find_mission_file(self.tmp, "demo"), self.tmp / "missions" / "demo.json")

    def test_a_path_is_used_as_given(self) -> None:
        self.assertEqual(find_mission_file(self.tmp, str(MISSION)), MISSION)

    def test_an_unknown_name_gives_none(self) -> None:
        self.assertIsNone(find_mission_file(self.tmp, "nothing_here"))


class ValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="decor_headless_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_benchmark_mission_is_accepted(self) -> None:
        self.assertEqual(check_mission_file(MISSION), "")

    def test_a_mission_with_a_problem_is_reported(self) -> None:
        doc = json.loads(MISSION.read_text(encoding="utf-8"))
        doc["stages"][0]["start_at_s"] = -5
        bad = self.tmp / "bad.json"
        bad.write_text(json.dumps(doc), encoding="utf-8")
        self.assertNotEqual(check_mission_file(bad), "")

    def test_an_unreadable_file_is_reported(self) -> None:
        broken = self.tmp / "broken.json"
        broken.write_text("{ not json", encoding="utf-8")
        self.assertIn("cannot read", check_mission_file(broken))

    def test_planned_length_follows_the_last_stage(self) -> None:
        self.assertGreater(planned_length_s(load_mission(MISSION)), 52.5)


class ExitStatusTest(unittest.TestCase):
    """Cases that stop before any device is started, so they return at once."""

    def run_it(self, name: str, **kwargs) -> tuple[int, str]:
        lines: list[str] = []
        status = run_mission(name, root=ROOT, out=lines.append, **kwargs)
        return status, "\n".join(lines)

    def test_an_unknown_mission_exits_with_2(self) -> None:
        status, text = self.run_it("no_such_mission")
        self.assertEqual(status, EXIT_BAD_MISSION)
        self.assertIn("not found", text)

    def test_a_real_instrument_run_is_refused(self) -> None:
        status, text = self.run_it("manuscript_mission", simulate=False)
        self.assertEqual(status, EXIT_BAD_MISSION)
        self.assertIn("--simulate", text)

    def test_exit_codes_are_distinct(self) -> None:
        self.assertEqual(len({EXIT_OK, EXIT_FAILED, EXIT_BAD_MISSION}), 3)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for the static mission validator (``app/missions/validator.py``).

Run from the repository root:  python -m unittest discover -s tests -v

The suite needs no hardware and no display. Two tests guard against drift:
the validator's per-device operation table must equal the one used by the
script engine, and every document the shipped JSON Schema rejects for a
structural reason must also be rejected by the validator.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.missions.validator import (  # noqa: E402
    COMMON_OPS,
    DEVICE_OPS,
    format_issues,
    validate_document,
)
from app.scripts.jsonc import loads_jsonc  # noqa: E402

MISSIONS = ROOT / "script" / "missions"


def _load(name: str) -> dict:
    return loads_jsonc((MISSIONS / f"{name}.json").read_text(encoding="utf-8"))


class ShippedMissionsTest(unittest.TestCase):
    def test_manuscript_mission_is_valid(self) -> None:
        self.assertEqual(validate_document(_load("manuscript_mission")), [])

    def test_simulate_example_is_valid(self) -> None:
        self.assertEqual(validate_document(_load("simulate_example")), [])

    def test_every_mission_file_in_repo_is_valid(self) -> None:
        for path in sorted(MISSIONS.glob("*.json")):
            if path.name.startswith("."):
                continue
            with self.subTest(path.name):
                doc = loads_jsonc(path.read_text(encoding="utf-8"))
                self.assertEqual(validate_document(doc), [], format_issues(validate_document(doc)))


class InvalidDocumentTest(unittest.TestCase):
    """Each mutation of the reference mission must be rejected, at the right location."""

    CASES = {
        "stage id with upper case": (lambda d: d["stages"][0].__setitem__("id", "CTD-Scan"), "stages[0].id"),
        "duplicate stage id": (lambda d: d["stages"][1].__setitem__("id", "ctd_scan"), "stages[1].id"),
        "unknown device": (lambda d: d["stages"][0].__setitem__("device", "laser"), "stages[0].device"),
        "negative start_at_s": (lambda d: d["stages"][0].__setitem__("start_at_s", -1), "stages[0].start_at_s"),
        "zero max_duration_s": (lambda d: d["stages"][0].__setitem__("max_duration_s", 0), "stages[0].max_duration_s"),
        "operation not valid for device": (
            lambda d: d["stages"][0]["steps"].append({"op": "move_deg", "deg": 5}),
            "stages[0].steps[1].op",
        ),
        "motor rpm out of range": (lambda d: d["stages"][1]["steps"][0].__setitem__("rpm", 99), "stages[1].steps[0].rpm"),
        "relay channel out of range": (
            lambda d: d["stages"][2]["steps"][0].__setitem__("channel", 40),
            "stages[2].steps[0].channel",
        ),
        "negative ocp time": (lambda d: d["stages"][3]["steps"][0].__setitem__("time", -5), "stages[3].steps[0].time"),
        "unknown execution mode": (lambda d: d.__setitem__("execution", "parallel"), "execution"),
        "unknown on_offline policy": (lambda d: d.__setitem__("on_offline", "retry"), "on_offline"),
        "reconnect interval below minimum": (lambda d: d.__setitem__("reconnect_interval_s", 0.1), "reconnect_interval_s"),
        "misspelled top-level key": (lambda d: d.__setitem__("on_failure", "abort"), "on_failure"),
        "bad complete_when mode": (
            lambda d: d["stages"][3].__setitem__("complete_when", {"mode": "some", "conditions": [{"type": "exp_end"}]}),
            "stages[3].complete_when.mode",
        ),
        "empty stages": (lambda d: d.__setitem__("stages", []), "stages"),
        "step is not an object": (lambda d: d["stages"][0]["steps"].append("scan"), "stages[0].steps[1]"),
        "number given as text": (
            lambda d: d["stages"][0]["steps"][0].__setitem__("duration_s", "fifty"),
            "stages[0].steps[0].duration_s",
        ),
    }

    def test_each_invalid_document_is_rejected_with_its_location(self) -> None:
        base = _load("manuscript_mission")
        for name, (mutate, expected_path) in self.CASES.items():
            with self.subTest(name):
                doc = copy.deepcopy(base)
                mutate(doc)
                paths = [i.path for i in validate_document(doc)]
                self.assertIn(expected_path, paths, f"{name}: got {paths}")

    def test_all_problems_are_reported_in_one_pass(self) -> None:
        doc = _load("manuscript_mission")
        doc["execution"] = "parallel"
        doc["stages"][0]["id"] = "BAD ID"
        doc["stages"][1]["steps"][0]["rpm"] = 99
        paths = {i.path for i in validate_document(doc)}
        self.assertTrue({"execution", "stages[0].id", "stages[1].steps[0].rpm"} <= paths)

    def test_non_object_document(self) -> None:
        self.assertEqual([i.path for i in validate_document([1, 2])], ["$"])

    def test_skipped_step_is_not_checked(self) -> None:
        doc = _load("manuscript_mission")
        doc["stages"][0]["steps"].append({"op": "move_deg", "deg": 5, "skip": True})
        self.assertEqual(validate_document(doc), [])


class SuiteTest(unittest.TestCase):
    def test_valid_suite(self) -> None:
        doc = {"kind": "suite", "name": "s", "sequence": ["manuscript_mission", "simulate_example"]}
        self.assertEqual(validate_document(doc), [])

    def test_empty_suite_rejected(self) -> None:
        self.assertEqual([i.path for i in validate_document({"kind": "suite", "name": "s", "sequence": []})], ["sequence"])

    def test_bad_schedule_time(self) -> None:
        doc = {"kind": "suite", "name": "s", "sequence": ["a"], "schedule": {"times": ["25:99"]}}
        self.assertIn("schedule.times[0]", [i.path for i in validate_document(doc)])


class LoaderIntegrationTest(unittest.TestCase):
    """The validator must run on the real load path, before any hardware is touched."""

    def test_loader_rejects_invalid_mission_with_all_errors(self) -> None:
        from app.missions.loader import parse_mission

        doc = _load("manuscript_mission")
        doc["execution"] = "parallel"
        doc["stages"][0]["id"] = "BAD ID"
        with self.assertRaises(ValueError) as ctx:
            parse_mission(doc)
        msg = str(ctx.exception)
        self.assertIn("2 validation error(s)", msg)
        self.assertIn("execution", msg)
        self.assertIn("stages[0].id", msg)

    def test_loader_accepts_shipped_missions(self) -> None:
        from app.missions.loader import load_mission

        for name in ("manuscript_mission", "simulate_example"):
            with self.subTest(name):
                self.assertEqual(load_mission(MISSIONS / f"{name}.json").name, name)


class DriftGuardTest(unittest.TestCase):
    def test_op_tables_match_script_engine(self) -> None:
        src = (ROOT / "app" / "scripts" / "engine.py").read_text(encoding="utf-8", errors="replace")

        def ops(name: str) -> frozenset[str]:
            m = re.search(rf"^{name}\s*=\s*frozenset\(\s*\{{(.*?)\}}\s*\)", src, re.S | re.M)
            self.assertIsNotNone(m, name)
            return frozenset(re.findall(r'"(\w+)"', m.group(1)))

        self.assertEqual(COMMON_OPS, ops("_COMMON_OPS"))
        self.assertEqual(DEVICE_OPS["relay"], ops("_RELAY_OPS"))
        self.assertEqual(DEVICE_OPS["motor"], ops("_MOTOR_OPS"))
        self.assertEqual(DEVICE_OPS["ctd"], ops("_CTD_OPS"))
        self.assertEqual(DEVICE_OPS["analyzer"], ops("_ANALYZER_OPS"))
        self.assertEqual(DEVICE_OPS["cs100m"], DEVICE_OPS["analyzer"])

    def test_every_validator_op_is_in_published_schema_enum(self) -> None:
        schema = json.loads((ROOT / "schema" / "mission.schema.json").read_text(encoding="utf-8"))
        enum = set(schema["definitions"]["Step"]["properties"]["op"]["enum"])
        used = set(COMMON_OPS).union(*DEVICE_OPS.values())
        self.assertEqual(sorted(used - enum), [], "validator accepts ops missing from the published schema")

    def test_schema_structural_rules_agree_with_validator(self) -> None:
        """Documents the schema rejects structurally must be rejected here too."""
        try:
            import jsonschema
        except ImportError:  # optional: only needed for this cross-check
            self.skipTest("jsonschema not installed")
        schema = json.loads((ROOT / "schema" / "mission.schema.json").read_text(encoding="utf-8"))
        base = _load("manuscript_mission")
        mutations = [
            lambda d: d["stages"][0].__setitem__("id", "Bad Id"),
            lambda d: d["stages"][0].__setitem__("device", "laser"),
            lambda d: d["stages"][0].__setitem__("start_at_s", -1),
            lambda d: d["stages"][0].__setitem__("max_duration_s", 0),
            lambda d: d.__setitem__("execution", "parallel"),
            lambda d: d.__setitem__("on_offline", "retry"),
            lambda d: d.__setitem__("reconnect_interval_s", 0.1),
            lambda d: d.__setitem__("on_failure", "abort"),
            lambda d: d.__setitem__("stages", []),
        ]
        for k, mutate in enumerate(mutations):
            with self.subTest(k):
                doc = copy.deepcopy(base)
                mutate(doc)
                self.assertFalse(jsonschema.Draft7Validator(schema).is_valid(doc), "schema should reject")
                self.assertTrue(validate_document(doc), "validator should reject")


if __name__ == "__main__":
    unittest.main()

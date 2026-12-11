#!/usr/bin/env python
"""Check the output of a simulated ``manuscript_mission`` run against the properties of Section 3.2.

Usage (from the repository root, after running the mission in simulation mode):

    python benchmarks/check_manuscript_run.py                  # newest run under data/manuscript_mission/
    python benchmarks/check_manuscript_run.py --root data      # another data directory
    python benchmarks/check_manuscript_run.py --mission-file examples/manuscript_mission.json

Every expected number (scan length, rotation angle and speed, relay hold time, stage start times)
is read from the mission document, not written into this script, so a change to the mission
is checked against itself. Only constants of the drivers (counts per revolution and the speed
register formula) stay in the script, and they are labelled as such.

The script reads only the CSV files, the ``.meta.json`` sidecars and the mission document. It needs
no Qt, no display and no hardware, and it never starts a mission. Exit status: 0 all checks passed,
1 at least one check failed, 2 no run or no mission document found.

Simulated values are synthetic and time-driven, so the checks concern structure, sampling interval,
monotonicity, ordering and timing.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

CTD_CHANNELS = ["Vbat", "Cond", "TempCT", "DO", "TempDO", "Pressure", "AMT_V", "AMP_PH", "Salinity", "Density", "Depth"]
EXPECTED_HEADERS = {
    "analyzer": ["experiment_name", "wall_time", "t_s", "E_V", "I_A", "method", "sn"],
    "ctd": ["experiment_name", "wall_time", "date", "time"] + CTD_CHANNELS,
    "motor": ["experiment_name", "wall_time", "event", "rpm", "direction", "deg", "counts", "speed_param", "work", "message", "slave", "port"],
    "relay": ["experiment_name", "wall_time", "event", "status", "on_count", "open_channels", "slave", "port", "message"],
}
SIDECAR_KEYS = ["device", "experiment_name", "started_at", "csv", "status", "ended_at", "rows", "updated_at"]

# Driver constants (app/drivers/motor.py). They describe the simulated hardware, not the mission.
COUNTS_PER_REV = 32000
SCHEDULER_TICK_S = 0.1
# The first row of a timed stream is written one sample period after its stage starts, and the
# wall-clock write adds a little jitter, so stage starts are compared to the plan with this slack.
START_TOLERANCE_S = 0.5


class Report:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, ok: bool, label: str, detail: str = "") -> None:
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", label, (" - " + detail) if detail else ""))
        if not ok:
            self.failed += 1


def newest(folder: Path, pattern: str) -> Path | None:
    files = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        return list(reader.fieldnames or []), rows


def when(row: dict[str, str]) -> datetime:
    return datetime.fromisoformat(row["wall_time"])


def check_sidecar(rep: Report, csv_path: Path, n_rows: int) -> dict:
    side = csv_path.with_name(csv_path.name + ".meta.json")
    rep.check(side.is_file(), "sidecar exists", side.name)
    if not side.is_file():
        return {}
    meta = json.loads(side.read_text(encoding="utf-8"))
    missing = [k for k in SIDECAR_KEYS if k not in meta]
    rep.check(not missing, "sidecar has the documented fields", "missing: %s" % missing if missing else "")
    rep.check(meta.get("status") == "complete", "sidecar status is 'complete'", "status=%s" % meta.get("status"))
    rep.check(meta.get("rows") == n_rows, "sidecar row count equals CSV row count", "sidecar=%s csv=%d" % (meta.get("rows"), n_rows))
    rep.check(meta.get("csv") == csv_path.name, "sidecar names its CSV file")
    return meta


def load_mission(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def stage(mission: dict, stage_id: str) -> dict:
    return next(s for s in mission["stages"] if s["id"] == stage_id)


def step(st: dict, op: str, nth: int = 0) -> dict:
    return [s for s in st["steps"] if s["op"] == op][nth]


def speed_param(rpm: float) -> int:
    """Speed register of the simulated stepper at a given RPM (anchored on the documented 2.0 RPM -> 938)."""
    return round(938 * rpm / 2.0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default="data", help="data directory (default: data)")
    ap.add_argument("--mission", default="manuscript_mission", help="mission folder under the data directory")
    ap.add_argument("--mission-file", default="script/missions/manuscript_mission.json", help="mission document that produced the run")
    args = ap.parse_args()

    base = Path(args.root) / args.mission
    if not base.is_dir():
        print("No run found at %s. Run the mission in simulation mode first (see README.md)." % base)
        return 2
    mission = load_mission(Path(args.mission_file))
    if mission is None:
        print("Mission document not found: %s (use --mission-file)." % args.mission_file)
        return 2

    ctd_st, mot1, mot2 = stage(mission, "ctd_scan"), stage(mission, "motor_initial"), stage(mission, "motor_final")
    rel_st, ana_st = stage(mission, "relay_open"), stage(mission, "analyzer_ocp")
    scan_s = float(step(ctd_st, "scan")["duration_s"])
    ocp_s = float(step(ana_st, "ocp")["time"])
    rpm = float(step(mot1, "set_speed")["rpm"])
    deg1 = float(step(mot1, "move_deg")["deg"])
    deg2 = float(step(mot2, "move_deg")["deg"])
    hold_s = float(step(rel_st, "delay_s")["value"])
    expect_counts = round(deg1 / 360.0 * COUNTS_PER_REV)

    rep = Report()
    files: dict[str, Path] = {}
    data: dict[str, list[dict[str, str]]] = {}
    metas: dict[str, dict] = {}
    print("Run folder: %s" % base)
    print("Mission document: %s (%d stages)" % (args.mission_file, len(mission["stages"])))
    for dev in EXPECTED_HEADERS:
        f = newest(base / dev, "*.csv")
        print("\n[%s] %s" % (dev, f.name if f else "no CSV file"))
        rep.check(f is not None, "one CSV file was written")
        if f is None:
            continue
        files[dev] = f
        header, rows = read_rows(f)
        data[dev] = rows
        rep.check(header == EXPECTED_HEADERS[dev], "columns match Table 3", "" if header == EXPECTED_HEADERS[dev] else "got %s" % header)
        metas[dev] = check_sidecar(rep, f, len(rows))

        if dev == "analyzer":
            ts = [float(r["t_s"]) for r in rows]
            rep.check(abs(len(rows) - ocp_s) <= 1, "about %d rows for the %d s OCP window at 1 Hz (from the mission)" % (ocp_s, ocp_s), "rows=%d" % len(rows))
            rep.check(all(b > a for a, b in zip(ts, ts[1:])), "t_s strictly increases (no backward step)")
            if len(ts) > 1:
                mean_dt = (ts[-1] - ts[0]) / (len(ts) - 1)
                rep.check(0.9 <= mean_dt <= 1.1, "mean sampling interval is about 1 s", "%.4f s" % mean_dt)
        elif dev == "ctd":
            rep.check(abs(len(rows) - (scan_s + 1)) <= 1, "about %d rows for the %d s scan at 1 Hz (from the mission)" % (scan_s + 1, scan_s), "rows=%d" % len(rows))
            rep.check(all(all(r.get(c, "") != "" for c in CTD_CHANNELS) for r in rows), "all 11 AML channels present in every row")
        elif dev == "motor":
            events = [r["event"] for r in rows]
            rep.check(events == ["set_speed", "move_deg", "stop"] * 2, "set_speed, move_deg, stop for each of two rotations", str(events))
            moves = [r for r in rows if r["event"] == "move_deg"]
            rep.check(len(moves) == 2 and all(int(float(r["counts"])) == expect_counts for r in moves),
                      "a %g degree move is %d counts (%d counts per revolution)" % (deg1, expect_counts, COUNTS_PER_REV))
            rep.check(all(int(float(r["speed_param"])) == speed_param(rpm) for r in rows), "speed_param is %d at %g RPM" % (speed_param(rpm), rpm))
            if len(moves) == 2:
                dirs = [r["direction"] for r in moves]
                rep.check(dirs == ["forward", "reverse"], "first rotation forward, second reverse (from the mission)", str(dirs))
                pos = [float(r["deg"]) for r in moves]
                rep.check(pos == [deg1, deg1 - deg2], "position goes 0 -> %g -> %g degrees" % (deg1, deg1 - deg2), "recorded %s" % pos)
        elif dev == "relay":
            events = [r["event"] for r in rows]
            rep.check(events == ["open", "close"], "one open and one close of channel 1", str(events))

    print("\n[scheduling and concurrency]")
    have = all(d in data for d in EXPECTED_HEADERS) and all(len(data[d]) > 0 for d in EXPECTED_HEADERS)
    rep.check(have, "all four devices have rows for the timing checks")
    if have:
        t0 = when(data["ctd"][0])  # the CTD stage starts at start_at_s = 0, so its first row is the mission clock
        analyzer_lag = float(data["analyzer"][0]["t_s"])  # first sample is one period after the stage start

        def planned(st: dict) -> float:
            return float(st.get("start_at_s", 0.0))

        observed = {
            "motor_initial": (when(data["motor"][0]) - t0).total_seconds(),
            "relay_open": (when(data["relay"][0]) - t0).total_seconds(),
            "analyzer_ocp": (when(data["analyzer"][0]) - t0).total_seconds() - analyzer_lag,
            "motor_final": (when(data["motor"][3]) - t0).total_seconds() if len(data["motor"]) > 3 else float("nan"),
        }
        for sid, obs in observed.items():
            plan = planned(stage(mission, sid))
            rep.check(abs(obs - plan) <= START_TOLERANCE_S,
                      "stage %s starts at its planned %g s (within %.1f s)" % (sid, plan, START_TOLERANCE_S), "observed %.2f s" % obs)
        order = sorted(observed, key=lambda s: observed[s])
        rep.check([planned(stage(mission, s)) for s in order] == sorted(planned(stage(mission, s)) for s in order),
                  "stages start in the order of their planned start times", str(order))

        hold = (when(data["relay"][1]) - when(data["relay"][0])).total_seconds()
        rep.check(abs(hold - hold_s) <= 1.5, "relay held channel 1 open for the planned %g s" % hold_s, "%.1f s" % hold)

        brackets = observed["relay_open"] <= observed["analyzer_ocp"] + START_TOLERANCE_S and when(data["relay"][1]) >= when(data["analyzer"][-1])
        rep.check(brackets, "the valve opens no later than the OCP window and closes after its last sample (relay brackets the analyzer)")

        concurrent = (when(data["analyzer"][0]) < when(data["ctd"][-1])) and (when(data["motor"][0]) < when(data["relay"][-1]))
        rep.check(concurrent, "stages overlapped in time (concurrent swimlanes, not serial)")

        def work_s(st: dict) -> float:
            """Planned duration of one stage: its timed step, or the sum of its delays."""
            for s in st["steps"]:
                if s["op"] == "scan":
                    return float(s["duration_s"])
                if s["op"] == "ocp":
                    return float(s["time"])
            return sum(float(s["value"]) for s in st["steps"] if s["op"] == "delay_s")

        planned_end = max(planned(s) + work_s(s) for s in mission["stages"])
        serial = sum(work_s(s) for s in mission["stages"])
        span = (max(when(data[d][-1]) for d in data) - t0).total_seconds()
        rep.check(span <= planned_end + 5.0, "the run ended at about the planned %.1f s, far below the serial sum %.1f s" % (planned_end, serial),
                  "span %.1f s" % span)

        statuses = {d: metas[d].get("status") for d in metas}
        rep.check(all(s == "complete" for s in statuses.values()),
                  "every device file finished normally (the mission ended 'ok'; the result itself is not written to the CSV files)", str(statuses))

        # No lane writes rows that belong to another lane: each folder holds exactly one stream.
        iso = all(len({r["experiment_name"] for r in data[d]}) == 1 for d in data)
        rep.check(iso, "each file holds a single experiment_name (no interleaving of lanes)")

    print("\n%s" % ("All checks passed." if rep.failed == 0 else "%d check(s) failed." % rep.failed))
    return 0 if rep.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

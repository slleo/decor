"""Timeline / swimlane helpers for parallel mission execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from app.missions.models import Stage


@dataclass
class LaneItemSnap:
    stage_id: str
    label: str
    lane: str
    start_at_s: float
    duration_est_s: float
    status: str = "pending"  # pending|running|waiting_complete|waiting_online|done|failed|skipped
    progress: float = 0.0  # 0..1
    detail: str = ""


@dataclass
class TimelineView:
    elapsed_s: float = 0.0
    span_s: float = 0.0
    lanes: list[str] = field(default_factory=list)
    items: list[LaneItemSnap] = field(default_factory=list)


def stage_lane(stage: Stage) -> str:
    lane = (stage.lane or "").strip()
    if lane:
        return lane
    if stage.device:
        return stage.device
    script = (stage.script or "").replace("\\", "/")
    if "/" in script:
        return script.split("/", 1)[0] or "default"
    return "default"


def estimate_stage_duration_s(stage: Stage) -> float:
    """Expected work time for the UI bar / ruler.

    ``max_duration_s`` is a safety timeout, not the expected duration, so it is only
    used when the steps give no estimate (e.g. script stages or open-ended ops).
    Using the cap made the ruler read 75 s for a mission whose work ends near 56 s.
    """
    total = _estimate_steps_s(stage)
    if total > 0:
        cap = stage.max_duration_s
        if cap is not None and cap > 0:
            total = min(total, float(cap))
        return max(3.0, total)
    if stage.max_duration_s is not None and stage.max_duration_s > 0:
        return float(stage.max_duration_s)
    return 30.0


def _estimate_steps_s(stage: Stage) -> float:
    """Sum step durations; a delay that follows a timed move/experiment overlaps it.

    ``delay_s`` right after ``move_deg`` / an analyzer op / ``scan`` is the wait for that
    action to finish, so the pair counts as max(action, delay), not their sum.
    ``wait_end`` only waits for the preceding op and adds nothing of its own.
    """
    total = 0.0
    last_rpm = 0.0
    last_action = 0.0  # duration of the immediately preceding timed action
    for s in stage.steps or []:
        if not isinstance(s, dict):
            continue
        op = str(s.get("op", "")).lower()
        if op == "set_speed":
            rpm = float(s.get("rpm", 0) or 0)
            if rpm > 0:
                last_rpm = rpm
            last_action = 0.0
        elif op in ("delay_s", "delay"):
            d = float(s.get("value", 0) or 0)
            if last_action > 0:
                total += max(0.0, d - last_action)
            else:
                total += d
            last_action = 0.0
        elif op in ("ocp", "pot", "gal", "lsv", "cv", "dpv"):
            last_action = float(s.get("time", 0) or 0) + float(s.get("wait", 0) or 0)
            total += last_action
        elif op == "eis":
            last_action = 120.0  # rough upper bound for UI bar only
            total += last_action
        elif op == "impe":
            last_action = 180.0  # Mott-Schottky bias sweep; rough UI bar estimate
            total += last_action
        elif op == "move_deg":
            deg = abs(float(s.get("deg", 22.5) or 22.5))
            if last_rpm > 0:
                last_action = max(0.5, deg / 360.0 / last_rpm * 60.0)
            else:
                last_action = max(2.0, deg / 10.0)
            total += last_action
        elif op == "scan":
            last_action = float(s.get("duration_s", 0) or 0) or 8.0
            total += last_action
        elif op == "wait_end":
            if last_action <= 0:
                total += min(60.0, float(s.get("timeout_s", 60) or 60) * 0.1)
            # otherwise it only waits for the preceding op: no extra time
        else:
            last_action = 0.0
    # delay_after_s is a gap after the node, not part of the work bar
    return total


def stage_start_at_s(stage: Stage) -> float:
    if stage.start_at_s is None:
        return 0.0
    return max(0.0, float(stage.start_at_s))


def mission_uses_timeline(
    execution: str, stages: list[Stage] | None = None
) -> bool:
    """Mode follows mission.execution only (UI checkbox / saved field).

    Leftover ``start_at_s`` on serial missions must not force timeline runtime.
    ``stages`` kept for call-site compatibility.
    """
    _ = stages
    return (execution or "").strip().lower() == "timeline"


def build_timeline_preview(
    stages: list[Stage], *, execution: str = "timeline"
) -> TimelineView:
    """Static preview for UI before / outside a run.

    - serial: stages chain on a global cursor (like classic run order)
    - timeline: honor each node's ``start_at_s`` (same as runtime intent);
      same-lane overlap means runtime will wait — bar starts stay authoritative
    """
    items: list[LaneItemSnap] = []
    lanes: list[str] = []
    span = 0.0
    serial = (execution or "").strip().lower() != "timeline"
    global_cursor = 0.0

    for st in stages:
        if st.skip:
            continue
        lane = stage_lane(st)
        if lane not in lanes:
            lanes.append(lane)
        dur = estimate_stage_duration_s(st)
        delay = float(st.delay_after_s or 0.0)
        if serial:
            start = (
                stage_start_at_s(st)
                if st.start_at_s is not None
                else global_cursor
            )
            start = max(start, global_cursor)
            global_cursor = start + dur + delay
        else:
            start = stage_start_at_s(st)
        span = max(span, start + dur + delay)
        items.append(
            LaneItemSnap(
                stage_id=st.id,
                label=st.display_label,
                lane=lane,
                start_at_s=start,
                duration_est_s=dur,
                status="pending",
            )
        )
    return TimelineView(elapsed_s=0.0, span_s=max(span, 1.0), lanes=lanes, items=items)


def lane_device_key(stage: Stage) -> Optional[str]:
    """Device identity used for mutual exclusion (None = no lock)."""
    if stage.device == "timer":
        return None
    if stage.device:
        return stage.device
    script = (stage.script or "").replace("\\", "/")
    if script.startswith("analyzer") or "analyzer" in script:
        return "analyzer"
    if script.startswith("motor"):
        return "motor"
    if script.startswith("relay"):
        return "relay"
    if script.startswith("ctd"):
        return "ctd"
    return None

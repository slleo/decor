"""Static pre-flight validator for mission and suite documents.

The checks mirror ``schema/mission.schema.json`` (JSON Schema Draft-07) so that the
published schema and the runtime accept the same documents, with one deliberate
extension: a stage may reference an external ``script`` instead of inlining
``device`` + ``steps``.

Unlike a fail-fast check, :func:`validate_document` collects *all* problems and
reports each with a JSON-path style location, so an operator can fix a mission
file in one pass before any hardware is actuated. The module has no third-party
dependency and does not import any GUI or driver code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

DEVICES = frozenset({"analyzer", "cs100m", "motor", "relay", "ctd", "timer"})
EXECUTION_MODES = frozenset({"timeline", "serial"})
ON_FAIL = frozenset({"abort", "continue"})
ON_OFFLINE = frozenset({"wait_reconnect", "continue", "abort"})
ON_TIMEOUT = frozenset({"stop_then_continue", "stop_then_abort", "abort"})
COMPLETE_MODES = frozenset({"any", "all"})
CONDITION_TYPES = frozenset({"exp_end", "data_stall", "script_done"})

# Operations accepted per device. These tables are deliberately duplicated from
# ``app.scripts.engine`` so that this module stays free of GUI and driver imports;
# ``tests/test_validator.py`` fails if the two ever drift apart.
COMMON_OPS = frozenset({"delay_s", "log"})
DEVICE_OPS: dict[str, frozenset[str]] = {
    "relay": frozenset(
    {
        "all_close", "all_open", "close", "delay", "interlock", "jog", "latch", "open",
    }
    ),
    "motor": frozenset(
    {
        "move_counts", "move_deg", "set_speed", "stop",
    }
    ),
    "ctd": frozenset(
    {
        "command", "monitor_start", "monitor_stop", "scan",
    }
    ),
    "analyzer": frozenset(
    {
        "cv", "dpv", "eis", "gal", "impe", "lsv", "ocp", "pause", "pot", "resume", "stop",
        "wait_end",
    }
    ),
    "timer": frozenset(),
}
DEVICE_OPS["cs100m"] = DEVICE_OPS["analyzer"]

_STAGE_ID_RE = re.compile(r"^[a-z0-9_]+$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

_MISSION_KEYS = frozenset(
    {
        "kind", "version", "name", "enabled", "description", "category", "experiment",
        "tags", "execution", "on_fail", "on_offline", "reconnect_interval_s",
        "reconnect_max_wait_s", "schedule", "concurrency", "stages",
    }
)
_SUITE_KEYS = frozenset(
    {
        "kind", "version", "name", "enabled", "description", "category", "experiment",
        "tags", "schedule", "sequence", "missions", "on_fail",
    }
)
_STAGE_KEYS = frozenset(
    {
        "id", "label", "lane", "start_at_s", "device", "steps", "tags", "complete_when",
        "max_duration_s", "on_timeout", "delay_after_s", "skip", "on_offline",
        "reconnect_interval_s", "reconnect_max_wait_s", "script",
    }
)

# Required numeric parameters per operation: name -> (minimum, exclusive_minimum)
_STEP_NUMBERS: dict[str, dict[str, tuple[float, bool]]] = {
    "ocp": {"time": (0.0, True), "freq": (0.0, True)},
    "set_speed": {"rpm": (0.0, True)},
    "move_deg": {"deg": (0.0, True)},
    "move_counts": {"counts": (0.0, True)},
    "scan": {"duration_s": (0.0, False)},
    "delay_s": {"value": (0.0, False)},
    "wait_end": {"timeout_s": (0.0, True)},
}
_RELAY_CHANNEL_OPS = frozenset({"open", "close"})
_RELAY_CHANNELS = (1, 32)
_MOTOR_RPM_RANGE = (0.1, 30.0)


@dataclass(frozen=True)
class Issue:
    """One validation problem, located by a JSON-path style string."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_number(
    issues: list[Issue], path: str, value: Any, *, minimum: float | None = None, exclusive: bool = False
) -> None:
    if not _is_num(value):
        issues.append(Issue(path, f"must be a number, got {type(value).__name__}"))
        return
    if minimum is None:
        return
    if exclusive and not value > minimum:
        issues.append(Issue(path, f"must be > {minimum:g}, got {value:g}"))
    elif not exclusive and value < minimum:
        issues.append(Issue(path, f"must be >= {minimum:g}, got {value:g}"))


def _check_enum(issues: list[Issue], path: str, value: Any, allowed: frozenset[str]) -> None:
    if not isinstance(value, str) or value.lower() not in allowed:
        issues.append(Issue(path, f"must be one of {sorted(allowed)}, got {value!r}"))


def _check_unknown(issues: list[Issue], path: str, doc: dict[str, Any], allowed: frozenset[str]) -> None:
    for key in doc:
        if key not in allowed:
            issues.append(Issue(f"{path}.{key}" if path else key, "unexpected property"))


def _check_step(issues: list[Issue], path: str, step: Any, device: str) -> None:
    if not isinstance(step, dict):
        issues.append(Issue(path, "must be an object"))
        return
    if step.get("skip"):
        return
    op = str(step.get("op", "")).lower()
    if not op:
        issues.append(Issue(path, "missing 'op'"))
        return
    if op not in COMMON_OPS and op not in DEVICE_OPS.get(device, frozenset()):
        issues.append(Issue(f"{path}.op", f"operation {op!r} is not supported by device {device!r}"))
        return
    for name, (minimum, exclusive) in _STEP_NUMBERS.get(op, {}).items():
        if name in step:
            _check_number(issues, f"{path}.{name}", step[name], minimum=minimum, exclusive=exclusive)
    if op == "set_speed" and _is_num(step.get("rpm")):
        lo, hi = _MOTOR_RPM_RANGE
        if not lo <= step["rpm"] <= hi:
            issues.append(Issue(f"{path}.rpm", f"must be within [{lo:g}, {hi:g}] RPM, got {step['rpm']:g}"))
    if op in _RELAY_CHANNEL_OPS:
        ch = step.get("channel")
        lo, hi = _RELAY_CHANNELS
        if not isinstance(ch, int) or isinstance(ch, bool) or not lo <= ch <= hi:
            issues.append(Issue(f"{path}.channel", f"must be an integer in [{lo}, {hi}], got {ch!r}"))


def _check_complete_when(issues: list[Issue], path: str, cw: Any) -> None:
    if not isinstance(cw, dict):
        issues.append(Issue(path, "must be an object"))
        return
    _check_unknown(issues, path, cw, frozenset({"mode", "conditions"}))
    if "mode" not in cw:
        issues.append(Issue(f"{path}.mode", "missing required property"))
    else:
        _check_enum(issues, f"{path}.mode", cw["mode"], COMPLETE_MODES)
    conds = cw.get("conditions")
    if not isinstance(conds, list) or not conds:
        issues.append(Issue(f"{path}.conditions", "must be a non-empty array"))
        return
    for j, c in enumerate(conds):
        cpath = f"{path}.conditions[{j}]"
        if not isinstance(c, dict):
            issues.append(Issue(cpath, "must be an object"))
            continue
        _check_unknown(issues, cpath, c, frozenset({"type", "window_s", "min_stable"}))
        _check_enum(issues, f"{cpath}.type", c.get("type"), CONDITION_TYPES)
        if "window_s" in c:
            _check_number(issues, f"{cpath}.window_s", c["window_s"], minimum=0.0, exclusive=True)
        if "min_stable" in c:
            ms = c["min_stable"]
            if not isinstance(ms, int) or isinstance(ms, bool) or ms < 1:
                issues.append(Issue(f"{cpath}.min_stable", f"must be an integer >= 1, got {ms!r}"))


def _check_stage(issues: list[Issue], index: int, st: Any, seen_ids: set[str]) -> None:
    path = f"stages[{index}]"
    if not isinstance(st, dict):
        issues.append(Issue(path, "must be an object"))
        return
    _check_unknown(issues, path, st, _STAGE_KEYS)

    sid = st.get("id")
    if sid is None or str(sid).strip() == "":
        issues.append(Issue(f"{path}.id", "missing required property"))
    else:
        if not isinstance(sid, str) or not _STAGE_ID_RE.match(sid):
            issues.append(Issue(f"{path}.id", f"must match {_STAGE_ID_RE.pattern}, got {sid!r}"))
        if sid in seen_ids:
            issues.append(Issue(f"{path}.id", f"duplicate stage id {sid!r}"))
        seen_ids.add(str(sid))

    has_script = bool(str(st.get("script") or "").strip())
    device = str(st.get("device") or "").lower()
    steps = st.get("steps")
    has_inline = bool(device) and isinstance(steps, list) and len(steps) > 0
    if not has_script and not has_inline:
        issues.append(Issue(path, "needs either 'script', or both 'device' and a non-empty 'steps'"))
    if device:
        _check_enum(issues, f"{path}.device", device, DEVICES)
    if steps is not None:
        if not isinstance(steps, list):
            issues.append(Issue(f"{path}.steps", "must be an array"))
        elif has_inline and device in DEVICES:
            for k, step in enumerate(steps):
                _check_step(issues, f"{path}.steps[{k}]", step, device)

    if "start_at_s" in st:
        _check_number(issues, f"{path}.start_at_s", st["start_at_s"], minimum=0.0)
    if "max_duration_s" in st:
        _check_number(issues, f"{path}.max_duration_s", st["max_duration_s"], minimum=0.0, exclusive=True)
    if "delay_after_s" in st:
        _check_number(issues, f"{path}.delay_after_s", st["delay_after_s"], minimum=0.0)
    if "reconnect_interval_s" in st:
        _check_number(issues, f"{path}.reconnect_interval_s", st["reconnect_interval_s"], minimum=0.5)
    if "reconnect_max_wait_s" in st:
        _check_number(issues, f"{path}.reconnect_max_wait_s", st["reconnect_max_wait_s"], minimum=0.0)
    if "on_timeout" in st:
        _check_enum(issues, f"{path}.on_timeout", st["on_timeout"], ON_TIMEOUT)
    if "on_offline" in st:
        _check_enum(issues, f"{path}.on_offline", st["on_offline"], ON_OFFLINE)
    if "lane" in st and (not isinstance(st["lane"], str) or not st["lane"].strip()):
        issues.append(Issue(f"{path}.lane", "must be a non-empty string"))
    if "complete_when" in st and st["complete_when"] is not None:
        _check_complete_when(issues, f"{path}.complete_when", st["complete_when"])


def _check_schedule(issues: list[Issue], doc: dict[str, Any]) -> None:
    sched = doc.get("schedule")
    if sched is None:
        return
    if not isinstance(sched, dict):
        issues.append(Issue("schedule", "must be an object"))
        return
    for j, t in enumerate(sched.get("times") or []):
        if not _TIME_RE.match(str(t).strip()):
            issues.append(Issue(f"schedule.times[{j}]", f"must be HH:MM, got {t!r}"))


def validate_document(doc: Any) -> list[Issue]:
    """Return every problem found in a mission or suite document (empty list = valid)."""
    issues: list[Issue] = []
    if not isinstance(doc, dict):
        return [Issue("$", "document must be a JSON object")]
    kind = str(doc.get("kind", "mission")).lower()
    if kind not in ("mission", "suite"):
        return [Issue("kind", f"must be 'mission' or 'suite', got {doc.get('kind')!r}")]
    if not str(doc.get("name") or "").strip():
        issues.append(Issue("name", "missing required property"))
    _check_schedule(issues, doc)

    if kind == "suite":
        _check_unknown(issues, "", doc, _SUITE_KEYS)
        seq = doc.get("sequence") or doc.get("missions")
        if not isinstance(seq, list) or not seq:
            issues.append(Issue("sequence", "must be a non-empty array"))
        else:
            for i, item in enumerate(seq):
                if isinstance(item, str):
                    if not item.strip():
                        issues.append(Issue(f"sequence[{i}]", "empty mission name"))
                elif not isinstance(item, dict) or not str(item.get("mission") or item.get("name") or "").strip():
                    issues.append(Issue(f"sequence[{i}]", "needs a mission name"))
        return issues

    _check_unknown(issues, "", doc, _MISSION_KEYS)
    if "execution" in doc:
        _check_enum(issues, "execution", doc["execution"], EXECUTION_MODES)
    if "on_fail" in doc:
        _check_enum(issues, "on_fail", doc["on_fail"], ON_FAIL)
    if "on_offline" in doc:
        _check_enum(issues, "on_offline", doc["on_offline"], ON_OFFLINE)
    if "reconnect_interval_s" in doc:
        _check_number(issues, "reconnect_interval_s", doc["reconnect_interval_s"], minimum=0.5)
    if "reconnect_max_wait_s" in doc:
        _check_number(issues, "reconnect_max_wait_s", doc["reconnect_max_wait_s"], minimum=0.0)

    stages = doc.get("stages")
    if not isinstance(stages, list) or not stages:
        issues.append(Issue("stages", "must be a non-empty array"))
        return issues
    seen: set[str] = set()
    for i, st in enumerate(stages):
        _check_stage(issues, i, st, seen)
    return issues


def format_issues(issues: list[Issue], *, limit: int = 12) -> str:
    """Human-readable multi-line report, truncated to ``limit`` entries."""
    lines = [str(x) for x in issues[:limit]]
    if len(issues) > limit:
        lines.append(f"... and {len(issues) - limit} more")
    return "\n".join(lines)

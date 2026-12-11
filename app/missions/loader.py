from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Union

from app.missions.models import (
    Concurrency,
    MissionDoc,
    OnFail,
    OnOffline,
    Schedule,
    Stage,
    SuiteDoc,
    SuiteItem,
)
from app.missions.validator import format_issues, validate_document
from app.scripts.engine import ScriptEngine
from app.scripts.jsonc import loads_jsonc

log = logging.getLogger("decor.mission")

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_DEVICES = frozenset({"analyzer", "cs100m", "motor", "relay", "ctd", "timer"})

PackageDoc = Union[MissionDoc, SuiteDoc]


def _parse_tags(doc: dict[str, Any]) -> list[str]:
    return [str(x).strip() for x in (doc.get("tags") or []) if str(x).strip()]


def validate_stage_dict(st: dict[str, Any], *, index: int) -> None:
    if not isinstance(st, dict):
        raise ValueError(f"stages[{index}] 必须是对象")
    has_script = bool(str(st.get("script") or "").strip())
    device = str(st.get("device") or "").lower()
    steps = st.get("steps")
    has_inline = bool(device) and isinstance(steps, list) and len(steps) > 0
    if not has_script and not has_inline:
        raise ValueError(
            f"stages[{index}] 需提供 script，或同时提供 device + steps（内嵌节点）"
        )
    if has_inline:
        if device not in _DEVICES:
            raise ValueError(f"stages[{index}].device 非法: {device!r}")
        ScriptEngine.validate({"device": device, "steps": steps})
    cw = st.get("complete_when")
    if cw is not None:
        if not isinstance(cw, dict):
            raise ValueError(f"stages[{index}].complete_when 必须是对象")
        for j, c in enumerate(cw.get("conditions") or []):
            t = str((c or {}).get("type", "")).lower()
            if t not in ("exp_end", "data_stall", "script_done"):
                raise ValueError(f"stages[{index}] 不支持的条件 type={t!r}")


def _raise_on_issues(doc: dict[str, Any]) -> None:
    """Run the static validator and raise one ValueError listing every problem."""
    issues = validate_document(doc)
    if issues:
        raise ValueError(f"{len(issues)} validation error(s):\n{format_issues(issues)}")


def validate_mission_dict(doc: dict[str, Any]) -> None:
    _raise_on_issues(doc)
    kind = str(doc.get("kind", "mission")).lower()
    if kind != "mission":
        raise ValueError("kind 必须为 mission")
    if not doc.get("name"):
        raise ValueError("缺少 name")
    stages = doc.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("stages 必须为非空数组")
    seen_ids: set[str] = set()
    for i, st in enumerate(stages):
        validate_stage_dict(st, index=i)
        sid = str((st or {}).get("id") or "").strip()
        if sid:
            if sid in seen_ids:
                raise ValueError(f"stages 节点 id 重复: {sid!r}")
            seen_ids.add(sid)
    sched = doc.get("schedule") or {}
    for t in sched.get("times") or []:
        if not _TIME_RE.match(str(t).strip()):
            raise ValueError(f"非法时刻 {t!r}，应为 HH:MM")


def validate_suite_dict(doc: dict[str, Any]) -> None:
    _raise_on_issues(doc)
    if str(doc.get("kind", "")).lower() != "suite":
        raise ValueError("kind 必须为 suite")
    if not doc.get("name"):
        raise ValueError("缺少 name")
    seq = doc.get("sequence") or doc.get("missions")
    if not isinstance(seq, list) or not seq:
        raise ValueError("suite.sequence 必须为非空数组")
    for i, item in enumerate(seq):
        if isinstance(item, str):
            if not item.strip():
                raise ValueError(f"sequence[{i}] 空名称")
            continue
        if not isinstance(item, dict) or not str(item.get("mission") or item.get("name") or "").strip():
            raise ValueError(f"sequence[{i}] 需 mission 名称")
    sched = doc.get("schedule") or {}
    for t in sched.get("times") or []:
        if not _TIME_RE.match(str(t).strip()):
            raise ValueError(f"非法时刻 {t!r}，应为 HH:MM")


def parse_mission(doc: dict[str, Any], *, path: str = "") -> MissionDoc:
    validate_mission_dict(doc)
    on_fail_s = str(doc.get("on_fail", "abort")).lower()
    try:
        on_fail = OnFail(on_fail_s)
    except ValueError:
        on_fail = OnFail.ABORT
    on_off_s = str(doc.get("on_offline", "wait_reconnect")).lower()
    try:
        on_offline = OnOffline(on_off_s)
    except ValueError:
        on_offline = OnOffline.WAIT_RECONNECT
    stages = [Stage.from_dict(s) for s in doc["stages"]]
    # Uniqueness on resolved ids (from_dict fills id from label/script)
    seen_resolved: set[str] = set()
    for i, st in enumerate(stages):
        sid = (st.id or "").strip() or f"stage_{i}"
        if sid in seen_resolved:
            raise ValueError(f"stages 节点 id 重复: {sid!r}")
        seen_resolved.add(sid)
        st.id = sid
    execution = str(doc.get("execution") or "serial").strip().lower()
    if execution not in ("serial", "timeline"):
        # Invalid field only — do not infer timeline from leftover start_at_s
        execution = "serial"
    if execution == "serial":
        for s in stages:
            s.start_at_s = None
    return MissionDoc(
        name=str(doc["name"]),
        path=path,
        enabled=bool(doc.get("enabled", True)),
        description=str(doc.get("description") or ""),
        category=str(doc.get("category") or ""),
        experiment=str(doc.get("experiment") or ""),
        tags=_parse_tags(doc),
        execution=execution,
        schedule=Schedule.from_dict(doc.get("schedule")),
        concurrency=Concurrency.from_dict(doc.get("concurrency")),
        on_fail=on_fail,
        on_offline=on_offline,
        reconnect_interval_s=float(doc.get("reconnect_interval_s", 3) or 3),
        reconnect_max_wait_s=float(doc.get("reconnect_max_wait_s", 0) or 0),
        stages=stages,
        raw=doc,
    )


def parse_suite(doc: dict[str, Any], *, path: str = "") -> SuiteDoc:
    validate_suite_dict(doc)
    on_fail_s = str(doc.get("on_fail", "abort")).lower()
    try:
        on_fail = OnFail(on_fail_s)
    except ValueError:
        on_fail = OnFail.ABORT
    raw_seq = doc.get("sequence") or doc.get("missions") or []
    sequence: list[SuiteItem] = []
    for item in raw_seq:
        if isinstance(item, str):
            sequence.append(SuiteItem(mission=item.strip()))
        else:
            sequence.append(SuiteItem.from_dict(item))
    return SuiteDoc(
        name=str(doc["name"]),
        path=path,
        enabled=bool(doc.get("enabled", True)),
        description=str(doc.get("description") or ""),
        category=str(doc.get("category") or ""),
        experiment=str(doc.get("experiment") or ""),
        tags=_parse_tags(doc),
        schedule=Schedule.from_dict(doc.get("schedule")),
        concurrency=Concurrency.from_dict(doc.get("concurrency")),
        on_fail=on_fail,
        sequence=sequence,
        raw=doc,
    )


def parse_package(doc: dict[str, Any], *, path: str = "") -> PackageDoc:
    kind = str(doc.get("kind", "mission")).lower()
    if kind == "suite":
        return parse_suite(doc, path=path)
    return parse_mission(doc, path=path)


def load_mission(path: Path) -> MissionDoc:
    text = path.read_text(encoding="utf-8")
    doc = loads_jsonc(text)
    if not isinstance(doc, dict):
        raise ValueError("根节点须为对象")
    return parse_mission(doc, path=str(path))


def load_package(path: Path) -> PackageDoc:
    text = path.read_text(encoding="utf-8")
    doc = loads_jsonc(text)
    if not isinstance(doc, dict):
        raise ValueError("根节点须为对象")
    return parse_package(doc, path=str(path))


def load_missions_dir(root: Path) -> list[MissionDoc]:
    """Backward-compatible: missions only (skips suites)."""
    packs = load_packages_dir(root)
    return [p for p in packs if isinstance(p, MissionDoc)]


def load_packages_dir(root: Path) -> list[PackageDoc]:
    if not root.is_dir():
        return []
    out: list[PackageDoc] = []
    files = sorted(root.glob("*.json")) + sorted(root.glob("*.jsonc"))
    seen: set[Path] = set()
    for f in files:
        if f.name.startswith("."):
            continue  # UI state such as .library_ui.json is not a mission package
        key = f.resolve()
        if key in seen:
            continue
        seen.add(key)
        try:
            out.append(load_package(f))
        except Exception as e:
            log.warning("skip package %s: %s", f.name, e)
    return out


def resolve_script_path(script_root: Path, rel: str) -> Path:
    """Resolve stage.script against script_root (forbid path escape)."""
    rel = rel.replace("\\", "/").lstrip("/")
    path = (script_root / rel).resolve()
    root = script_root.resolve()
    if not str(path).startswith(str(root)):
        raise ValueError(f"非法脚本路径: {rel}")
    if not path.is_file():
        raise FileNotFoundError(f"脚本不存在: {rel}")
    return path


def stage_to_script_doc(stage: Stage) -> dict[str, Any]:
    """Materialize a runnable leaf document from a stage (inline only)."""
    if not stage.is_inline:
        raise ValueError(f"stage {stage.id} 非内嵌节点")
    device = "analyzer" if stage.device == "cs100m" else stage.device
    return {
        "version": 1,
        "name": stage.display_label,
        "device": device,
        "steps": list(stage.steps),
    }


def mission_to_dict(m: MissionDoc) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "mission",
        "version": 1,
        "name": m.name,
        "enabled": m.enabled,
        "description": m.description,
        "category": m.category,
        "experiment": m.experiment,
        "tags": list(m.tags),
        "execution": (m.execution or "serial").strip().lower() or "serial",
        "schedule": m.schedule.to_dict(),
        "concurrency": m.concurrency.to_dict(),
        "on_fail": m.on_fail.value,
        "on_offline": m.on_offline.value,
        "reconnect_interval_s": m.reconnect_interval_s,
        "reconnect_max_wait_s": m.reconnect_max_wait_s,
        "stages": [s.to_dict() for s in m.stages],
    }
    return out


def suite_to_dict(s: SuiteDoc) -> dict[str, Any]:
    return {
        "kind": "suite",
        "version": 1,
        "name": s.name,
        "enabled": s.enabled,
        "description": s.description,
        "category": s.category,
        "experiment": s.experiment,
        "tags": list(s.tags),
        "schedule": s.schedule.to_dict(),
        "concurrency": s.concurrency.to_dict(),
        "on_fail": s.on_fail.value,
        "sequence": [i.to_dict() for i in s.sequence],
    }


def package_to_dict(p: PackageDoc) -> dict[str, Any]:
    if isinstance(p, SuiteDoc):
        return suite_to_dict(p)
    return mission_to_dict(p)


def save_package(path: Path, package: PackageDoc | dict[str, Any]) -> Path:
    """Validate and write JSON (no JSONC comments)."""
    if isinstance(package, (MissionDoc, SuiteDoc)):
        doc = package_to_dict(package)
    else:
        doc = dict(package)
    kind = str(doc.get("kind", "mission")).lower()
    if kind == "suite":
        validate_suite_dict(doc)
    else:
        doc.setdefault("kind", "mission")
        validate_mission_dict(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Stable, readable UTF-8 JSON
    text = json.dumps(doc, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def safe_filename(name: str) -> str:
    bad = '<>:"/\\|?*'
    cleaned = "".join("_" if c in bad else c for c in name.strip())
    return cleaned or "untitled"

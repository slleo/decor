from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class OnFail(str, Enum):
    ABORT = "abort"
    CONTINUE = "continue"


class OnOffline(str, Enum):
    """When the stage device drops mid-run."""

    WAIT_RECONNECT = "wait_reconnect"  # retry connect until online, then replay stage
    ABORT = "abort"
    CONTINUE = "continue"


class OnTimeout(str, Enum):
    STOP_THEN_CONTINUE = "stop_then_continue"
    STOP_THEN_ABORT = "stop_then_abort"
    ABORT = "abort"


class CompleteMode(str, Enum):
    ANY = "any"
    ALL = "all"


class ConcurrencyMode(str, Enum):
    QUEUE = "queue"
    SKIP_IF_BUSY = "skip_if_busy"


@dataclass
class Condition:
    type: str  # exp_end | data_stall | script_done
    window_s: float = 30.0
    min_stable: int = 5

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Condition":
        return Condition(
            type=str(d.get("type", "")).lower(),
            window_s=float(d.get("window_s", 30)),
            min_stable=int(d.get("min_stable", 5)),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.type == "data_stall":
            out["window_s"] = self.window_s
            out["min_stable"] = self.min_stable
        return out


@dataclass
class CompleteWhen:
    mode: CompleteMode = CompleteMode.ANY
    conditions: list[Condition] = field(default_factory=list)

    @staticmethod
    def from_dict(d: Optional[dict[str, Any]]) -> Optional["CompleteWhen"]:
        if not d:
            return None
        mode = CompleteMode(str(d.get("mode", "any")).lower())
        conds = [Condition.from_dict(c) for c in (d.get("conditions") or [])]
        return CompleteWhen(mode=mode, conditions=conds)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "conditions": [c.to_dict() for c in self.conditions],
        }


@dataclass
class Stage:
    """One node in a mission timeline / swimlane.

    Prefer inline ``device`` + ``steps`` (editor default). Legacy ``script``
    path relative to script/ still works.

    Timeline mode (mission.execution == \"timeline\"):
    - ``lane``: swimlane id (default = device)
    - ``start_at_s``: start offset from mission T0 (seconds); None → 0 in timeline
    """

    id: str
    script: str = ""
    label: str = ""
    device: str = ""  # analyzer|motor|relay|ctd|timer when inline
    steps: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    lane: str = ""  # swimlane; empty → derive from device/script
    start_at_s: Optional[float] = None  # relative to mission T0 (timeline)
    complete_when: Optional[CompleteWhen] = None
    max_duration_s: Optional[float] = None
    on_timeout: OnTimeout = OnTimeout.STOP_THEN_CONTINUE
    delay_after_s: float = 0.0
    skip: bool = False
    on_offline: Optional[OnOffline] = None  # None → inherit mission
    reconnect_interval_s: Optional[float] = None
    reconnect_max_wait_s: Optional[float] = None  # None → inherit; 0 or omit = unlimited

    @property
    def is_inline(self) -> bool:
        return bool(self.device) and bool(self.steps)

    @property
    def display_label(self) -> str:
        if self.label.strip():
            return self.label.strip()
        if self.is_inline:
            return f"{self.device}:{self.id}"
        return self.script or self.id

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Stage":
        ot = str(d.get("on_timeout", "stop_then_continue")).lower()
        try:
            on_timeout = OnTimeout(ot)
        except ValueError:
            on_timeout = OnTimeout.STOP_THEN_CONTINUE
        md = d.get("max_duration_s")
        steps = d.get("steps") or []
        if not isinstance(steps, list):
            steps = []
        tags = [str(x).strip() for x in (d.get("tags") or []) if str(x).strip()]
        on_off = None
        if d.get("on_offline") is not None:
            try:
                on_off = OnOffline(str(d.get("on_offline")).lower())
            except ValueError:
                on_off = OnOffline.WAIT_RECONNECT
        ri = d.get("reconnect_interval_s")
        rw = d.get("reconnect_max_wait_s")
        start_raw = d.get("start_at_s", d.get("t0_s"))
        start_at: Optional[float]
        if start_raw is None:
            start_at = None
        else:
            try:
                start_at = float(start_raw)
            except (TypeError, ValueError):
                start_at = None
        return Stage(
            id=str(d.get("id") or d.get("label") or d.get("script") or "stage"),
            script=str(d.get("script") or ""),
            label=str(d.get("label") or ""),
            device=str(d.get("device") or "").lower(),
            steps=[dict(s) for s in steps if isinstance(s, dict)],
            tags=tags,
            lane=str(d.get("lane") or "").strip(),
            start_at_s=start_at,
            complete_when=CompleteWhen.from_dict(d.get("complete_when")),
            max_duration_s=float(md) if md is not None else None,
            on_timeout=on_timeout,
            delay_after_s=float(d.get("delay_after_s", 0) or 0),
            skip=bool(d.get("skip")),
            on_offline=on_off,
            reconnect_interval_s=float(ri) if ri is not None else None,
            reconnect_max_wait_s=float(rw) if rw is not None else None,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id}
        if self.label:
            out["label"] = self.label
        if self.tags:
            out["tags"] = list(self.tags)
        if self.lane:
            out["lane"] = self.lane
        if self.start_at_s is not None:
            out["start_at_s"] = float(self.start_at_s)
        if self.is_inline:
            out["device"] = self.device
            out["steps"] = list(self.steps)
        elif self.script:
            out["script"] = self.script
        if self.complete_when is not None:
            out["complete_when"] = self.complete_when.to_dict()
        if self.max_duration_s is not None:
            out["max_duration_s"] = self.max_duration_s
        if self.on_timeout != OnTimeout.STOP_THEN_CONTINUE:
            out["on_timeout"] = self.on_timeout.value
        if self.delay_after_s:
            out["delay_after_s"] = self.delay_after_s
        if self.skip:
            out["skip"] = True
        if self.on_offline is not None:
            out["on_offline"] = self.on_offline.value
        if self.reconnect_interval_s is not None:
            out["reconnect_interval_s"] = self.reconnect_interval_s
        if self.reconnect_max_wait_s is not None:
            out["reconnect_max_wait_s"] = self.reconnect_max_wait_s
        return out


@dataclass
class Schedule:
    times: list[str] = field(default_factory=list)  # "HH:MM"
    tz: str = "Asia/Shanghai"
    enabled: bool = True

    @staticmethod
    def from_dict(d: Optional[dict[str, Any]]) -> "Schedule":
        if not d:
            return Schedule()
        times = [str(x).strip() for x in (d.get("times") or []) if str(x).strip()]
        return Schedule(
            times=times,
            tz=str(d.get("tz") or "Asia/Shanghai"),
            enabled=bool(d.get("enabled", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tz": self.tz,
            "times": list(self.times),
            "enabled": self.enabled,
        }


@dataclass
class Concurrency:
    mode: ConcurrencyMode = ConcurrencyMode.QUEUE
    device_lock: bool = True

    @staticmethod
    def from_dict(d: Optional[dict[str, Any]]) -> "Concurrency":
        if not d:
            return Concurrency()
        mode_s = str(d.get("mode", "queue")).lower()
        try:
            mode = ConcurrencyMode(mode_s)
        except ValueError:
            mode = ConcurrencyMode.QUEUE
        return Concurrency(mode=mode, device_lock=bool(d.get("device_lock", True)))

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode.value, "device_lock": self.device_lock}


@dataclass
class MissionDoc:
    """One workflow: device nodes (stages), serial or timeline swimlanes."""

    name: str
    path: str = ""
    enabled: bool = True
    description: str = ""
    category: str = ""
    experiment: str = ""
    tags: list[str] = field(default_factory=list)
    # serial = classic one-by-one; timeline = parallel swimlanes by start_at_s
    execution: str = "serial"
    schedule: Schedule = field(default_factory=Schedule)
    concurrency: Concurrency = field(default_factory=Concurrency)
    on_fail: OnFail = OnFail.ABORT
    on_offline: OnOffline = OnOffline.WAIT_RECONNECT
    reconnect_interval_s: float = 3.0
    reconnect_max_wait_s: float = 0.0  # 0 = unlimited
    stages: list[Stage] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def schedule_enabled(self) -> bool:
        return self.enabled and self.schedule.enabled and bool(self.schedule.times)

    @property
    def kind(self) -> str:
        return "mission"


@dataclass
class SuiteItem:
    """One entry in a multi-mission experiment pack."""

    mission: str
    skip: bool = False
    label: str = ""

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "SuiteItem":
        return SuiteItem(
            mission=str(d.get("mission") or d.get("name") or "").strip(),
            skip=bool(d.get("skip")),
            label=str(d.get("label") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mission": self.mission}
        if self.label:
            out["label"] = self.label
        if self.skip:
            out["skip"] = True
        return out


@dataclass
class SuiteDoc:
    """Ordered pack of missions = multiple workflows / experiments in sequence."""

    name: str
    path: str = ""
    enabled: bool = True
    description: str = ""
    category: str = ""
    experiment: str = ""
    tags: list[str] = field(default_factory=list)
    schedule: Schedule = field(default_factory=Schedule)
    concurrency: Concurrency = field(default_factory=Concurrency)
    on_fail: OnFail = OnFail.ABORT
    sequence: list[SuiteItem] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def schedule_enabled(self) -> bool:
        return self.enabled and self.schedule.enabled and bool(self.schedule.times)

    @property
    def kind(self) -> str:
        return "suite"


class RunState(str, Enum):
    IDLE = "idle"
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_COMPLETE = "waiting_complete"
    WAITING_ONLINE = "waiting_online"
    FINISHED = "finished"
    FAILED = "failed"
    ABORTED = "aborted"
    SKIPPED = "skipped"

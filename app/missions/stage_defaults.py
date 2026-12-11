"""Default stage builders for the visual mission editor."""

from __future__ import annotations

from typing import Any

from app.missions.models import CompleteWhen, Condition, CompleteMode, Stage


def default_analyzer_steps(method: str = "ocp") -> list[dict[str, Any]]:
    m = method.lower()
    if m == "cv":
        return [
            {
                "op": "cv",
                "wait": 3,
                "e1": 0.0,
                "e2": 0.8,
                "e3": 0.8,
                "e4": 0.0,
                "rate": 0.05,
                "freq": 1,
                "cycles": 1,
            },
            {"op": "wait_end", "timeout_s": 1200},
            {"op": "stop"},
        ]
    if m == "eis":
        return [
            {
                "op": "eis",
                "init_f": 100000,
                "final_f": 0.1,
                "bias": 0,
                "rel_ocp": False,
                "amp": 0.01,
                "points": 60,
            },
            {"op": "wait_end", "timeout_s": 3600},
            {"op": "stop"},
        ]
    if m in ("impe", "mott", "schottky"):
        return [
            {
                "op": "impe",
                "freq": 1000,
                "amp": 0.01,
                "init": -0.5,
                "final": 0.5,
                "inc": 0.05,
            },
            {"op": "wait_end", "timeout_s": 3600},
            {"op": "stop"},
        ]
    if m == "lsv":
        return [
            {
                "op": "lsv",
                "wait": 3,
                "init": 0.0,
                "final": 0.8,
                "rate": 0.05,
                "freq": 1,
            },
            # cover wait + |ΔE|/rate with margin (was fixed 600s → slow-scan wait_end timeout)
            {
                "op": "wait_end",
                "timeout_s": max(600.0, 3.0 + abs(0.8 - 0.0) / 0.05 * 1.5 + 120.0),
            },
            {"op": "stop"},
        ]
    if m == "pot":
        return [
            {"op": "pot", "wait": 3, "pot": 0.0, "time": 100, "freq": 1},
            {"op": "wait_end", "timeout_s": 240},
            {"op": "stop"},
        ]
    if m == "gal":
        return [
            {"op": "gal", "wait": 3, "current": 0.001, "time": 100, "freq": 1},
            {"op": "wait_end", "timeout_s": 240},
            {"op": "stop"},
        ]
    if m == "dpv":
        return [
            {
                "op": "dpv",
                "wait": 3,
                "init": 0.5,
                "final": 0.1,
                "inc": 0.004,
                "amp": 0.05,
                "width": 0.05,
                "period": 0.5,
                "sample": 1,
            },
            {"op": "wait_end", "timeout_s": 1800},
            {"op": "stop"},
        ]
    # OCP default
    return [
        {"op": "ocp", "time": 100, "freq": 1},
        {"op": "wait_end", "timeout_s": 240},
        {"op": "stop"},
    ]


def default_complete_when_for(device: str) -> CompleteWhen | None:
    d = device.lower()
    if d in ("analyzer", "cs100m"):
        return CompleteWhen(
            mode=CompleteMode.ANY,
            conditions=[
                Condition(type="exp_end"),
                Condition(type="data_stall", window_s=20, min_stable=6),
                Condition(type="script_done"),
            ],
        )
    return None


def make_stage(
    *,
    stage_id: str,
    device: str,
    label: str = "",
    method: str = "ocp",
    tags: list[str] | None = None,
) -> Stage:
    device = device.lower()
    if device == "analyzer":
        steps = default_analyzer_steps(method)
        max_d = 3600.0
    elif device == "motor":
        steps = [
            {"op": "set_speed", "rpm": 10},
            {"op": "move_deg", "deg": 22.5, "forward": True},
            {"op": "delay_s", "value": 8},
            {"op": "stop"},
        ]
        max_d = 120.0
    elif device == "relay":
        steps = [
            {"op": "open", "channel": 1},
            {"op": "delay_s", "value": 1},
            {"op": "close", "channel": 1},
        ]
        max_d = 60.0
    elif device == "ctd":
        steps = [
            {"op": "command", "cmd": "DISPLAY VERSION"},
            {"op": "scan"},
        ]
        max_d = 60.0
    elif device == "timer":
        seconds = 30.0
        if method and method.replace(".", "", 1).isdigit():
            seconds = float(method)
        steps = [{"op": "delay_s", "value": seconds}]
        max_d = max(seconds + 5.0, 60.0)
        label = label or _format_delay_label(seconds)
    else:
        raise ValueError(f"未知设备类型: {device}")

    return Stage(
        id=stage_id,
        label=label or stage_id,
        device=device,
        steps=steps,
        tags=list(tags or []),
        complete_when=default_complete_when_for(device),
        max_duration_s=max_d,
        delay_after_s=0.0 if device == "timer" else (1.0 if device != "analyzer" else 2.0),
    )


def make_delay_stage(
    *,
    stage_id: str,
    seconds: float = 30.0,
    label: str = "",
    tags: list[str] | None = None,
) -> Stage:
    return make_stage(
        stage_id=stage_id,
        device="timer",
        label=label or _format_delay_label(seconds),
        method=str(seconds),
        tags=tags or ["delay"],
    )


def _format_delay_label(seconds: float) -> str:
    s = float(seconds)
    if s >= 60 and abs(s % 60) < 1e-6:
        m = int(round(s / 60))
        return f"Delay {m} min"
    if s == int(s):
        return f"Delay {int(s)} s"
    return f"Delay {s:g} s"

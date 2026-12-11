from __future__ import annotations

"""Classify link/offline failures for mission reconnect waits."""

import re
from typing import Optional

from app.core.models import ConnState, DeviceId, DeviceStatus

_LINK_ERR = re.compile(
    r"(未连接|串口已关闭|serial not open|无回显|设置地址|读状态失败|DeviceIsOpen"
    r"|连接失败|心跳无响应|心跳通讯|relay .+ failed|motor .+ failed"
    r"|ctd .+ failed|OFFLINE|offline|busy.*closed|总线|CRC)",
    re.IGNORECASE,
)

_LINK_OK = frozenset({ConnState.ONLINE, ConnState.BUSY, ConnState.DEGRADED})
_LINK_BAD = frozenset(
    {
        ConnState.DISCONNECTED,
        ConnState.OFFLINE,
        ConnState.ERROR,
        ConnState.CONNECTING,
    }
)


def is_link_ok(status: DeviceStatus | None) -> bool:
    if status is None:
        return False
    return status.conn in _LINK_OK


def looks_like_link_failure(
    err: str,
    *,
    status: Optional[DeviceStatus] = None,
) -> bool:
    """True when failure is likely caused by drop / missing link (retryable)."""
    if status is not None and status.conn in _LINK_BAD:
        return True
    msg = (err or "").strip()
    if not msg:
        return status is not None and not is_link_ok(status)
    # Config / authorship errors — never wait forever
    hard = (
        "缺少",
        "非法",
        "不支持的",
        "unknown ",
        "必须",
        "无法解析",
        "脚本不存在",
        "wait_end timeout",
    )
    low = msg.lower()
    if any(h.lower() in low for h in hard):
        return False
    if _LINK_ERR.search(msg):
        return True
    # Soft: if device already looking bad, treat as link
    return status is not None and status.conn in _LINK_BAD


def device_id_of(name: str | DeviceId | None) -> Optional[DeviceId]:
    if name is None:
        return None
    if isinstance(name, DeviceId):
        return name
    s = str(name).lower()
    if s == "cs100m":
        s = "analyzer"
    try:
        return DeviceId(s)
    except ValueError:
        return None

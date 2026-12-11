"""设备/连接/工作状态数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class DeviceId(str, Enum):
    ANALYZER = "analyzer"
    MOTOR = "motor"
    RELAY = "relay"
    CTD = "ctd"


class ConnState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    ONLINE = "online"
    DEGRADED = "degraded"
    OFFLINE = "offline"
    ERROR = "error"
    BUSY = "busy"


class WorkState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    FAULT = "fault"


@dataclass
class DeviceStatus:
    device_id: DeviceId
    conn: ConnState = ConnState.DISCONNECTED
    work: WorkState = WorkState.IDLE
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    last_ok_ts: float = 0.0
    last_check_ts: float = 0.0
    latency_ms: Optional[float] = None


@dataclass
class HealthConfig:
    interval_s: float = 5.0  # 全局健康轮询周期（秒）；电化学空闲时额外走 OCP 心跳
    timeout_s: float = 1.5
    fail_threshold: int = 2  # 连续失败后标为离线（电化学易掉线，略收紧）


@dataclass
class AppSettings:
    health: HealthConfig = field(default_factory=HealthConfig)
    script_root: str = "script"
    log_dir: str = "logs"
    data_dir: str = "data"
    simulate: bool = False
    language: str = "en_US"
    # Default ports (can be overridden in UI)
    relay_port: str = ""
    motor_port: str = ""
    ctd_port: str = ""
    ctd_baud: int = 115200
    motor_baud: int = 9600
    relay_baud: int = 9600
    motor_slave: int = 1
    relay_slave: int = 2
    analyzer_name: str = ""
    analyzer_prefer_com: bool = True

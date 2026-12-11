"""进程内事件总线（UI 与 worker 通信）。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


# 全局信号：状态、日志、设备数据、脚本进度
class EventBus(QObject):

    status_changed = Signal(str, object)  # device_id, DeviceStatus
    log_line = Signal(str, str, str, str)  # time, device, direction, summary
    device_data = Signal(str, object)  # device_id, payload
    script_progress = Signal(str, int, int, str)  # name, step, total, msg


bus = EventBus()

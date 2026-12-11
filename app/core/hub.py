"""Device driver management and health polling (I/O not on GUI thread)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Dict, Iterable, Optional

from PySide6.QtCore import QObject, QTimer

from app.core.bus import bus
from app.core.device_io import PRIORITY_HEALTH
from app.core.device_log import log_health
from app.core.models import AppSettings, ConnState, DeviceId, DeviceStatus, WorkState
from app.drivers.analyzer import AnalyzerDriver
from app.drivers.base import BaseDriver
from app.drivers.ctd import CtdDriver
from app.drivers.motor import MotorDriver
from app.drivers.relay import RelayDriver

if TYPE_CHECKING:
    from app.core.device_io import DeviceIoService

log = logging.getLogger("decor.health")


# 持有各驱动并调度周期性健康检查
class DeviceHub(QObject):

    def __init__(
        self,
        settings: AppSettings,
        parent: QObject | None = None,
        *,
        io: Optional["DeviceIoService"] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._io = io
        sim = settings.simulate
        self.drivers: Dict[DeviceId, BaseDriver] = {
            DeviceId.ANALYZER: AnalyzerDriver(sim),
            DeviceId.MOTOR: MotorDriver(sim),
            DeviceId.RELAY: RelayDriver(sim),
            DeviceId.CTD: CtdDriver(sim),
        }
        self._timer = QTimer(self)
        self._timer.setInterval(int(settings.health.interval_s * 1000))
        self._timer.timeout.connect(self.poll_once)
        self._inflight: set[str] = set()
        self._disc_emit_cycle = 0

    def set_io(self, io: "DeviceIoService") -> None:
        self._io = io

    # 启动健康轮询
    def start_polling(self) -> None:
        self._timer.start()
        self.poll_once()

    def stop_polling(self) -> None:
        self._timer.stop()

    def set_simulate(self, enabled: bool) -> None:
        self.settings.simulate = enabled
        for d in self.drivers.values():
            d.set_simulate(enabled)

    def get(self, device_id: DeviceId) -> BaseDriver:
        return self.drivers[device_id]

    def status_map(self) -> dict[str, DeviceStatus]:
        return {k.value: v.status for k, v in self.drivers.items()}

    def is_link_ok(self, device_id: DeviceId) -> bool:
        st = self.drivers[device_id].status.conn
        return st in (ConnState.ONLINE, ConnState.BUSY, ConnState.DEGRADED)

    # 安全门控：所需设备在线且未在连接中
    def readiness(
        self, kinds: Optional[Iterable[DeviceId | str]] = None
    ) -> tuple[bool, list[str]]:
        if kinds is None:
            check = list(self.drivers.keys())
        else:
            check = []
            for k in kinds:
                if isinstance(k, DeviceId):
                    check.append(k)
                else:
                    check.append(DeviceId(str(k)))
        bad: list[str] = []
        for did in check:
            drv = self.drivers[did]
            if getattr(drv, "is_connecting", False):
                bad.append(f"{did.value}:connecting")
                continue
            if drv.status.conn == ConnState.CONNECTING:
                bad.append(f"{did.value}:connecting")
                continue
            if not self.is_link_ok(did):
                bad.append(f"{did.value}:{drv.status.conn.value}")
        return (len(bad) == 0, bad)

    # 执行一轮健康轮询
    def poll_once(self) -> None:
        self._disc_emit_cycle += 1
        # 未联机状态约每 2 个健康周期刷新一次 UI，避免空闲刷屏
        emit_disc = self._disc_emit_cycle % 2 == 1
        for did, drv in self.drivers.items():
            key = did.value
            if key in self._inflight:
                continue
            if drv.status.conn in (ConnState.DISCONNECTED, ConnState.CONNECTING):
                if emit_disc:
                    bus.status_changed.emit(did.value, drv.status)
                continue
            if getattr(drv, "is_connecting", False):
                continue
            # 实验/运动关键任务进行中时不探测（避免 RS485 总线阻塞）
            if drv.status.work == WorkState.RUNNING or drv.status.conn == ConnState.BUSY:
                continue
            self._schedule_health(did, drv)

    def _schedule_health(self, did: DeviceId, drv: BaseDriver) -> None:
        key = did.value
        timeout = min(float(self.settings.health.timeout_s), 8.0)
        threshold = self.settings.health.fail_threshold
        self._inflight.add(key)
        coalesce = f"health:{key}"

        def work() -> DeviceStatus:
            return drv.health_check(timeout)

        def on_ok(st: object) -> None:
            self._inflight.discard(key)
            try:
                status = st if isinstance(st, DeviceStatus) else drv.status
                ok = status.conn in (
                    ConnState.ONLINE,
                    ConnState.BUSY,
                    ConnState.DEGRADED,
                )
                log_health(
                    did.value,
                    ok=ok,
                    latency_ms=status.latency_ms,
                    detail=status.message or "",
                )
                bus.status_changed.emit(did.value, status)
            except Exception:
                log.exception("health ok handler %s", did)

        def on_err(msg: str) -> None:
            self._inflight.discard(key)
            try:
                drv.apply_health_result(False, msg, 0, threshold)
                log_health(did.value, ok=False, latency_ms=None, detail=msg)
                bus.status_changed.emit(did.value, drv.status)
            except Exception:
                log.exception("health err handler %s", did)

        io = self._io
        if io is None:
            try:
                on_ok(work())
            except Exception as e:
                on_err(str(e))
            return

        submit = io.submit_analyzer if did == DeviceId.ANALYZER else io.submit_serial
        jid = submit(
            work,
            on_ok=on_ok,
            on_err=on_err,
            name=f"health.{key}",
            priority=PRIORITY_HEALTH,
            timeout_s=timeout + 2.0,
            coalesce_key=coalesce,
        )
        if not jid:
            self._inflight.discard(key)

    # 尽力同步断开所有设备（急停优先走 DeviceIoService）
    def disconnect_all(self) -> None:
        for drv in self.drivers.values():
            try:
                drv.disconnect()
                bus.status_changed.emit(drv.device_id.value, drv.status)
            except Exception as e:
                log.warning("disconnect %s: %s", drv.device_id, e)

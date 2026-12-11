"""电机与继电器共用 RS485/Modbus RTU 串口（不同从站地址）。"""

from __future__ import annotations

import logging
import threading
from typing import Optional

from app.drivers.serial_port import SerialSession

log = logging.getLogger("decor.rs485")

# 允许共用同一物理适配器的驱动
SHAREABLE_OWNERS = frozenset({"motor", "relay"})


def normalize_port(port: str) -> str:
    return (port or "").strip().upper()


# 单一 OS 串口句柄；Modbus 从站经 io_lock 串行访问
class SharedRs485Bus:

    def __init__(self, port: str, baud: int) -> None:
        self.port = port
        self.baud = int(baud)
        self.owners: set[str] = set()
        self.io_lock = threading.RLock()
        self.session = SerialSession(baud=self.baud, timeout=0.25)

    @property
    def is_open(self) -> bool:
        return self.session.is_open

    def open(self) -> None:
        with self.io_lock:
            self.session.open(self.port, self.baud)
            self.session.drain(0.04)

    def close(self) -> None:
        with self.io_lock:
            self.session.close()

    def exchange_modbus(
        self,
        frame: bytes,
        *,
        timeout: float = 0.35,
        settle: float = 0.015,
    ) -> bytes:
        with self.io_lock:
            return self.session.exchange_modbus(frame, timeout=timeout, settle=settle)


# 进程级注册表，键为规范化 COM 名
class SharedRs485Registry:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._buses: dict[str, SharedRs485Bus] = {}

    def acquire(self, owner: str, port: str, baud: int) -> SharedRs485Bus:
        owner = (owner or "").strip().lower()
        if owner not in SHAREABLE_OWNERS:
            raise ValueError(f"owner must be one of {sorted(SHAREABLE_OWNERS)}")
        key = normalize_port(port)
        if not key:
            raise ValueError("串口不能为空")
        baud = int(baud)
        with self._lock:
            existing = self._buses.get(key)
            if existing is not None:
                if existing.baud != baud:
                    raise RuntimeError(
                        f"{key} 已被 {', '.join(sorted(existing.owners))} "
                        f"以 {existing.baud} 波特率打开；共口时双方波特率必须一致 "
                        f"（当前请求 {baud}）"
                    )
                if owner in existing.owners:
                    return existing
                # 串口已打开，仅加入共用
                existing.owners.add(owner)
                log.info(
                    "RS485 join %s owner=%s peers=%s baud=%d",
                    key,
                    owner,
                    sorted(existing.owners),
                    existing.baud,
                )
                return existing

            bus = SharedRs485Bus(port.strip(), baud)
            bus.open()
            bus.owners.add(owner)
            self._buses[key] = bus
            log.info("RS485 open %s owner=%s baud=%d", key, owner, baud)
            return bus

    def release(self, owner: str, port: str) -> None:
        owner = (owner or "").strip().lower()
        key = normalize_port(port)
        if not key:
            return
        with self._lock:
            existing = self._buses.get(key)
            if existing is None:
                return
            existing.owners.discard(owner)
            if existing.owners:
                log.info(
                    "RS485 leave %s owner=%s remain=%s",
                    key,
                    owner,
                    sorted(existing.owners),
                )
                return
            try:
                existing.close()
            except Exception as e:
                log.warning("RS485 close %s: %s", key, e)
            del self._buses[key]
            log.info("RS485 close %s (last owner %s)", key, owner)

    def peer_on_port(self, port: str, *, exclude_owner: str) -> Optional[SharedRs485Bus]:
        key = normalize_port(port)
        with self._lock:
            bus = self._buses.get(key)
            if bus is None:
                return None
            others = bus.owners - {(exclude_owner or "").lower()}
            return bus if others else None

    def find_owner_port(self, owner: str) -> Optional[str]:
        owner = (owner or "").strip().lower()
        with self._lock:
            for key, bus in self._buses.items():
                if owner in bus.owners:
                    return bus.port
        return None


# 电机/继电器驱动共用的单例
rs485_registry = SharedRs485Registry()

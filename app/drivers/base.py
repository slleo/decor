from __future__ import annotations

import logging
import math
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Optional

from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState

log = logging.getLogger("decor.driver")


class BaseDriver(ABC):
    device_id: DeviceId

    def __init__(self, simulate: bool = False) -> None:
        self.simulate = simulate
        self._lock = threading.RLock()
        self.status = DeviceStatus(device_id=self.device_id)
        self._fail_streak = 0


    @abstractmethod
    def connect(self, **kwargs: Any) -> None: ...


    @abstractmethod
    def disconnect(self) -> None: ...


    @abstractmethod
    def health_check(self, timeout_s: float = 1.5) -> DeviceStatus: ...

    def set_simulate(self, enabled: bool) -> None:
        self.simulate = enabled

    # Realistic per-device latency baselines for simulate mode (ms)
    _SIM_LATENCY_BASE = {
        "analyzer": 42.0,
        "motor":    18.0,
        "relay":    12.0,
        "ctd":      55.0,
    }

    def sim_latency(self) -> float:
        """Return a visually realistic fluctuating latency (ms) for simulate mode.

        Uses two overlapping sine waves with device-specific phase offsets so
        each device curve looks independent on the overview chart.
        """
        t = time.time()
        did = self.device_id.value if hasattr(self.device_id, "value") else str(self.device_id)
        base = self._SIM_LATENCY_BASE.get(did, 25.0)
        # Phase seed from device name so curves don't overlap
        seed = sum(ord(c) for c in did)
        slow = base * 0.35 * math.sin(t / 7.3  + seed)
        fast = base * 0.12 * math.sin(t / 1.8  + seed * 1.7)
        # Occasional spike: every ~20 s a brief latency bump
        spike = base * 0.5 * max(0.0, math.sin(t / 20.0 + seed * 0.5) - 0.75) * 4
        return max(2.0, base + slow + fast + spike)

    def _mark(
        self,
        conn: ConnState,
        message: str = "",
        work: Optional[WorkState] = None,
        latency_ms: Optional[float] = None,
        **detail: Any,
    ) -> DeviceStatus:
        now = time.time()
        self.status.conn = conn
        self.status.message = message
        if work is not None:
            self.status.work = work
        self.status.last_check_ts = now
        self.status.latency_ms = latency_ms
        if detail:
            self.status.detail.update(detail)
        if conn == ConnState.ONLINE:
            self.status.last_ok_ts = now
            self._fail_streak = 0
        elif conn in (ConnState.OFFLINE, ConnState.ERROR, ConnState.DEGRADED):
            self._fail_streak += 1
        return self.status

    def apply_health_result(
        self,
        ok: bool,
        message: str,
        latency_ms: Optional[float],
        fail_threshold: int = 3,
    ) -> DeviceStatus:
        if ok:
            return self._mark(ConnState.ONLINE, message, latency_ms=latency_ms)
        if self.status.conn == ConnState.DISCONNECTED:
            return self._mark(ConnState.DISCONNECTED, message, latency_ms=latency_ms)
        if self._fail_streak + 1 >= fail_threshold:
            return self._mark(ConnState.OFFLINE, message, latency_ms=latency_ms)
        return self._mark(ConnState.DEGRADED, message, latency_ms=latency_ms)
from __future__ import annotations
from app.i18n import tr
import logging
import time
from typing import Any
from app.core.bus import bus
from app.core.device_log import api_call
from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState
from app.drivers.base import BaseDriver
from app.drivers.modbus_crc import append_crc, verify_crc
from app.drivers.shared_rs485 import rs485_registry

log = logging.getLogger("decor.motor")
COUNTS_PER_REV = 32000
MAX_RPM = 30.0
REG_ADDR = 0x0BB8
REG_SPEED = 0x0BC1
REG_STOP = 0x07D1
REG_FWD = 0x07D4
REG_REV = 0x07D6

class _SerView:
    def __init__(self):
        self.port = ""
        self.is_open = False

class MotorDriver(BaseDriver):
    device_id = DeviceId.MOTOR
    _OWNER = "motor"

    def __init__(self, simulate: bool = False):
        super().__init__(simulate)
        self.ser = _SerView()
        self._bus = None
        self.slave = 1
        self.port_name = ""
        self.baud = 9600
        self.target_rpm = 0.0
        self.speed_param = 0
        self.last_counts = 0
        self.last_deg = 0.0
        self.direction = ""
        self._cmd_ts = 0.0
        self._sim_move_end_ts = 0.0

    @staticmethod
    def resolve_slave(addr, *, fallback: int = 1) -> int:
        try:
            n = int(addr)
        except (TypeError, ValueError):
            n = int(fallback)
        if n < 1 or n > 247:
            n = int(fallback) if 1 <= int(fallback) <= 247 else 1
        return n

    def connect(self, **kwargs: Any) -> None:
        port = str(kwargs.get("port", "") or "")
        baud = int(kwargs.get("baud", 9600))
        slave = self.resolve_slave(kwargs.get("slave", 1), fallback=1)
        with api_call("MOTOR", "connect", port=port, baud=baud, slave=slave) as call:
            with self._lock:
                self.slave = slave
                self.port_name = port
                self.baud = baud
                if self.simulate:
                    self.ser.port = port
                    self.ser.is_open = True
                    self._mark(ConnState.ONLINE, tr("drv.sim_connected"), work=WorkState.IDLE)
                    call.set_detail("simulate")
                    return
                self._detach_bus_unlocked()
                try:
                    shared = rs485_registry.acquire(self._OWNER, port, baud)
                except Exception:
                    self.port_name = ""
                    self._mark(ConnState.DISCONNECTED, tr("drv.connect_failed"), work=WorkState.IDLE)
                    raise
                self._bus = shared
                self.ser.port = shared.port
                self.ser.is_open = shared.is_open
                ok, ms, detail = self._exchange_set_address_unlocked(slave, timeout_s=0.45)
                if not ok:
                    self._detach_bus_unlocked()
                    self.port_name = ""
                    self._mark(ConnState.DISCONNECTED, detail or tr("drv.motor_no_resp"), work=WorkState.IDLE, latency_ms=ms)
                    raise RuntimeError(detail or "motor no response")
                peers = sorted(shared.owners - {self._OWNER})
                note = tr("drv.shared_port").format(peers=",".join(peers)) if peers else tr("drv.exclusive")
                self._mark(ConnState.ONLINE, tr("drv.motor_connected").format(port=port, baud=baud, slave=slave, note=note), work=WorkState.IDLE, latency_ms=ms)
                bus.log_line.emit(time.strftime("%H:%M:%S"), "Motor", "SYS", f"open {port} baud={baud} slave={slave} [{note}]")
                call.set_detail(f"open {port}@{baud} slave={slave} {note}")

    def disconnect(self) -> None:
        with self._lock:
            self._detach_bus_unlocked()
            self.port_name = ""
            self.direction = "stop" if self.direction else ""
            self._mark(ConnState.DISCONNECTED, tr("drv.disconnected"), work=WorkState.IDLE)

    def _detach_bus_unlocked(self) -> None:
        port = self.port_name or (self._bus.port if self._bus else "")
        self._bus = None
        self.ser.port = ""
        self.ser.is_open = False
        if port and not self.simulate:
            rs485_registry.release(self._OWNER, port)

    def snapshot(self):
        with self._lock:
            work = self.status.work
            direction = self.direction
            return {
                "rpm": float(self.target_rpm),
                "speed_param": int(self.speed_param),
                "direction": direction or "",
                "deg": float(self.last_deg),
                "counts": int(self.last_counts),
                "work": work.value if hasattr(work, "value") else str(work),
                "message": self.status.message or "",
                "slave": int(self.slave),
                "port": self.port_name or "",
                "baud": int(self.baud),
                "connected": self.status.conn in (ConnState.ONLINE, ConnState.BUSY, ConnState.DEGRADED),
            }

    def _write_u16(self, reg: int, value: int) -> bytes:
        payload = bytes([self.slave & 0xFF, 0x06, (reg >> 8) & 0xFF, reg & 0xFF, (value >> 8) & 0xFF, value & 0xFF])
        return append_crc(payload)

    def _write_u32(self, reg: int, value: int) -> bytes:
        payload = bytes([self.slave & 0xFF, 0x10, (reg >> 8) & 0xFF, reg & 0xFF, 0x00, 0x02, 0x04, (value >> 24) & 0xFF, (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF])
        return append_crc(payload)

    def _txrx(self, frame: bytes, expect: int = 8, timeout: float = 0.45, *, quiet: bool = False) -> bytes:
        if self._bus is None:
            return b""
        t0 = time.perf_counter()
        resp = self._bus.exchange_modbus(frame, timeout=timeout, settle=0.04)
        ms = (time.perf_counter() - t0) * 1000
        if not quiet:
            bus.log_line.emit(time.strftime("%H:%M:%S"), "Motor", "TX", frame.hex(" ").upper())
            if resp:
                bus.log_line.emit(time.strftime("%H:%M:%S"), "Motor", "RX", resp.hex(" ").upper())
        self.status.latency_ms = ms
        return resp

    def _exchange_set_address_unlocked(self, addr: int, *, timeout_s: float = 0.45, quiet: bool = False):
        addr = self.resolve_slave(addr, fallback=self.resolve_slave(self.slave, fallback=1))
        frame = self._write_u16(REG_ADDR, addr)
        t0 = time.perf_counter()
        try:
            resp = self._txrx(frame, timeout=max(0.15, float(timeout_s)), quiet=quiet)
        except Exception as e:
            ms = (time.perf_counter() - t0) * 1000
            return False, ms, f"addr_comm_fail: {e}"
        ms = self.status.latency_ms if self.status.latency_ms is not None else (time.perf_counter() - t0) * 1000
        ok = len(resp) >= 6 and (verify_crc(resp) or resp[:6] == frame[:6])
        if not ok:
            return False, ms, tr("drv.no_echo")
        self.slave = addr
        return True, ms, f"Address confirmed: {addr}"

    @staticmethod
    def rpm_to_param(rpm: float) -> int:
        rpm = max(0.1, min(MAX_RPM, float(rpm)))
        return max(1, int(round(30000.0 / (rpm * 16.0))))

    @staticmethod
    def degrees_to_counts(deg: float) -> int:
        return int(round(abs(deg) / 360.0 * COUNTS_PER_REV))

    def set_speed_rpm(self, rpm: float) -> bool:
        with self._lock:
            param = self.rpm_to_param(rpm)
            self.target_rpm = rpm
            self.speed_param = param
            self._cmd_ts = time.time()
            if self.simulate:
                self._mark(ConnState.ONLINE, tr("drv.sim_speed").format(rpm=rpm, param=param))
                return True
            frame = self._write_u16(REG_SPEED, param)
            resp = self._txrx(frame)
            ok = len(resp) >= 6
            self._mark(ConnState.ONLINE if ok else ConnState.DEGRADED, tr("drv.speed_written").format(param=param))
            return ok

    def set_address(self, addr: int) -> bool:
        with api_call("MOTOR", "set_address", addr=int(addr)) as call:
            with self._lock:
                target = self.resolve_slave(addr, fallback=1)
                if self.simulate:
                    self.slave = target
                    call.set_detail("simulate")
                    return True
                if self._bus is None or not self._bus.is_open:
                    call.set_status("FAIL")
                    call.set_detail(tr("drv.serial_not_open"))
                    return False
                ok, ms, detail = self._exchange_set_address_unlocked(target, timeout_s=0.45)
                call.set_status("OK" if ok else "FAIL")
                call.set_detail(f"{detail} {ms:.0f}ms")
                return ok

    def move_counts(self, counts: int, forward: bool = True) -> bool:
        with self._lock:
            counts = max(0, min(10_000_000, int(counts)))
            self.last_counts = counts
            self.direction = "forward" if forward else "reverse"
            self._cmd_ts = time.time()
            if self.simulate:
                rpm = max(0.1, self.target_rpm or 2.0)
                counts_per_sec = rpm * COUNTS_PER_REV / 60.0
                move_time_s = float(counts) / counts_per_sec
                self._sim_move_end_ts = time.time() + move_time_s
                deg_moved = float(counts) / COUNTS_PER_REV * 360.0
                if forward:
                    self.last_deg += deg_moved
                else:
                    self.last_deg -= deg_moved
                self.last_deg = self.last_deg % 360.0
                self._mark(ConnState.BUSY, f"SIM: {counts} counts, {move_time_s:.2f}s, pos={self.last_deg:.1f}deg", work=WorkState.RUNNING)
                return True
            reg = REG_FWD if forward else REG_REV
            frame = self._write_u32(reg, counts)
            resp = self._txrx(frame, expect=8)
            ok = len(resp) >= 6
            if ok:
                deg_moved = float(counts) / COUNTS_PER_REV * 360.0
                self.last_deg = (self.last_deg + (deg_moved if forward else -deg_moved)) % 360.0
            self._mark(ConnState.ONLINE if ok else ConnState.DEGRADED, f"motor move {counts}", work=WorkState.RUNNING if ok else WorkState.FAULT)
            return ok

    def move_degrees(self, deg: float, forward: bool = True) -> bool:
        with api_call("MOTOR", "move_degrees", deg=deg, forward=int(forward)) as call:
            counts = self.degrees_to_counts(deg)
            ok = self.move_counts(counts, forward)
            call.set_status("OK" if ok else "FAIL")
            return ok

    def stop(self) -> bool:
        with api_call("MOTOR", "stop") as call:
            with self._lock:
                self.direction = "stop"
                self._cmd_ts = time.time()
                if self.simulate:
                    self._mark(ConnState.ONLINE, tr("drv.sim_stopped"), work=WorkState.IDLE)
                    call.set_detail("simulate")
                    return True
                frame = self._write_u16(REG_STOP, 1)
                resp = self._txrx(frame)
                ok = len(resp) >= 6
                self._mark(ConnState.ONLINE if ok else ConnState.DEGRADED, tr("drv.stopped"), work=WorkState.IDLE)
                call.set_status("OK" if ok else "FAIL")
                return ok

    def health_check(self, timeout_s: float = 1.5) -> DeviceStatus:
        with self._lock:
            if self.status.conn == ConnState.DISCONNECTED and not self.simulate:
                return self.status
            if self.simulate:
                if self.status.work == WorkState.RUNNING:
                    if self._sim_move_end_ts > 0 and time.time() >= self._sim_move_end_ts:
                        self._sim_move_end_ts = 0.0
                        return self._mark(ConnState.ONLINE, tr("drv.sim_stopped"), work=WorkState.IDLE, latency_ms=self.sim_latency())
                    return self._mark(ConnState.BUSY, tr("drv.sim_moving"), work=WorkState.RUNNING, latency_ms=self.sim_latency())
                return self._mark(ConnState.ONLINE, tr("drv.sim_idle_motor"), work=WorkState.IDLE, latency_ms=self.sim_latency())
            if self._bus is None or not self._bus.is_open:
                return self.apply_health_result(False, "serial closed", 0)
            if self.status.work == WorkState.RUNNING:
                return self._mark(ConnState.BUSY, tr("drv.motor_moving"), work=WorkState.RUNNING)
            target = self.resolve_slave(self.slave, fallback=1)
            probe_to = min(max(0.15, timeout_s), 0.35)
            try:
                ok, ms, detail = self._exchange_set_address_unlocked(target, timeout_s=probe_to, quiet=True)
                if not ok:
                    return self.apply_health_result(False, detail or tr("drv.no_echo"), ms)
                return self._mark(ConnState.ONLINE, tr("drv.motor_addr_set").format(target=target), work=WorkState.IDLE, latency_ms=ms)
            except Exception as e:
                log.warning("motor health: %s", e)
                return self.apply_health_result(False, str(e), 0)

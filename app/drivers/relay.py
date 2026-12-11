from __future__ import annotations
from app.i18n import tr

import logging
import time
from typing import Any, Optional

from app.core.bus import bus
from app.core.device_log import api_call
from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState
from app.drivers.base import BaseDriver
from app.drivers.modbus_crc import append_crc, verify_crc
from app.drivers.shared_rs485 import normalize_port, rs485_registry

log = logging.getLogger("decor.relay")

# 指令码 —《32路 RS485 继电器指令》
CMD_OPEN = 0x01
CMD_CLOSE = 0x02
CMD_LATCH = 0x03
CMD_INTERLOCK = 0x04
CMD_JOG = 0x05
CMD_DELAY = 0x06
CMD_ALL_OPEN = 0x07
CMD_ALL_CLOSE = 0x08

_STATUS_CHUNK = 8
_CTRL_TIMEOUT_S = 0.28
_READ_TIMEOUT_S = 0.35


class _SerView:
    # 最小串口视图，供占用检测 / is_open 使用

    def __init__(self) -> None:
        self.port = ""
        self.is_open = False


# 32 路 RS485 继电器：0x06 控制 / 0x03 读状态 + CRC16；可与电机共口
class RelayDriver(BaseDriver):

    device_id = DeviceId.RELAY
    _OWNER = "relay"

    def __init__(self, simulate: bool = False) -> None:
        super().__init__(simulate)
        self.ser = _SerView()
        self._bus = None
        self.slave = 2  # 默认与电机(1)区分，便于共总线
        self.port_name = ""
        self.baud = 9600
        self.channel_state = [0] * 32

    # 打开 RS485 总线
    def connect(self, **kwargs: Any) -> None:
        port = str(kwargs.get("port") or "")
        baud = int(kwargs.get("baud", 9600))
        slave = int(kwargs.get("slave", self.slave))
        with api_call("RELAY", "connect", port=port, baud=baud, slave=slave) as call:
            with self._lock:
                self.channel_state = [0] * 32
                self.slave = slave
                self.baud = baud
                self.port_name = port
                if self.simulate:
                    self.ser.port = port
                    self.ser.is_open = True
                    self._publish_on_count()
                    self._mark(
                        ConnState.ONLINE,
                        tr("drv.relay_sim_connected"),
                        work=WorkState.IDLE,
                        on_count=0,
                    )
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
                # 握手：读 CH1 确认从站应答（避免假在线）；须用无锁版本防重入死锁
                try:
                    probe = self._read_channel_unlocked(1)
                except Exception as e:
                    probe = None
                    log.debug("relay connect probe: %s", e)
                if probe is None and not self.simulate:
                    self._detach_bus_unlocked()
                    self.port_name = ""
                    self._mark(ConnState.DISCONNECTED, tr("drv.no_response"), work=WorkState.IDLE)
                    raise RuntimeError(
                        f"Relay no-response: {port}@{baud} addr={slave} (check COM/baud/slave)"
                    )
                peers = sorted(shared.owners - {self._OWNER})
                note = tr("drv.shared_port").format(peers=",".join(peers)) if peers else tr("drv.exclusive")
                self._publish_on_count()
                self._mark(
                    ConnState.ONLINE,
                    tr("drv.relay_connected").format(port=port, baud=baud, slave=slave, note=note),
                    work=WorkState.IDLE,
                    on_count=0,
                )
                bus.log_line.emit(
                    time.strftime("%H:%M:%S"),
                    "Relay",
                    "SYS",
                    f"open {port} baud={baud} slave={slave} [{note}]",
                )
                call.set_detail(f"open {port}@{baud} slave={slave} {note}")

    # 释放 RS485
    def disconnect(self) -> None:
        with self._lock:
            self._detach_bus_unlocked()
            self.channel_state = [0] * 32
            self.port_name = ""
            self.status.detail.pop("on_count", None)
            self._mark(ConnState.DISCONNECTED, tr("drv.disconnected"), work=WorkState.IDLE)

    def _detach_bus_unlocked(self) -> None:
        port = self.port_name or (self._bus.port if self._bus else "")
        self._bus = None
        self.ser.port = ""
        self.ser.is_open = False
        if port and not self.simulate:
            rs485_registry.release(self._OWNER, port)

    def _frame_ctrl(self, channel: int, cmd: int, delay: int = 0) -> bytes:
        payload = bytes(
            [
                self.slave & 0xFF,
                0x06,
                (channel >> 8) & 0xFF,
                channel & 0xFF,
                cmd & 0xFF,
                delay & 0xFF,
            ]
        )
        return append_crc(payload)

    def _txrx(self, frame: bytes, *, timeout: float = _CTRL_TIMEOUT_S) -> bytes:
        if self._bus is None:
            return b""
        t0 = time.perf_counter()
        resp = self._bus.exchange_modbus(frame, timeout=timeout, settle=0.012)
        ms = (time.perf_counter() - t0) * 1000
        bus.log_line.emit(time.strftime("%H:%M:%S"), "Relay", "TX", frame.hex(" ").upper())
        if resp:
            bus.log_line.emit(time.strftime("%H:%M:%S"), "Relay", "RX", resp.hex(" ").upper())
        self.status.latency_ms = ms
        return resp

    @staticmethod
    def _is_on_register(value: int) -> int:
        return 1 if value == 0x0001 else 0

    # 单路/全路继电器控制
    def control(self, channel: int, cmd: int, delay: int = 0) -> bool:
        with api_call("RELAY", "control", channel=channel, cmd=cmd, delay=delay) as call:
            ok = self._control_impl(channel, cmd, delay)
            call.set_status("OK" if ok else "FAIL")
            call.set_detail("echo ok" if ok else "no/invalid echo")
            return ok

    def _control_impl(self, channel: int, cmd: int, delay: int = 0) -> bool:
        with self._lock:
            if channel < 0 or channel > 32:
                raise ValueError("channel 0=all special, 1..32")
            if self.simulate:
                if cmd == CMD_ALL_OPEN:
                    self.channel_state = [1] * 32
                elif cmd == CMD_ALL_CLOSE:
                    self.channel_state = [0] * 32
                elif channel >= 1:
                    if cmd == CMD_OPEN:
                        self.channel_state[channel - 1] = 1
                    elif cmd == CMD_CLOSE:
                        self.channel_state[channel - 1] = 0
                on_n = self._publish_on_count()
                self._mark(
                    ConnState.ONLINE,
                    tr("drv.relay_sim_on").format(n=on_n),
                    work=WorkState.IDLE,
                    on_count=on_n,
                )
                return True

            if cmd in (CMD_ALL_OPEN, CMD_ALL_CLOSE):
                frame = self._frame_ctrl(0, cmd, 0)
            else:
                frame = self._frame_ctrl(channel, cmd, delay)
            resp = self._txrx(frame, timeout=_CTRL_TIMEOUT_S)
            ok = len(resp) >= 8 and (resp == frame or (verify_crc(resp) and resp[:6] == frame[:6]))
            if ok and 1 <= channel <= 32:
                if cmd == CMD_OPEN:
                    self.channel_state[channel - 1] = 1
                elif cmd == CMD_CLOSE:
                    self.channel_state[channel - 1] = 0
            elif ok and cmd == CMD_ALL_OPEN:
                self.channel_state = [1] * 32
            elif ok and cmd == CMD_ALL_CLOSE:
                self.channel_state = [0] * 32
            if not ok:
                self._mark(ConnState.DEGRADED, tr("drv.relay_ctrl_no_echo"))
            else:
                on_n = self._publish_on_count()
                self._mark(
                    ConnState.ONLINE,
                    tr("drv.relay_online").format(n=on_n),
                    work=WorkState.IDLE,
                    on_count=on_n,
                )
            return ok

    def read_channel(self, channel: int) -> Optional[int]:
        with self._lock:
            return self._read_channel_unlocked(channel)

    def _read_channel_unlocked(self, channel: int) -> Optional[int]:
        if self.simulate:
            return self.channel_state[channel - 1]
        if channel < 1 or channel > 32:
            return None
        payload = bytes(
            [
                self.slave & 0xFF,
                0x03,
                (channel >> 8) & 0xFF,
                channel & 0xFF,
                0x00,
                0x01,
            ]
        )
        frame = append_crc(payload)
        resp = self._txrx(frame, timeout=_READ_TIMEOUT_S)
        parsed = self._parse_status_response(resp, expect_regs=1)
        if parsed is None:
            return None
        on = parsed[0]
        self.channel_state[channel - 1] = on
        return on

    def _parse_status_response(self, resp: bytes, *, expect_regs: int) -> Optional[list[int]]:
        if len(resp) < 5 or resp[1] != 0x03:
            return None
        if not verify_crc(resp):
            return None
        n = resp[2]
        if n != expect_regs * 2 or len(resp) < 3 + n + 2:
            return None
        data = resp[3 : 3 + n]
        out: list[int] = []
        for i in range(expect_regs):
            v = (data[i * 2] << 8) | data[i * 2 + 1]
            out.append(self._is_on_register(v))
        return out

    def refresh_status(self, count: int = 32) -> list[int]:
        with self._lock:
            count = max(1, min(32, count))
            if self.simulate:
                self._publish_on_count()
                return list(self.channel_state)
            new_state = [0] * 32
            any_ok = False
            for start in range(0, count, _STATUS_CHUNK):
                nreg = min(_STATUS_CHUNK, count - start)
                addr = start + 1
                payload = bytes(
                    [
                        self.slave & 0xFF,
                        0x03,
                        (addr >> 8) & 0xFF,
                        addr & 0xFF,
                        (nreg >> 8) & 0xFF,
                        nreg & 0xFF,
                    ]
                )
                frame = append_crc(payload)
                resp = self._txrx(frame, timeout=_READ_TIMEOUT_S)
                parsed = self._parse_status_response(resp, expect_regs=nreg)
                if parsed is None:
                    log.warning(
                        "relay status chunk CH%d..%d failed (len=%d)",
                        addr,
                        addr + nreg - 1,
                        len(resp),
                    )
                    continue
                any_ok = True
                for i, on in enumerate(parsed):
                    new_state[start + i] = on
            if any_ok:
                self.channel_state = new_state
            self._publish_on_count()
            return list(self.channel_state)

    def _publish_on_count(self) -> int:
        on_n = sum(1 for x in self.channel_state if x)
        self.status.detail["on_count"] = on_n
        return on_n

    # 心跳：读通道状态
    def health_check(self, timeout_s: float = 1.5) -> DeviceStatus:
        with self._lock:
            if self.status.conn == ConnState.DISCONNECTED and not self.simulate:
                return self.status
            if self.simulate:
                on_n = self._publish_on_count()
                return self._mark(
                    ConnState.ONLINE,
                    tr("drv.relay_sim_online").format(n=on_n),
                    work=WorkState.IDLE,
                    latency_ms=self.sim_latency(),
                    on_count=on_n,
                )
            if self._bus is None or not self._bus.is_open:
                return self.apply_health_result(False, tr("drv.serial_closed"), 0)
            probe_to = min(max(0.20, timeout_s * 0.4), 0.50)
            try:
                t0 = time.perf_counter()
                # 每隔几次全量刷新，保证 ON 计数准确
                self._health_ticks = getattr(self, "_health_ticks", 0) + 1
                if self._health_ticks == 1 or self._health_ticks % 3 == 0:
                    # 嵌套 RLock：refresh_status 也会加锁
                    self.refresh_status(32)
                else:
                    payload = bytes(
                        [
                            self.slave & 0xFF,
                            0x03,
                            0x00,
                            0x01,
                            0x00,
                            0x01,
                        ]
                    )
                    frame = append_crc(payload)
                    resp = self._bus.exchange_modbus(
                        frame, timeout=probe_to, settle=0.01
                    )
                    parsed = self._parse_status_response(resp, expect_regs=1)
                    if parsed is None:
                        ms = (time.perf_counter() - t0) * 1000
                        return self.apply_health_result(False, tr("drv.relay_read_fail"), ms)
                    self.channel_state[0] = parsed[0]
                ms = (time.perf_counter() - t0) * 1000
                on_n = self._publish_on_count()
                return self._mark(
                    ConnState.ONLINE,
                    tr("drv.relay_online").format(n=on_n),
                    work=WorkState.IDLE,
                    latency_ms=ms,
                    on_count=on_n,
                )
            except Exception as e:
                log.warning("relay health: %s", e)
                return self.apply_health_result(False, str(e), 0)

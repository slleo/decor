from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

import serial
from serial.tools import list_ports


@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str = ""
    hwid: str = ""
    vid: Optional[int] = None
    pid: Optional[int] = None
    manufacturer: str = ""

    @property
    def is_motherboard(self) -> bool:
        h = (self.hwid or "").upper()
        d = self.description or ""
        return "PNP0501" in h or "标准串行" in d or "通讯端口" in d or "通信端口" in d

    @property
    def is_usb(self) -> bool:
        if self.vid is not None:
            return True
        return "USB" in (self.hwid or "").upper() or "USB" in (self.description or "").upper()

    @property
    def label(self) -> str:
        # 下拉框显示：COM3 · USB Serial Port · FTDI
        desc = (self.description or "").strip()
        desc = re.sub(r"\s*\(COM\d+\)\s*$", "", desc, flags=re.I).strip()
        bits = [self.device]
        if desc and desc.upper() != self.device.upper():
            bits.append(desc)
        if self.manufacturer:
            bits.append(self.manufacturer)
        elif self.vid is not None:
            bits.append(f"VID:{self.vid:04X}")
        return " · ".join(bits)


def list_port_infos() -> list[PortInfo]:
    rows: list[PortInfo] = []
    for p in list_ports.comports():
        rows.append(
            PortInfo(
                device=p.device,
                description=(p.description or "").strip(),
                hwid=(p.hwid or "").strip(),
                vid=p.vid,
                pid=p.pid,
                manufacturer=(p.manufacturer or "").strip(),
            )
        )

    def _key(info: PortInfo) -> tuple:
        tier = 0 if info.is_usb and not info.is_motherboard else (2 if info.is_motherboard else 1)
        m = re.match(r"COM(\d+)$", info.device, re.I)
        n = int(m.group(1)) if m else 9999
        return (tier, n, info.device)

    return sorted(rows, key=_key)


def list_serial_ports() -> list[str]:
    # 仅设备名（USB 口优先）
    return [p.device for p in list_port_infos()]


def describe_serial_ports() -> str:
    rows = []
    for p in list_port_infos():
        note = ""
        if p.is_motherboard:
            note = " · 主板原生串口，不是 CS100M"
        elif p.vid == 0x0403:
            note = " · FTDI USB 转串口（常见于电机/继电器适配器；不一定是 CS100M）"
        elif p.vid == 0x1A86:
            note = " · CH340 USB 转串口（常见于继电器板）"
        elif p.is_usb:
            note = f" · USB VID:{p.vid:04X}" if p.vid is not None else " · USB 串口"
        rows.append(f"{p.device}: {p.description or '未知'}{note}")
    return "\n".join(rows) if rows else "（未发现串口）"


# 串口会话；调用方应通过锁串行访问
class SerialSession:

    def __init__(
        self,
        port: str = "",
        baud: int = 9600,
        timeout: float = 1.0,
        bytesize: int = serial.EIGHTBITS,
        parity: str = serial.PARITY_NONE,
        stopbits: float = serial.STOPBITS_ONE,
    ) -> None:
        self.port = port
        self.baud = baud
        self.timeout = timeout
        self.bytesize = bytesize
        self.parity = parity
        self.stopbits = stopbits
        self._ser: Optional[serial.Serial] = None

    @property
    def is_open(self) -> bool:
        return bool(self._ser and self._ser.is_open)

    def open(self, port: Optional[str] = None, baud: Optional[int] = None) -> None:
        if port:
            self.port = port
        if baud is not None:
            self.baud = baud
        self.close()
        self._ser = serial.Serial(
            port=self.port,
            baudrate=self.baud,
            bytesize=self.bytesize,
            parity=self.parity,
            stopbits=self.stopbits,
            timeout=self.timeout,
            write_timeout=self.timeout,
        )

    def close(self) -> None:
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def write(self, data: bytes) -> None:
        if not self.is_open:
            raise RuntimeError("serial not open")
        assert self._ser is not None
        self._ser.reset_input_buffer()
        self._ser.write(data)
        self._ser.flush()

    def read(self, size: int = 256) -> bytes:
        if not self.is_open:
            raise RuntimeError("serial not open")
        assert self._ser is not None
        return self._ser.read(size)

    def read_until(self, expected: bytes = b"\n", timeout: Optional[float] = None) -> bytes:
        if not self.is_open:
            raise RuntimeError("serial not open")
        assert self._ser is not None
        old = self._ser.timeout
        if timeout is not None:
            self._ser.timeout = timeout
        try:
            return self._ser.read_until(expected)
        finally:
            self._ser.timeout = old

    def exchange(self, data: bytes, expect_len: int, settle: float = 0.02) -> bytes:
        self.write(data)
        if settle:
            time.sleep(settle)
        return self.read(expect_len)

    def drain(self, wait_s: float = 0.03) -> None:
        # 清空残留 RX，避免下一帧被噪声污染
        if not self.is_open:
            return
        assert self._ser is not None
        time.sleep(wait_s)
        try:
            self._ser.reset_input_buffer()
        except Exception:
            pass

    def exchange_modbus(
        self,
        request: bytes,
        *,
        timeout: float = 0.35,
        settle: float = 0.015,
        inter_byte_s: float = 0.04,
    ) -> bytes:
        # Modbus RTU 往返：CRC 校验完整即返回，避免固定长度空等
        if not self.is_open:
            raise RuntimeError("serial not open")
        assert self._ser is not None
        from app.drivers.modbus_crc import verify_crc

        self._ser.reset_input_buffer()
        self._ser.write(request)
        self._ser.flush()
        if settle:
            time.sleep(settle)

        buf = bytearray()
        deadline = time.perf_counter() + max(0.05, timeout)
        last_rx = time.perf_counter()
        old_to = self._ser.timeout
        self._ser.timeout = 0.02
        try:
            while time.perf_counter() < deadline:
                n = self._ser.in_waiting
                if n:
                    buf.extend(self._ser.read(n))
                    last_rx = time.perf_counter()
                    frame = _complete_modbus_frame(buf, verify_crc)
                    if frame is not None:
                        return frame
                elif buf and (time.perf_counter() - last_rx) >= inter_byte_s:
                    frame = _complete_modbus_frame(buf, verify_crc)
                    return frame if frame is not None else bytes(buf)
                else:
                    time.sleep(0.003)
        finally:
            self._ser.timeout = old_to
        return bytes(buf)


def _complete_modbus_frame(buf: bytearray, verify_crc) -> Optional[bytes]:

    if len(buf) < 5:
        return None
    fc = buf[1]
    if fc & 0x80:
        frame = bytes(buf[:5])
        return frame if verify_crc(frame) else None
    if fc == 0x03:
        need = 3 + int(buf[2]) + 2
        if len(buf) < need:
            return None
        frame = bytes(buf[:need])
        return frame if verify_crc(frame) else None
    if fc == 0x06:
        if len(buf) < 8:
            return None
        frame = bytes(buf[:8])
        return frame if verify_crc(frame) else None
    if fc == 0x10:
        # 写多个寄存器应答通常为 8 字节
        if len(buf) < 8:
            return None
        frame = bytes(buf[:8])
        return frame if verify_crc(frame) else None
    return None
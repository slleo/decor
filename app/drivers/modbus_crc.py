from __future__ import annotations


# 标准 Modbus RTU CRC16（多项式 0xA001）
def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def append_crc(payload: bytes) -> bytes:
    crc = crc16_modbus(payload)
    return payload + bytes((crc & 0xFF, (crc >> 8) & 0xFF))


def verify_crc(frame: bytes) -> bool:
    if len(frame) < 3:
        return False
    body, lo, hi = frame[:-2], frame[-2], frame[-1]
    crc = crc16_modbus(body)
    return (crc & 0xFF) == lo and ((crc >> 8) & 0xFF) == hi

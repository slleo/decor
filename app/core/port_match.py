from __future__ import annotations
from app.i18n import tr

import logging
import re
import time
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QSettings

from app.core.models import DeviceId
from app.drivers.serial_port import PortInfo, SerialSession, list_port_infos

log = logging.getLogger("decor.port_match")

# Stable keys for QSettings
_KIND_KEYS = {
    DeviceId.ANALYZER: "analyzer",
    DeviceId.MOTOR: "motor",
    DeviceId.RELAY: "relay",
    DeviceId.CTD: "ctd",
}


@dataclass(frozen=True)
class PortMatch:
    kind: str
    device: str
    score: float
    reason: str
    baud: int = 9600


def port_fingerprint(info: PortInfo) -> str:
    """Stable-ish hardware id for remember/restore across COM renumbering."""
    if info.vid is not None and info.pid is not None:
        # Prefer VID/PID (+ serial from hwid when present)
        ser = ""
        m = re.search(r"SER=([A-Z0-9_\-]+)", info.hwid or "", re.I)
        if m:
            ser = m.group(1).upper()
        return f"VID:{info.vid:04X}:PID:{info.pid:04X}:{ser}"
    h = (info.hwid or "").strip()
    if h:
        return f"HWID:{h}"
    return f"DEV:{info.device.upper()}"


def _looks_ms_usbcdc(info: PortInfo) -> bool:
    d = f"{info.description} {info.manufacturer}".lower()
    return (
        "usb 串行" in d
        or "usb serial device" in d
        or ("microsoft" in d and "serial" in d)
        or "usbser" in (info.hwid or "").lower()
    )


def _looks_ch340(info: PortInfo) -> bool:
    return info.vid == 0x1A86 or "CH340" in (info.description or "").upper()


def _looks_ftdi(info: PortInfo) -> bool:
    return info.vid == 0x0403 or "FTDI" in f"{info.description} {info.manufacturer}".upper()


def _looks_silabs(info: PortInfo) -> bool:
    return info.vid == 0x10C4 or "CP210" in (info.description or "").upper()


class PortMatcher:
    """
    Rank and assign COM ports to the four instruments.

    Strategy (highest first):
      1. Remembered fingerprint from last successful connect
      2. USB description / VID·PID heuristics
      3. Optional protocol probe to break ties (relay/motor/ctd)
      4. Never suggest motherboard COMs for field instruments
    """

    def __init__(self, settings: Optional[QSettings] = None) -> None:
        self._settings = settings or QSettings("SLLeo", "DeepSeaRamanECSystem")


    def remember(self, kind: str | DeviceId, port: str, info: Optional[PortInfo] = None) -> None:
        key = kind.value if isinstance(kind, DeviceId) else kind
        self._settings.setValue(f"ports/{key}/last_device", port)
        if info is None:
            infos = {p.device.upper(): p for p in list_port_infos()}
            info = infos.get(port.upper())
        if info is not None:
            self._settings.setValue(f"ports/{key}/fingerprint", port_fingerprint(info))
            self._settings.setValue(f"ports/{key}/label", info.label)

    def remembered_device(self, kind: str | DeviceId) -> str:
        key = kind.value if isinstance(kind, DeviceId) else kind
        val = str(self._settings.value(f"ports/{key}/last_device", "") or "")
        # migrate legacy cs100m → analyzer settings
        if not val and key == "analyzer":
            val = str(self._settings.value("ports/cs100m/last_device", "") or "")
        return val

    def remembered_fingerprint(self, kind: str | DeviceId) -> str:
        key = kind.value if isinstance(kind, DeviceId) else kind
        val = str(self._settings.value(f"ports/{key}/fingerprint", "") or "")
        if not val and key == "analyzer":
            val = str(self._settings.value("ports/cs100m/fingerprint", "") or "")
        return val


    def score(self, kind: str, info: PortInfo) -> tuple[float, str]:
        if info.is_motherboard:
            return -1000.0, "主板串口"

        score = 0.0
        reasons: list[str] = []
        fp = port_fingerprint(info)
        rem_fp = self.remembered_fingerprint(kind)
        rem_dev = self.remembered_device(kind).upper()

        if rem_fp and fp == rem_fp:
            score += 100
            reasons.append("匹配上次成功设备指纹")
        elif rem_dev and info.device.upper() == rem_dev:
            score += 70
            reasons.append("匹配上次成功 COM 名")

        if kind == "analyzer":
            if _looks_ms_usbcdc(info):
                score += 80
                reasons.append("Microsoft USB 串行设备（Analyzer/电化学常见）")
            if _looks_ftdi(info) or _looks_ch340(info):
                score -= 25
                reasons.append("FTDI/CH340 更像 RS485 适配器")
            if info.is_usb:
                score += 15
        elif kind == "relay":
            if _looks_ch340(info):
                score += 90
                reasons.append("CH340（继电器板常见）")
            elif _looks_ftdi(info) or "USB SERIAL PORT" in (info.description or "").upper():
                # 现场继电器多为 FTDI「USB Serial Port」
                score += 85
                reasons.append("USB Serial Port / FTDI（继电器适配器）")
            if _looks_ms_usbcdc(info):
                score -= 50
                reasons.append("Microsoft USB 串行更像 Analyzer")
            if info.is_usb:
                score += 10
        elif kind == "motor":
            if _looks_ftdi(info):
                score += 55
                reasons.append("FTDI（电机适配器可能）")
            elif _looks_ch340(info):
                score += 40
                reasons.append("CH340 可能为 RS485")
            if _looks_ms_usbcdc(info):
                score -= 40
                reasons.append("不像电机口")
            if info.is_usb:
                score += 10
        elif kind == "ctd":
            if _looks_silabs(info):
                score += 75
                reasons.append("CP210x（CTD 常见）")
            elif _looks_ftdi(info):
                score += 40
                reasons.append("FTDI 可能")
            elif _looks_ms_usbcdc(info):
                score += 20
                reasons.append("USB CDC 可能")
            if _looks_ch340(info):
                score -= 10
            if info.is_usb:
                score += 10

        return score, "；".join(reasons) if reasons else "通用 USB"

    def rank(self, kind: str, infos: Optional[list[PortInfo]] = None) -> list[tuple[PortInfo, float, str]]:
        infos = infos if infos is not None else list_port_infos()
        ranked = []
        for info in infos:
            s, why = self.score(kind, info)
            if s > -500:
                ranked.append((info, s, why))
        ranked.sort(key=lambda t: (-t[1], t[0].device))
        return ranked

    def assign_best(
        self,
        *,
        occupied: Optional[set[str]] = None,
        probe: bool = True,
    ) -> dict[str, PortMatch]:
        """
        Greedy unique assignment for analyzer / relay / motor / ctd.
        Higher-priority kinds pick first to reduce USB-CDC steal by RS485.
        """
        occupied = set(x.upper() for x in (occupied or set()))
        infos = list_port_infos()
        # Analyzer first (distinct CDC), then relay (CH340), motor (FTDI), CTD
        order = ("analyzer", "relay", "motor", "ctd")
        default_baud = {"analyzer": 0, "relay": 9600, "motor": 9600, "ctd": 115200}
        out: dict[str, PortMatch] = {}

        for kind in order:
            ranked = self.rank(kind, infos)
            chosen: Optional[PortMatch] = None
            # Try remembered / high-score without probe first
            for info, sc, why in ranked:
                if info.device.upper() in occupied:
                    continue
                if sc < 5:
                    continue
                # Optional probe for RS485/CTD when score not decisive
                need_probe = probe and kind in ("relay", "motor", "ctd") and sc < 90
                if need_probe:
                    if not self.probe(kind, info.device):
                        continue
                    why = (why + "；" if why else "") + "协议探测通过"
                    sc += 20
                chosen = PortMatch(kind, info.device, sc, why, default_baud[kind])
                break

            # Fallback: best remaining USB even if low score (no motherboard)
            if chosen is None:
                for info, sc, why in ranked:
                    if info.device.upper() in occupied or info.is_motherboard:
                        continue
                    if probe and kind in ("relay", "motor", "ctd"):
                        if not self.probe(kind, info.device):
                            continue
                        why = (why + "；" if why else "") + "协议探测通过"
                        sc += 15
                    if sc > -50:
                        chosen = PortMatch(kind, info.device, sc, why or "次优候选", default_baud[kind])
                        break

            if chosen is not None:
                out[kind] = chosen
                occupied.add(chosen.device.upper())

        return out

    def best_for(self, kind: str, occupied: Optional[set[str]] = None) -> Optional[PortMatch]:
        occupied = set(x.upper() for x in (occupied or set()))
        # Prefer full assign then pick
        all_m = self.assign_best(occupied=occupied, probe=False)
        return all_m.get(kind)


    def probe(self, kind: str, port: str) -> bool:
        try:
            if kind == "relay":
                return self._probe_relay(port)
            if kind == "motor":
                return self._probe_motor(port)
            if kind == "ctd":
                return self._probe_ctd(port)
            if kind == "analyzer":
                return self._probe_analyzer(port)
        except Exception as e:
            log.debug("probe %s %s: %s", kind, port, e)
        return False

    @staticmethod
    def _probe_relay(port: str) -> bool:
        from app.drivers.modbus_crc import append_crc, verify_crc

        ser = SerialSession(port=port, baud=9600, timeout=0.35)
        try:
            ser.open()
            # read 1 register at addr 1, slave 1
            frame = append_crc(bytes([0x01, 0x03, 0x00, 0x01, 0x00, 0x01]))
            resp = ser.exchange(frame, 16, settle=0.05)
            return len(resp) >= 7 and resp[1] == 0x03 and (verify_crc(resp) or len(resp) >= 7)
        finally:
            ser.close()

    @staticmethod
    def _probe_motor(port: str) -> bool:
        # 无查询接口：写「设置电机地址」REG_ADDR=1（默认从站）看回显
        from app.drivers.modbus_crc import append_crc, verify_crc
        from app.drivers.motor import REG_ADDR

        ser = SerialSession(port=port, baud=9600, timeout=0.35)
        try:
            ser.open()
            payload = bytes(
                [
                    0x01,
                    0x06,
                    (REG_ADDR >> 8) & 0xFF,
                    REG_ADDR & 0xFF,
                    0x00,
                    0x01,
                ]
            )
            frame = append_crc(payload)
            resp = ser.exchange(frame, 16, settle=0.05)
            return len(resp) >= 6 and (verify_crc(resp) or resp[:6] == frame[:6])
        finally:
            ser.close()

    @staticmethod
    def _probe_ctd(port: str) -> bool:
        ser = SerialSession(port=port, baud=115200, timeout=0.4)
        try:
            ser.open()
            ser.write(b"DISPLAY VERSION\r")
            time.sleep(0.3)
            raw = ser.read(256)
            text = raw.decode("ascii", errors="replace").lower()
            return bool(raw) and (
                "aml" in text or "version" in text or "xc" in text or len(raw) > 4
            )
        finally:
            ser.close()

    @staticmethod
    def _probe_analyzer(port: str) -> bool:
        # Avoid slow FindDeviceInCom here; name probe only.
        try:
            from win32com import client  # type: ignore

            from app.drivers.csstudio_reg import CSSTUDIO_CLSID, is_com_registered

            if not is_com_registered()[0]:
                return False
            com = client.Dispatch(CSSTUDIO_CLSID)
            try:
                ok = bool(com.FindDeviceByName(port))
                if ok:
                    try:
                        com.DeviceDisconnect()
                    except Exception:
                        pass
                return ok
            finally:
                try:
                    com.DeviceDisconnect()
                except Exception:
                    pass
        except Exception:
            return False


def fill_port_combo(
    combo,
    *,
    preferred: str = "",
    include_auto: bool = False,
    auto_label: str = "",
) -> None:
    """Populate a QComboBox with labeled ports; select preferred device if present."""
    from PySide6.QtWidgets import QComboBox

    assert isinstance(combo, QComboBox)
    prev = preferred or (combo.currentData() if combo.count() else "") or ""
    if not prev and combo.currentText():
        t = combo.currentText()
        if t and t != auto_label:
            prev = t.split("·", 1)[0].strip()

    combo.blockSignals(True)
    combo.clear()
    if include_auto:
        label = auto_label or tr("port.auto")
        combo.addItem(label, "")
    for info in list_port_infos():
        combo.addItem(info.label, info.device)

    if prev:
        idx = combo.findData(prev)
        if idx < 0:
            # editable combos may store bare COM
            idx = combo.findText(prev)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        elif combo.isEditable():
            combo.setEditText(prev)
        else:
            combo.setCurrentIndex(0 if include_auto else (0 if combo.count() else -1))
    else:
        combo.setCurrentIndex(0 if combo.count() else -1)
    combo.blockSignals(False)


def combo_selected_port(combo, auto_label: str = "") -> str:
    data = combo.currentData()
    if data:
        return str(data).strip()
    text = combo.currentText().strip()
    if not text or text == auto_label or text == tr("port.auto"):
        return ""
    return text.split("·", 1)[0].strip()
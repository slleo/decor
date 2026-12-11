from __future__ import annotations
from app.i18n import tr

import logging
import re
import time
import winreg
from dataclasses import dataclass
from typing import Any, Callable, Optional

from app.core.bus import bus
from app.core.device_log import log_api
from app.core.models import ConnState, DeviceId, DeviceStatus, WorkState
from app.drivers.base import BaseDriver
from app.drivers.csstudio_reg import (
    CSSTUDIO_CLSID,
    Cs100mComNotRegisteredError,
    is_com_error_not_registered,
    is_com_registered,
)
from app.drivers.serial_port import describe_serial_ports, list_port_infos, list_serial_ports

log = logging.getLogger("decor.analyzer")

CSLID = CSSTUDIO_CLSID


@dataclass(frozen=True)
class FindHit:
    """How a successful discovery opened the device (for fast re-open on UI thread)."""

    kind: str  # by_name | in_com | in_lan | any
    name: str = ""


def _system_com_ports(*, skip_motherboard: bool = False) -> list[str]:
    """COM names ordered USB-first (motherboard last)."""
    infos = list_port_infos()
    ports: list[str] = []
    for info in infos:
        if skip_motherboard and info.is_motherboard:
            continue
        if info.device not in ports:
            ports.append(info.device)
    # Merge any SERIALCOMM-only entries not seen by pyserial
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    _name, value, _t = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                v = str(value).strip().upper()
                if not v.startswith("COM"):
                    continue
                # Keep registry-only ports after USB list, before empty
                if v not in ports:
                    # Don't insert motherboard early
                    ports.append(v)
    except OSError:
        pass
    # Re-sort with PortInfo priority when possible
    info_map = {p.device.upper(): p for p in infos}

    def _key(dev: str) -> tuple:
        info = info_map.get(dev.upper())
        if info is None:
            m = re.match(r"COM(\d+)$", dev, re.I)
            return (1, int(m.group(1)) if m else 9999, dev)
        tier = 0 if info.is_usb and not info.is_motherboard else (2 if info.is_motherboard else 1)
        m = re.match(r"COM(\d+)$", dev, re.I)
        return (tier, int(m.group(1)) if m else 9999, dev)

    if skip_motherboard:
        ports = [p for p in ports if not (info_map.get(p.upper()) and info_map[p.upper()].is_motherboard)]
    return sorted(set(ports), key=_key)


def _looks_like_lan_target(raw: str) -> bool:
    s = (raw or "").strip()
    if not s:
        return False
    if ":" in s:
        return True
    return bool(re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", s))


def _resolve_port_info(raw: str):
    """Match a user/COM target to PortInfo when it is a local serial name."""
    if not raw or _looks_like_lan_target(raw):
        return None
    variants = {v.upper() for v in _name_variants(raw)}
    for info in list_port_infos():
        if info.device.upper() in variants:
            return info
    return None


def _name_variants(raw: str) -> list[str]:
    s = (raw or "").strip()
    if not s:
        return []
    # Dropdown may pass "COM3 · USB Serial Port · FTDI" — take first token
    if "·" in s:
        s = s.split("·", 1)[0].strip()
    if " " in s and re.match(r"COM\d+", s, re.I):
        s = s.split()[0].strip()
    out: list[str] = []
    for cand in (s, s.upper(), s.replace(" ", "")):
        if cand and cand not in out:
            out.append(cand)
    m = re.fullmatch(r"(?:COM)?(\d+)", s, re.I)
    if m:
        n = int(m.group(1))
        # Prefer COM{n} / \\.\COM{n}. Skip bare digit — some CSStudio builds
        # AV inside FindDeviceByName("1") after failed opens.
        for cand in (f"COM{n}", f"\\\\.\\COM{n}"):
            if cand not in out:
                out.append(cand)
    return out


class AnalyzerDriver(BaseDriver):
    device_id = DeviceId.ANALYZER

    def __init__(self, simulate: bool = False) -> None:
        super().__init__(simulate)
        self._com: Any = None
        self.serial_number = ""
        self.lib_version = ""
        self._method = ""
        self._sim_end_ts = 0.0  # simulation: when experiment completes
        self._connecting = False
        self._last_hit: Optional[FindHit] = None
        # ExpIsEnd can stay True briefly after DeviceStart (or if start fails).
        # Require seeing ExpIsEnd=False at least once before treating True as finished.
        self._exp_t0 = 0.0
        self._exp_seen_active = False
        self._exp_got_data = False
        self._exp_end_grace_s = 2.0

    @property
    def is_connecting(self) -> bool:
        return self._connecting

    def set_connecting(self, busy: bool) -> None:
        self._connecting = busy
        if busy:
            self._mark(ConnState.CONNECTING, tr("drv.az_searching"), work=WorkState.IDLE)

    def abort_connecting(self, message: str = tr("drv.az_cancel")) -> None:
        """Clear connecting flag without blocking the GUI thread.

        ``connect()`` may hold ``_lock`` for a long FindDevice; a blocking
        acquire here would freeze the UI (e.g. BusyMask close button).
        """
        self._connecting = False
        if self._lock.acquire(blocking=False):
            try:
                if self._com is None and self.status.conn != ConnState.ONLINE:
                    self._mark(ConnState.DISCONNECTED, message, work=WorkState.IDLE)
            finally:
                self._lock.release()
        else:
            # Worker still holds the lock — status will settle when connect returns
            log.debug("abort_connecting: lock busy, flag cleared only (%s)", message)

    def connect(self, **kwargs: Any) -> None:
        prefer_com = bool(kwargs.get("prefer_com", True))
        name = str(kwargs.get("name", "") or "").strip()
        t0 = time.perf_counter()
        try:
            self._connect_unlocked_body(**kwargs)
            log_api(
                "Analyzer",
                "connect",
                params={"name": name or "auto", "prefer_com": prefer_com},
                latency_ms=(time.perf_counter() - t0) * 1000,
                status="OK",
                detail=f"SN={self.serial_number}",
            )
        except Exception as e:
            log_api(
                "Analyzer",
                "connect",
                params={"name": name or "auto", "prefer_com": prefer_com},
                latency_ms=(time.perf_counter() - t0) * 1000,
                status="FAIL",
                detail=str(e),
            )
            raise

    def _connect_unlocked_body(self, **kwargs: Any) -> None:
        with self._lock:
            if self._connecting and not kwargs.get("_from_async"):
                raise RuntimeError(tr("drv.az_connecting"))
            prefer_com = bool(kwargs.get("prefer_com", True))
            name = str(kwargs.get("name", "") or "").strip()
            hit: Optional[FindHit] = kwargs.get("hit")
            pump_ui = bool(kwargs.get("pump_ui", False))
            if self.simulate:
                self.serial_number = "Analyzer-SIM"
                self.lib_version = "sim-0"
                self._mark(ConnState.ONLINE, tr("drv.az_sim_connected"), work=WorkState.IDLE, sn=self.serial_number)
                return
            try:
                from win32com import client  # type: ignore
            except ImportError as e:
                raise RuntimeError("需要安装 pywin32 才能控制 CS100M") from e

            registered, _ = is_com_registered(CSLID)
            if not registered:
                raise Cs100mComNotRegisteredError(
                    "未检测到已注册的 CSStudio6Lib.dll（COM 组件），请先完成注册后再搜索连接。"
                )

            # Preflight: motherboard COM + no USB → never touch CSStudio Find APIs
            if name and not _looks_like_lan_target(name) and hit is None:
                info = _resolve_port_info(name)
                if info is not None and info.is_motherboard:
                    usb = [p for p in list_port_infos() if p.is_usb and not p.is_motherboard]
                    if not usb:
                        raise RuntimeError(
                            self._not_found_message(
                                "",
                                [
                                    f"跳过 {info.device}：主板原生串口且无 USB 串口，"
                                    "不会调用 CSStudio 搜索（避免厂商库崩溃）"
                                ],
                            )
                        )

            # Drop previous session before creating a new COM object (avoids double-open crash)
            self._release_com_unlocked()

            try:
                self._com = client.Dispatch(CSLID)
            except Exception as e:
                if is_com_error_not_registered(e):
                    raise Cs100mComNotRegisteredError(
                        "CSStudio6Lib COM 创建失败（类未注册或位数不匹配），请注册与本软件相同位数的 DLL。"
                    ) from e
                raise RuntimeError(f"创建 CSStudio6Lib COM 对象失败：{e}") from e

            attempts: list[str] = []
            found: Optional[FindHit] = None
            if hit is not None:
                found = self._apply_hit(self._com, hit, attempts, pump_ui=pump_ui)
            else:
                found = self._find_device(
                    self._com,
                    name=name,
                    prefer_com=prefer_com,
                    attempts=attempts,
                    pump_ui=pump_ui,
                )
            if found is None:
                err = ""
                try:
                    err = str(self._com.GetLastError() or "").strip()
                except Exception:
                    pass
                self._release_com_unlocked()
                raise RuntimeError(self._not_found_message(err, attempts))

            self._last_hit = found
            try:
                self.serial_number = str(self._com.GetSerialNumber())
                self.lib_version = str(self._com.GetLibVersion())
            except Exception:
                pass
            self._mark(
                ConnState.ONLINE,
                tr("drv.az_connected").format(sn=self.serial_number),
                work=WorkState.IDLE,
                sn=self.serial_number,
                lib=self.lib_version,
            )
            bus.log_line.emit(
                time.strftime("%H:%M:%S"),
                "Analyzer",
                "SYS",
                f"connected SN={self.serial_number} via {found.kind} {found.name}".strip(),
            )

    @staticmethod
    def _not_found_message(err: str, attempts: list[str]) -> str:
        ports = describe_serial_ports()
        detail = "\n".join(f"  · {a}" for a in attempts[-12:])
        infos = list_port_infos()
        usb = [p for p in infos if p.is_usb and not p.is_motherboard]
        board = [p for p in infos if p.is_motherboard]
        ftdi = [p for p in usb if p.vid == 0x0403]
        diagnosis: list[str] = []
        if not infos:
            diagnosis.append("系统未发现任何串口。请检查 USB 线与驱动。")
        elif not usb and board:
            diagnosis.append(
                "当前只有主板「通讯端口」，说明 CS100M 插入后并没有枚举出新的 USB-COM。"
                "软件无法对主板 COM1 当作工作站通信。"
                "请依次检查：①工作站已上电；②使用数据线（非仅充电线）；"
                "③设备管理器「其他设备」是否有黄色感叹号（未装驱动）；"
                "④安装/打开科斯特 CS Studio 一次以装入厂商 USB 驱动后重新拔插；"
                "⑤若为网口机型，在下方地址填 IP:端口（如 192.168.0.7:1031）并选「优先 LAN」——"
                "厂商示例多数使用网口连接。"
            )
        elif ftdi and len(usb) == 1:
            diagnosis.append(
                f"{ftdi[0].device} 是 FTDI(0403) 通用 USB 转串口，常见于电机/继电器 RS485 适配器。"
                "厂商库在该口上未识别到 CS100M 协议应答——它很可能不是电化学工作站。"
                "插上 CS100M 后，设备管理器应再出现一个新的 COM；或改用网口填写 IP:端口。"
            )
        elif usb:
            diagnosis.append(
                "已尝试现有 USB 串口但 CSStudio6Lib 均返回失败。"
                "请确认 CS100M 已上电、数据线正确，并关闭 CS Studio/CSEngine；"
                "便携机若为网口机型，请在地址栏填 IP:端口 并选「优先 LAN」。"
            )
        diag_block = ("\n".join(f"· {d}" for d in diagnosis) + "\n\n") if diagnosis else ""
        return (
            "未找到 CS100M 设备。\n\n"
            f"{diag_block}"
            f"厂商库返回：{err or '（空）'}\n"
            f"尝试步骤：\n{detail or '  （无）'}\n\n"
            f"当前系统串口：\n{ports}\n\n"
            "排查建议：\n"
            "1) 拔插 CS100M 时打开设备管理器，应「新增」USB 串口；若只有 COM1（主板），说明 USB 未识别；\n"
            "2) 在「其他设备」找未知设备并安装科斯特 CS Studio / 厂商驱动后再试；\n"
            "3) 关闭 CS Studio、CSEngine 以及对同一口的其它占用；\n"
            "4) FTDI/CH340 口多为电机或继电器适配器，不要当成 CS100M；\n"
            "5) 网口机型：地址填 IP:端口（示例 192.168.0.7:1031），选「优先 LAN」。"
        )

    @staticmethod
    def discover(name: str = "", prefer_com: bool = True) -> FindHit:
        """
        Long-running search on a worker thread. Creates a temporary COM object,
        disconnects before return so the UI thread can open a fresh session.
        """
        if not is_com_registered(CSLID)[0]:
            raise Cs100mComNotRegisteredError(
                "未检测到已注册的 CSStudio6Lib.dll（COM 组件），请先完成注册后再搜索连接。"
            )
        try:
            import pythoncom  # type: ignore
            from win32com import client  # type: ignore
        except ImportError as e:
            raise RuntimeError("需要安装 pywin32 才能控制 CS100M") from e

        pythoncom.CoInitialize()
        com = None
        attempts: list[str] = []
        try:
            try:
                com = client.Dispatch(CSLID)
            except Exception as e:
                if is_com_error_not_registered(e):
                    raise Cs100mComNotRegisteredError(
                        "CSStudio6Lib COM 创建失败（类未注册或位数不匹配），请注册与本软件相同位数的 DLL。"
                    ) from e
                raise RuntimeError(f"创建 CSStudio6Lib COM 对象失败：{e}") from e

            hit = AnalyzerDriver._find_device(com, name=name.strip(), prefer_com=prefer_com, attempts=attempts)
            if hit is None:
                err = ""
                try:
                    err = str(com.GetLastError() or "").strip()
                except Exception:
                    pass
                raise RuntimeError(AnalyzerDriver._not_found_message(err, attempts))
            return hit
        finally:
            if com is not None:
                try:
                    com.DeviceDisconnect()
                except Exception:
                    pass
                com = None
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def _release_com_unlocked(self) -> None:
        if self._com is None:
            return
        com = self._com
        self._com = None  # drop ref first so a native AV cannot double-free later
        try:
            open_ok = False
            try:
                open_ok = bool(com.DeviceIsOpen())
            except Exception:
                open_ok = False
            if open_ok:
                try:
                    com.DeviceStop()
                except Exception:
                    pass
                try:
                    com.DeviceDisconnect()
                except Exception:
                    pass
        except Exception:
            pass

    @staticmethod
    def _pump_ui() -> None:
        try:
            from PySide6.QtCore import QEventLoop
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 50)
        except Exception:
            pass

    @staticmethod
    def _safe_disconnect(com: Any) -> None:
        """Disconnect only when the vendor session is actually open.

        Calling DeviceDisconnect after a failed FindDevice* has been observed to
        native-crash (access violation) inside CSStudio6Lib — that kills the
        whole process and cannot be caught in Python.
        """
        if com is None:
            return
        try:
            if not bool(com.DeviceIsOpen()):
                return
        except Exception:
            # Unknown state — skip Disconnect rather than risk AV
            return
        try:
            com.DeviceDisconnect()
        except Exception:
            pass

    @staticmethod
    def _accept_open(com: Any, label: str, attempts: list[str]) -> bool:
        open_ok = False
        try:
            open_ok = bool(com.DeviceIsOpen())
        except Exception as e:
            attempts.append(f"{label}: DeviceIsOpen 异常 {e}")
            open_ok = False
        if open_ok:
            attempts.append(f"{label}: 成功 (DeviceIsOpen)")
            return True
        try:
            sn = str(com.GetSerialNumber() or "")
            if sn:
                attempts.append(f"{label}: 成功 (SN={sn})")
                return True
        except Exception:
            pass
        attempts.append(f"{label}: 返回成功但设备未打开")
        AnalyzerDriver._safe_disconnect(com)
        return False

    @staticmethod
    def _try_call(
        com: Any,
        label: str,
        fn: Callable[[], Any],
        attempts: list[str],
        *,
        pump_ui: bool = False,
    ) -> bool:
        if pump_ui:
            AnalyzerDriver._pump_ui()
        try:
            ret = fn()
        except Exception as e:
            attempts.append(f"{label}: 异常 {e}")
            # Do not Disconnect here — failed Find often leaves COM unusable
            return False
        ok = bool(ret)
        attempts.append(f"{label}: {'True' if ok else 'False'}")
        if not ok:
            # False from FindDevice* means "not found"; Disconnect after this
            # has caused Windows access violations in CSStudio6Lib.
            return False
        return AnalyzerDriver._accept_open(com, label, attempts)

    @staticmethod
    def _hit_from_label(label: str) -> FindHit:
        if label.startswith("FindDeviceByName("):
            m = re.search(r"FindDeviceByName\((.+)\)", label)
            raw = m.group(1) if m else "''"
            name = raw.strip()
            if (name.startswith("'") and name.endswith("'")) or (
                name.startswith('"') and name.endswith('"')
            ):
                name = name[1:-1]
            return FindHit("by_name", name)
        if label == "FindDeviceInCom":
            return FindHit("in_com")
        if label == "FindDeviceInLan":
            return FindHit("in_lan")
        return FindHit("any")

    @staticmethod
    def _apply_hit(
        com: Any, hit: FindHit, attempts: list[str], *, pump_ui: bool = False
    ) -> Optional[FindHit]:
        if hit.kind == "by_name":
            for v in _name_variants(hit.name) or [hit.name]:
                label = f"FindDeviceByName({v!r})"
                if AnalyzerDriver._try_call(
                    com, label, lambda vv=v: com.FindDeviceByName(vv), attempts, pump_ui=pump_ui
                ):
                    return FindHit("by_name", v)
            return None
        mapping = {
            "in_com": ("FindDeviceInCom", lambda: com.FindDeviceInCom()),
            "in_lan": ("FindDeviceInLan", lambda: com.FindDeviceInLan()),
            "any": ("FindDevice", lambda: com.FindDevice()),
        }
        label, fn = mapping.get(hit.kind, ("FindDevice", lambda: com.FindDevice()))
        if AnalyzerDriver._try_call(com, label, fn, attempts, pump_ui=pump_ui):
            return hit
        return None

    @staticmethod
    def _find_device(
        com: Any,
        *,
        name: str,
        prefer_com: bool,
        attempts: list[str],
        pump_ui: bool = False,
    ) -> Optional[FindHit]:
        explicit = bool(name)
        lan_target = _looks_like_lan_target(name)

        # Refuse motherboard COM early — CSStudio FindDevice* on PNP0501 has
        # repeatedly AV-crashed the process when COM1 is not a CS100M.
        if explicit and not lan_target:
            info = _resolve_port_info(name)
            if info is not None and info.is_motherboard:
                usb = [p for p in list_port_infos() if p.is_usb and not p.is_motherboard]
                if not usb:
                    msg = (
                        f"跳过 {info.device}：主板原生串口且无 USB 串口，"
                        "不会调用 CSStudio 搜索（避免厂商库崩溃）"
                    )
                    attempts.append(msg)
                    log.warning("analyzer connect: %s", msg)
                    return None

        if name:
            for v in _name_variants(name):
                label = f"FindDeviceByName({v!r})"
                if AnalyzerDriver._try_call(
                    com, label, lambda vv=v: com.FindDeviceByName(vv), attempts, pump_ui=pump_ui
                ):
                    return FindHit("by_name", v)
            # Explicit target given (COM / IP): do NOT fall back to FindDevice /
            # FindDeviceInCom — those blanket scans are the main AV crash site
            # when the named port is wrong or empty.
            if explicit:
                log.info(
                    "explicit name %r failed — not falling back to FindDevice*",
                    name,
                )
                attempts.append("已指定端口/名称，跳过全盘 FindDevice 回退（防崩溃）")
                return None

        ports = _system_com_ports(skip_motherboard=True)

        def scan_com_names() -> Optional[FindHit]:
            for port in ports:
                # One primary name per port — fewer native calls = fewer AVs
                v = port
                label = f"FindDeviceByName({v!r})"
                if AnalyzerDriver._try_call(
                    com,
                    label,
                    lambda vv=v: com.FindDeviceByName(vv),
                    attempts,
                    pump_ui=pump_ui,
                ):
                    return FindHit("by_name", v)
            return None

        def scan_lib() -> Optional[FindHit]:
            # Intentionally omit FindDevice() — blanket search is the most
            # frequent access-violation site in decor-fault.log.
            if prefer_com:
                order = (
                    ("FindDeviceInCom", lambda: com.FindDeviceInCom()),
                    ("FindDeviceInLan", lambda: com.FindDeviceInLan()),
                )
            else:
                order = (
                    ("FindDeviceInLan", lambda: com.FindDeviceInLan()),
                    ("FindDeviceInCom", lambda: com.FindDeviceInCom()),
                )
            for label, fn in order:
                if AnalyzerDriver._try_call(com, label, fn, attempts, pump_ui=pump_ui):
                    return AnalyzerDriver._hit_from_label(label)
            return None

        # Auto / magic-wand path (no explicit name)
        if prefer_com:
            hit = scan_com_names()
            if hit:
                return hit
            return scan_lib()

        hit = scan_lib()
        if hit:
            return hit
        return scan_com_names()

    def disconnect(self) -> None:
        with self._lock:
            if self._connecting:
                raise RuntimeError("正在连接中，请等待搜索结束后再断开")
            self._release_com_unlocked()
            self._mark(ConnState.DISCONNECTED, tr("drv.disconnected"), work=WorkState.IDLE)

    def _require(self) -> Any:
        if self.simulate:
            return None
        if self._com is None:
            raise RuntimeError("CS100M 未连接")
        return self._com

    def _begin_experiment(self, method: str, *, grace_s: float = 2.0) -> None:
        """登记实验开始；宽限期内忽略短暂的 ExpIsEnd=True。"""
        self._method = method
        self._exp_t0 = time.monotonic()
        self._exp_wall_t0 = time.time()  # 挂钟起始时间，供模拟模式计算 t_s
        self._exp_seen_active = False
        self._exp_got_data = False
        self._exp_end_grace_s = max(1.0, float(grace_s))
        # 避免模拟模式未设 _sim_end_ts 时 time>=0 立即结束
        self._sim_end_ts = float("inf")

    def _device_start(self, com: Any) -> None:
        ok = com.DeviceStart()
        # Some COM wrappers return None; only False means hard failure
        if ok is False:
            raise RuntimeError(f"{self._method or '实验'} DeviceStart 失败")

    def start_ocp(self, test_time: float, freq: float) -> None:
        with self._lock:
            self._begin_experiment("OCP", grace_s=2.0)
            if self.simulate:
                self._sim_end_ts = time.monotonic() + float(test_time)
                self._mark(ConnState.BUSY, tr("drv.az_sim_ocp"), work=WorkState.RUNNING)
                return
            com = self._require()
            com.SetOcpParams(float(test_time), float(freq))
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_ocp_running"), work=WorkState.RUNNING)

    def start_cv(
        self,
        wait: float,
        e1: float,
        e2: float,
        e3: float,
        e4: float,
        scan_rate: float,
        freq: float,
        cycles: int = 1,
    ) -> None:
        """CV — TestLib2 ranges + SetCVParams; VC sample Sleep before DeviceStart.

        ``scan_rate`` is V/s (vendor sample UI is mV/s and divides by 1000 before call).
        """
        with self._lock:
            n_cycles = max(1, int(cycles))
            rate = abs(float(scan_rate)) or 0.05
            path_len = (
                abs(float(e2) - float(e1))
                + abs(float(e3) - float(e2))
                + abs(float(e4) - float(e3))
            )
            # Do not treat stale ExpIsEnd=True as finished until the sweep could have begun
            est_s = float(wait) + (path_len / rate) * float(n_cycles) + 5.0
            self._begin_experiment("CV", grace_s=max(8.0, min(est_s, 180.0)))
            if self.simulate:
                self._sim_end_ts = time.monotonic() + max(8.0, est_s * 0.25)
                self._mark(ConnState.BUSY, tr("drv.az_sim_cv"), work=WorkState.RUNNING)
                return
            com = self._require()
            # Clean previous run (vendor Stop button path); ClearData alone is not enough
            try:
                com.DeviceStop()
            except Exception as e:
                log.debug("DeviceStop before CV: %s", e)
            try:
                if hasattr(com, "ClearData"):
                    com.ClearData()
            except Exception as e:
                log.debug("ClearData before CV: %s", e)
            # Required for correct scale (TestLib2); without it GetValues may stay empty
            try:
                vr = com.SetVoltRange(False, 2)
                if vr is False:
                    log.warning("SetVoltRange(False,2) returned False before CV")
            except Exception as e:
                log.warning("SetVoltRange before CV: %s", e)
            try:
                cr = com.SetCurrentRange(False, 7, 8, 0, True)
                if cr is False:
                    log.warning("SetCurrentRange returned False before CV")
            except Exception as e:
                log.warning("SetCurrentRange before CV: %s", e)
            # Sampling: vendor samples often use tens–hundreds Hz; clamp floor
            f_hz = max(1.0, float(freq))
            ok = com.SetCVParams(
                float(wait),
                float(e1),
                float(e2),
                float(e3),
                float(e4),
                float(scan_rate),
                f_hz,
                n_cycles,
            )
            if ok is False:
                raise RuntimeError("SetCVParams 失败（检查电位/扫速/采样参数）")
            log.info(
                "CV params wait=%.3g E=%.4g/%.4g/%.4g/%.4g rate=%.4g V/s freq=%.4g Hz cycles=%s",
                float(wait),
                float(e1),
                float(e2),
                float(e3),
                float(e4),
                float(scan_rate),
                f_hz,
                n_cycles,
            )
            # VC / Python vendor samples sleep before DeviceStart so params settle
            time.sleep(0.5)
            self._device_start(com)
            # Confirm the instrument left idle (ExpIsEnd False); otherwise start did not take
            armed = False
            for _ in range(40):
                try:
                    if not bool(com.ExpIsEnd()):
                        armed = True
                        break
                except Exception:
                    break
                time.sleep(0.05)
            if armed:
                self._exp_seen_active = True
            else:
                log.warning(
                    "CV DeviceStart 后 ExpIsEnd 仍为 True；继续等待采样（grace=%.1fs）",
                    self._exp_end_grace_s,
                )
            self._mark(ConnState.BUSY, tr("drv.az_cv_running"), work=WorkState.RUNNING)

    def start_pot(self, wait: float, pot: float, test_time: float, freq: float) -> None:
        """恒电位 / PotStatic — matches CSStudio SetPotStaticParams(wait_s, pot_V, time_s, freq_Hz).

        Vendor Sample (TestLib/TestLib2) always sets auto volt range before Pot:
        ``SetVoltRange(true, 2)`` then ``SetPotStaticParams(...)``.
        """
        with self._lock:
            self._begin_experiment("Pot", grace_s=max(2.0, float(wait) + 1.0))
            if self.simulate:
                self._sim_end_ts = time.monotonic() + float(test_time)
                self._mark(ConnState.BUSY, tr("drv.az_sim_pot"), work=WorkState.RUNNING)
                return
            com = self._require()
            # Required for correct E/I scale after manual-range methods (e.g. CV)
            try:
                com.SetVoltRange(True, 2)
            except Exception as e:
                log.warning("SetVoltRange before Pot: %s", e)
            com.SetPotStaticParams(float(wait), float(pot), float(test_time), float(freq))
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_pot_running"), work=WorkState.RUNNING)

    def start_gal(self, wait: float, current: float, test_time: float, freq: float) -> None:
        """恒电流 — SetGalStaticParams(wait_s, current_A, time_s, freq_Hz)."""
        with self._lock:
            self._begin_experiment("Gal", grace_s=max(2.0, float(wait) + 1.0))
            if self.simulate:
                self._sim_end_ts = time.monotonic() + float(wait) + float(test_time)
                self._mark(ConnState.BUSY, tr("drv.az_sim_gal"), work=WorkState.RUNNING)
                return
            com = self._require()
            try:
                com.SetVoltRange(True, 2)
            except Exception as e:
                log.warning("SetVoltRange before Gal: %s", e)
            com.SetGalStaticParams(float(wait), float(current), float(test_time), float(freq))
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_gal_running"), work=WorkState.RUNNING)

    def start_lsv(self, wait: float, init_e: float, final_e: float, scan_rate: float, freq: float) -> None:
        with self._lock:
            self._begin_experiment("LSV", grace_s=max(3.0, float(wait) + 2.0))
            if self.simulate:
                rate = abs(float(scan_rate)) or 0.01
                sweep_s = abs(float(final_e) - float(init_e)) / rate
                self._sim_end_ts = time.monotonic() + float(wait) + sweep_s + 1.0
                self._mark(ConnState.BUSY, tr("drv.az_sim_lsv"), work=WorkState.RUNNING)
                return
            com = self._require()
            try:
                com.SetVoltRange(True, 2)
            except Exception as e:
                log.warning("SetVoltRange before LSV: %s", e)
            com.SetLSVAParams(float(wait), float(init_e), float(final_e), float(scan_rate), float(freq))
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_lsv_running"), work=WorkState.RUNNING)

    def start_eis(self, init_f: float, final_f: float, bias: float, amp: float, points: int) -> None:
        """EIS vs frequency — ``SetEISVSfrqParams(init_f, final_f, bias_V, amp_mV, points)``.

        Vendor TestLib hardcodes ``fSineAmp=10`` (10 mV) with no /1000, while bias comes from
        ``GetOcpValue`` in volts. Our UI stores amp in **V** → convert to mV for the COM call.
        """
        with self._lock:
            self._begin_experiment("EIS", grace_s=3.0)
            if self.simulate:
                self._sim_eis_n = 0
                # 模拟扫频约 12 个数量级点，按轮询节奏估算时长
                self._sim_end_ts = time.monotonic() + 24.0
                self._mark(ConnState.BUSY, tr("drv.az_sim_eis"), work=WorkState.RUNNING)
                return
            com = self._require()
            # Drop leftover buffer from a prior run (avoids replaying old freqs → plot rewind)
            try:
                if hasattr(com, "ClearData"):
                    com.ClearData()
            except Exception as e:
                log.debug("ClearData before EIS: %s", e)
            # Restore auto ranges after CV fixed-range runs
            try:
                com.SetVoltRange(True, 2)
            except Exception as e:
                log.debug("SetVoltRange before EIS: %s", e)
            amp_v = float(amp)
            # Heuristic: values <= 2 treat as volts (UI); larger as already-mV (legacy scripts)
            amp_mv = amp_v * 1000.0 if abs(amp_v) <= 2.0 else amp_v
            log.info(
                "EIS params init=%.4g final=%.4g bias=%.4g V amp=%.4g mV points=%s",
                float(init_f),
                float(final_f),
                float(bias),
                amp_mv,
                int(points),
            )
            com.SetEISVSfrqParams(
                float(init_f), float(final_f), float(bias), float(amp_mv), int(points)
            )
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_eis_running"), work=WorkState.RUNNING)

    def start_impe(
        self,
        freq: float,
        amp: float,
        init_e: float,
        final_e: float,
        inc_e: float,
    ) -> None:
        """IMPE / Mott–Schottky — ``SetEISVSPotParams(fFreq, fSineAmp_mV, fInitE, fFinalE, fIncE)``.

        Fixed AC frequency while DC bias steps from init→final (vendor EIS-vs-potential).
        UI amp in **V** → COM amp in **mV** (same convention as EIS).
        """
        with self._lock:
            self._begin_experiment("IMPE", grace_s=5.0)
            self._impe_ac_freq = float(freq)
            self._impe_init = float(init_e)
            self._impe_final = float(final_e)
            self._impe_inc = abs(float(inc_e)) or 0.05
            self._impe_dir = 1.0 if float(final_e) >= float(init_e) else -1.0
            self._impe_point_i = 0
            self._impe_read_n = 0
            if self.simulate:
                self._sim_eis_n = 0
                self._sim_end_ts = time.monotonic() + 30
                self._mark(ConnState.BUSY, tr("drv.az_sim_impe"), work=WorkState.RUNNING)
                return
            com = self._require()
            if not hasattr(com, "SetEISVSPotParams"):
                raise RuntimeError("当前 CSStudio6Lib 不支持 SetEISVSPotParams（IMPE/Mott-Schottky）")
            try:
                if hasattr(com, "ClearData"):
                    com.ClearData()
            except Exception as e:
                log.debug("ClearData before IMPE: %s", e)
            try:
                com.SetVoltRange(True, 2)
            except Exception as e:
                log.debug("SetVoltRange before IMPE: %s", e)
            amp_v = float(amp)
            amp_mv = amp_v * 1000.0 if abs(amp_v) <= 2.0 else amp_v
            log.info(
                "IMPE params f=%.4g Hz amp=%.4g mV E=%.4g→%.4g step=%.4g",
                float(freq),
                amp_mv,
                float(init_e),
                float(final_e),
                float(inc_e),
            )
            com.SetEISVSPotParams(
                float(freq), float(amp_mv), float(init_e), float(final_e), float(inc_e)
            )
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_impe_running"), work=WorkState.RUNNING)

    def _impe_next_bias(self) -> float:
        """Assign DC bias for the next IMPE sample (init + i·±|inc|)."""
        i = int(getattr(self, "_impe_point_i", 0))
        init = float(getattr(self, "_impe_init", 0.0))
        step = float(getattr(self, "_impe_inc", 0.05)) * float(
            getattr(self, "_impe_dir", 1.0)
        )
        e = init + i * step
        self._impe_point_i = i + 1
        return e

    def start_dpv(self, *args: float) -> None:
        with self._lock:
            self._begin_experiment("DPV", grace_s=3.0)
            if self.simulate:
                # args: wait, init, final, inc, amp, width, period, ...
                wait = float(args[0]) if args else 0.0
                init_e = float(args[1]) if len(args) > 1 else 0.0
                final_e = float(args[2]) if len(args) > 2 else 0.0
                inc = abs(float(args[3])) if len(args) > 3 else 0.01
                period = float(args[6]) if len(args) > 6 else 0.2
                steps = max(1, int(abs(final_e - init_e) / (inc or 0.01)))
                self._sim_end_ts = time.monotonic() + wait + steps * max(0.05, period) + 1.0
                self._mark(ConnState.BUSY, tr("drv.az_sim_dpv"), work=WorkState.RUNNING)
                return
            com = self._require()
            if not hasattr(com, "SetDPVParams"):
                raise RuntimeError("当前 CSStudio6Lib 不支持 SetDPVParams")
            com.SetDPVParams(*[float(a) for a in args])
            self._device_start(com)
            self._mark(ConnState.BUSY, tr("drv.az_dpv_running"), work=WorkState.RUNNING)

    def stop(self) -> None:
        with self._lock:
            self._exp_seen_active = True  # allow immediate end after user stop
            self._method = ""
            if self.simulate:
                self._mark(ConnState.ONLINE, tr("drv.az_stopped"), work=WorkState.IDLE)
                return
            com = self._require()
            com.DeviceStop()
            self._mark(ConnState.ONLINE, "已停止", work=WorkState.IDLE)

    def pause(self) -> None:
        with self._lock:
            if self.simulate:
                self._mark(ConnState.ONLINE, tr("drv.az_paused"), work=WorkState.PAUSED)
                return
            com = self._require()
            com.DevicePause()
            self._mark(ConnState.ONLINE, "暂停", work=WorkState.PAUSED)

    def resume(self) -> None:
        with self._lock:
            if self.simulate:
                self._mark(ConnState.BUSY, tr("drv.az_resumed"), work=WorkState.RUNNING)
                return
            com = self._require()
            com.DeviceContinue()
            self._mark(ConnState.BUSY, "继续", work=WorkState.RUNNING)

    def is_end(self) -> bool:
        with self._lock:
            if self.simulate:
                if self.status.work == WorkState.RUNNING:
                    elapsed = time.monotonic() - (self._exp_t0 or time.monotonic())
                    if elapsed < 2.0:
                        return False
                    if time.monotonic() >= self._sim_end_ts:
                        self.status.work = WorkState.IDLE
                        self.status.conn = ConnState.ONLINE
                        return True
                    return False
                return self.status.work != WorkState.RUNNING
            com = self._require()
            ended = bool(com.ExpIsEnd())
            age = time.monotonic() - float(self._exp_t0 or 0.0)
            grace = float(self._exp_end_grace_s or 2.0)
            if not ended:
                self._exp_seen_active = True
                # Recover work state if health once flipped IDLE while still running
                if self.status.work != WorkState.RUNNING:
                    self._mark(
                        ConnState.BUSY,
                        tr("drv.az_exp_running").format(method=self._method or tr("drv.az_exp_name_default")),
                        work=WorkState.RUNNING,
                    )
                return False
            # ExpIsEnd True — do not close empty runs until grace (stale True right after Start
            # is common; CV wait phase can also report oddly on some firmwares).
            got_data = bool(getattr(self, "_exp_got_data", False))
            if got_data and self._exp_seen_active:
                return True
            if age < grace:
                return False
            if self._exp_seen_active and not got_data:
                log.warning(
                    "%s: ExpIsEnd=True after %.1fs but no samples drained",
                    self._method or "实验",
                    age,
                )
            elif not self._exp_seen_active:
                log.warning(
                    "%s: ExpIsEnd stayed True for %.1fs after DeviceStart (可能未真正启动)",
                    self._method or "实验",
                    age,
                )
            return True

    def note_data_received(self) -> None:
        """收到采样后标记实验已激活（即使 ExpIsEnd 滞后）。"""
        with self._lock:
            self._exp_seen_active = True
            self._exp_got_data = True
            if self.status.work == WorkState.IDLE and self._method:
                self._mark(ConnState.BUSY, tr("drv.az_exp_running").format(method=self._method), work=WorkState.RUNNING)

    def mark_experiment_idle(self, message: str = tr("drv.az_exp_idle")) -> None:
        """由采样轮询在确认结束后调用（带锁，避免 GUI 线程直接改 status）。"""
        with self._lock:
            self._method = ""
            self._mark(ConnState.ONLINE, message, work=WorkState.IDLE)

    @staticmethod
    def _unpack_eit(r: Any) -> tuple[float, float, float]:
        """Normalize GetLastValue → (E_V, I_A, t_s). COM: dVolt, dCurr, dTime."""
        if isinstance(r, (list, tuple)) and len(r) >= 3:
            # win32com often returns (ok, V, I, t)
            if len(r) >= 4:
                return float(r[1]), float(r[2]), float(r[3])
            return float(r[0]), float(r[1]), float(r[2])
        return 0.0, 0.0, 0.0

    def get_last_value(self) -> tuple[float, float, float]:
        with self._lock:
            if self.simulate:
                return self._sim_dc_sample()
            com = self._require()
            return self._unpack_eit(com.GetLastValue())

    def _sim_dc_sample(self) -> tuple[float, float, float]:
        """Simulated (E_V, I_A, t_s) for DC methods, shared by get_values/get_last_value.

        t_s is seconds since the experiment started (_exp_t0), so it begins near 0.
        OCP: smooth first-order relaxation of E toward a plateau with a small bounded
        ripple, and a decaying double-layer current. No periodic resets.
        """
        import math

        method = str(getattr(self, "_method", "") or "").upper() or "OCP"
        t0 = float(getattr(self, "_exp_t0", 0.0) or 0.0)
        t_s = round(time.monotonic() - t0, 4) if t0 > 0 else 0.0
        if method == "OCP":
            e = 0.120 + 0.080 * (1.0 - math.exp(-t_s / 8.0)) + 0.002 * math.sin(2.0 * math.pi * t_s / 7.0)
            i = 1.5e-6 * math.exp(-t_s / 10.0) + 1.0e-7 + 2.0e-9 * math.sin(2.0 * math.pi * t_s / 5.0)
        elif method == "CV":
            e = -0.5 + 1.0 * (1.0 - abs(((t_s / 10.0) % 2.0) - 1.0))
            i = 5.0e-7 * (e + 0.3) + 1.0e-7
        else:
            e = 0.1 + 0.3 * (1.0 - math.exp(-t_s / 12.0))
            i = 5.0e-7 + 2.0e-7 * (1.0 - math.exp(-t_s / 6.0))
        return (e, i, t_s)

    def peek_progress_fingerprint(self) -> str:
        """只读进度指纹（不排空采样缓冲），供完成条件 data_stall 使用。"""
        with self._lock:
            method = str(getattr(self, "_method", "") or "").upper()
            if self.simulate:
                if method in ("EIS", "IMPE"):
                    return f"sim|{method}|{int(getattr(self, '_sim_eis_n', 0))}"
                t = time.time() % 100
                return f"sim|dc|{t:.3f}"
            com = self._require()
            if method in ("EIS", "IMPE"):
                try:
                    n = int(com.GetEisValueCount() or 0)
                except Exception:
                    n = 0
                return f"eis|{method}|{n}|{int(getattr(self, '_impe_point_i', 0))}"
            try:
                v, i, t = self._unpack_eit(com.GetLastValue())
                return f"dc|{t:.6g}|{v:.8g}|{i:.8g}"
            except Exception:
                try:
                    n = int(com.GetValuesCount() or 0)
                except Exception:
                    n = 0
                return f"dc|count|{n}"

    def get_values_count(self) -> int:
        """Buffered sample count (vendor: GetValuesCount before GetValues)."""
        with self._lock:
            if self.simulate:
                return 1 if self.status.work == WorkState.RUNNING else 0
            com = self._require()
            try:
                n = com.GetValuesCount()
                return int(n or 0)
            except Exception:
                return 0

    @staticmethod
    def _as_float_seq(obj: Any) -> list[float]:
        if obj is None:
            return []
        if isinstance(obj, (list, tuple)):
            out: list[float] = []
            for x in obj:
                try:
                    out.append(float(x))
                except (TypeError, ValueError):
                    continue
            return out
        try:
            # SAFEARRAY / COM array may support len + index
            n = len(obj)  # type: ignore[arg-type]
            return [float(obj[i]) for i in range(n)]
        except Exception:
            return []

    @staticmethod
    def _com_has_ok_flag(r: Any) -> bool:
        """win32com often prefixes HRESULT/bool ok as bool **or int** before out-arrays."""
        if not isinstance(r, (list, tuple)) or len(r) < 2:
            return False
        if not isinstance(r[0], (bool, int)):
            return False
        # Second slot should be an array/sequence, not a scalar sample
        return not isinstance(r[1], (bool, int, float))

    def get_values(self) -> list[tuple[float, float, float]]:
        """Drain buffered Pot/OCP/Gal/LSV/CV samples via GetValues (E, I, t).

        Matches official TestLib timer: GetValuesCount → GetValues → plot (t,E)/(t,I).
        Prefer this over GetLastValue so high ``freq`` Hz data is not undersampled.
        """
        with self._lock:
            if self.simulate:
                if self.status.work != WorkState.RUNNING:
                    return []
                e, i, t_s = self._sim_dc_sample()
                return [(e, i, t_s)]
            com = self._require()
            try:
                n = int(com.GetValuesCount() or 0)
            except Exception:
                n = 0
            if n <= 0:
                return []
            try:
                r = com.GetValues()
            except Exception as e:
                log.warning("GetValues: %s", e)
                r = None
            pts = self._parse_get_values_result(r)
            if pts:
                return pts
            # Fallback: indexed GetValue — robust when SAFEARRAY unpack fails (common on CV)
            if hasattr(com, "GetValue"):
                out: list[tuple[float, float, float]] = []
                for i in range(n):
                    try:
                        out.append(self._unpack_eit(com.GetValue(i)))
                    except Exception:
                        continue
                if out:
                    log.debug("GetValues empty; used GetValue[0..%s] → %s pts", n - 1, len(out))
                    return out
            log.warning("GetValues/GetValue produced no points (count=%s)", n)
            return []

    def _parse_get_values_result(self, r: Any) -> list[tuple[float, float, float]]:
        if r is None:
            return []
        vs: list[float] = []
        ixs: list[float] = []
        ts: list[float] = []
        if isinstance(r, (list, tuple)):
            # (ok, Vs, Is, Ts) or (Vs, Is, Ts) — ok may be bool or int
            if len(r) >= 4 and self._com_has_ok_flag(r):
                vs = self._as_float_seq(r[1])
                ixs = self._as_float_seq(r[2])
                ts = self._as_float_seq(r[3])
            elif len(r) >= 3:
                vs = self._as_float_seq(r[0])
                ixs = self._as_float_seq(r[1])
                ts = self._as_float_seq(r[2])
        m = min(len(vs), len(ixs), len(ts))
        if m <= 0:
            return []
        return [(vs[i], ixs[i], ts[i]) for i in range(m)]

    def get_last_eis_value(self) -> Optional[dict[str, float]]:
        """Return last EIS sample if available: freq/real/imag/z/phase."""
        with self._lock:
            if self.simulate:
                t = time.time() % 100
                return {
                    "freq": 1000.0 / (1 + t % 10),
                    "real": 100.0,
                    "imag": -50.0,
                    "z": 111.8,
                    "phase": -26.5,
                }
            if self._com is None:
                return None
            try:
                r = self._com.GetLastEisValue()
            except Exception:
                return None
            return self._unpack_eis_scalar(r)

    @staticmethod
    def _unpack_eis_scalar(r: Any) -> Optional[dict[str, float]]:
        # shapes: (ok,f,re,im,z,ph) or (f,re,im,z,ph)
        vals: list[float] = []
        if isinstance(r, (list, tuple)):
            if len(r) >= 6 and isinstance(r[0], (bool, int)):
                vals = [float(x) for x in r[1:6]]
            elif len(r) >= 5:
                vals = [float(x) for x in r[:5]]
        if len(vals) < 5:
            return None
        return {
            "freq": vals[0],
            "real": vals[1],
            "imag": vals[2],
            "z": vals[3],
            "phase": vals[4],
        }

    def get_eis_values(self) -> list[dict[str, float]]:
        """Drain buffered EIS samples via GetEisValueCount → GetEisValues / GetEisValue.

        Prefer indexed ``GetEisValue(i)`` when batch SAFEARRAY unpack looks empty/misaligned
        (mis-paired F/Re/Im yields a chaotic Nyquist while |Z| magnitude still looks plausible).
        """
        with self._lock:
            if self.simulate:
                if self.status.work != WorkState.RUNNING:
                    return []
                # Emit one new point per poll (high→low), never rewind the series
                n = int(getattr(self, "_sim_eis_n", 0))
                self._sim_eis_n = n + 1
                if getattr(self, "_method", "") == "IMPE":
                    f_ac = float(getattr(self, "_impe_ac_freq", 1000.0) or 1000.0)
                    bias = self._impe_next_bias()
                    re = 80.0 + 2.0 * n
                    im = -40.0 - 1.5 * n
                    z = (re * re + im * im) ** 0.5
                    ph = -26.0 - 0.5 * n
                    return [
                        {
                            "freq": f_ac,
                            "real": re,
                            "imag": im,
                            "z": z,
                            "phase": ph,
                            "bias": bias,
                        }
                    ]
                # decade steps from 1e5 down
                f = 100000.0 / (10 ** (n % 12))
                re = 20.0 + 8.0 * n
                im = -15.0 - 3.0 * n
                z = (re * re + im * im) ** 0.5
                ph = -20.0 - n
                return [{"freq": f, "real": re, "imag": im, "z": z, "phase": ph}]
            com = self._require()
            try:
                n = int(com.GetEisValueCount() or 0)
            except Exception:
                n = 0
            if n <= 0:
                return []

            # IMPE (vs-potential): only newly arrived samples — AC f is fixed so EIS-style
            # freq-dedupe would drop everything after the first point.
            if getattr(self, "_method", "") == "IMPE":
                last = int(getattr(self, "_impe_read_n", 0))
                if n <= last:
                    return []
                out_impe: list[dict[str, float]] = []
                f_ac = float(getattr(self, "_impe_ac_freq", 0.0) or 0.0)
                for i in range(last, n):
                    try:
                        ep = self._unpack_eis_scalar(com.GetEisValue(i))
                    except Exception:
                        continue
                    if not ep:
                        continue
                    row = dict(ep)
                    if f_ac > 0:
                        row["freq"] = f_ac
                    row["bias"] = self._impe_next_bias()
                    out_impe.append(row)
                self._impe_read_n = n
                return out_impe

            # Prefer indexed reads — pair fields per sample reliably
            indexed = self._eis_values_by_index(com, n)
            if indexed:
                return indexed

            try:
                r = com.GetEisValues()
            except Exception as e:
                log.warning("GetEisValues: %s", e)
                return []
            return self._parse_get_eis_values_result(r)

    def _eis_values_by_index(self, com: Any, n: int) -> list[dict[str, float]]:
        if not hasattr(com, "GetEisValue"):
            return []
        out: list[dict[str, float]] = []
        for i in range(int(n)):
            try:
                ep = self._unpack_eis_scalar(com.GetEisValue(i))
            except Exception:
                continue
            if not ep:
                continue
            f = float(ep["freq"])
            if not (f > 0) or f != f:
                continue
            re = float(ep["real"])
            im = float(ep["imag"])
            if re == 0.0 and im == 0.0 and (ep["z"] == 0.0 or ep["z"] != ep["z"]):
                continue
            out.append(ep)
        return out

    def _parse_get_eis_values_result(self, r: Any) -> list[dict[str, float]]:
        freqs: list[float] = []
        reals: list[float] = []
        imags: list[float] = []
        zs: list[float] = []
        phases: list[float] = []
        if isinstance(r, (list, tuple)):
            # (ok, F, Re, Im, Z, Ph) or (F, Re, Im, Z, Ph)
            if len(r) >= 6 and self._com_has_ok_flag(r):
                freqs = self._as_float_seq(r[1])
                reals = self._as_float_seq(r[2])
                imags = self._as_float_seq(r[3])
                zs = self._as_float_seq(r[4])
                phases = self._as_float_seq(r[5])
            elif len(r) >= 5:
                freqs = self._as_float_seq(r[0])
                reals = self._as_float_seq(r[1])
                imags = self._as_float_seq(r[2])
                zs = self._as_float_seq(r[3])
                phases = self._as_float_seq(r[4])
        m = min(len(freqs), len(reals), len(imags), len(zs), len(phases))
        if m <= 0:
            return []
        out: list[dict[str, float]] = []
        for i in range(m):
            f = float(freqs[i])
            if not (f > 0) or f != f:
                continue
            re = float(reals[i])
            im = float(imags[i])
            z = float(zs[i])
            ph = float(phases[i])
            if re == 0.0 and im == 0.0 and (z == 0.0 or z != z):
                continue
            out.append({"freq": f, "real": re, "imag": im, "z": z, "phase": ph})
        return out

    def _parse_ocp_result(self, r) -> tuple[bool, float]:
        """Normalize win32com GetOcpValue / GetOcpValueEx return shapes → (ok, E_V)."""
        ok, e_v, _i = self._parse_ocp_ex_result(r)
        return ok, e_v

    def _parse_ocp_ex_result(self, r) -> tuple[bool, float, float]:
        """Normalize GetOcpValueEx → (ok, E_V, I_A). Missing current → NaN."""
        nan = float("nan")
        if isinstance(r, (list, tuple)):
            if len(r) >= 3 and isinstance(r[0], (bool, int)):
                # Typical: (ok, ocp_V, current_A)
                i_a = float(r[2]) if r[2] is not None else nan
                return bool(r[0]), float(r[1]), i_a
            if len(r) >= 2 and isinstance(r[0], (bool, int)):
                return bool(r[0]), float(r[1]), nan
            if len(r) >= 2 and isinstance(r[0], (int, float)):
                # (E, I) without ok flag
                return True, float(r[0]), float(r[1])
            if len(r) >= 1:
                return True, float(r[0]), nan
        if isinstance(r, bool):
            return r, nan, nan
        if isinstance(r, (int, float)):
            return True, float(r), nan
        return False, nan, nan

    def read_ocp_ex(self) -> tuple[bool, float, float]:
        """Read open-circuit potential (and current if available) via GetOcpValueEx.

        Returns ``(ok, e_v, i_a)``. Prefer ``GetOcpValueEx``; fall back to ``GetOcpValue``.
        Must run on the Analyzer STA I/O thread (not the GUI thread).
        """
        with self._lock:
            if self.simulate:
                return True, 0.0, 0.0
            if self.status.work == WorkState.RUNNING or self.status.conn == ConnState.BUSY:
                return False, float("nan"), float("nan")
            com = self._require()
            try:
                if hasattr(com, "GetOcpValueEx"):
                    return self._parse_ocp_ex_result(com.GetOcpValueEx())
                ok, e_v = self._parse_ocp_result(com.GetOcpValue())
                return ok, e_v, float("nan")
            except Exception as e:
                log.warning("read_ocp_ex: %s", e)
                return False, float("nan"), float("nan")

    @staticmethod
    def _flag_truthy(flag) -> bool:
        if isinstance(flag, bool):
            return flag
        if isinstance(flag, (int, float)):
            return bool(flag)
        if isinstance(flag, str):
            return flag.strip().lower() in ("1", "true", "yes", "on")
        return False

    @classmethod
    def rel_ocp_enabled(cls, params_or_flag) -> bool:
        """「相对开路」flag from UI/JSON. Accepts legacy ``bias_auto_ocp``."""
        if isinstance(params_or_flag, dict):
            if "rel_ocp" in params_or_flag:
                return cls._flag_truthy(params_or_flag.get("rel_ocp"))
            return cls._flag_truthy(params_or_flag.get("bias_auto_ocp"))
        return cls._flag_truthy(params_or_flag)

    # Backward-compatible alias
    bias_auto_ocp_enabled = rel_ocp_enabled

    def resolve_vs_ocp(self, *values: float, rel_ocp: bool = False) -> tuple[float, ...]:
        """Resolve DC potentials vs reference, or vs OCP when ``rel_ocp``.

        Unchecked (default): values are relative to reference electrode (vendor default).
        Checked: each value becomes ``GetOcpValueEx() + value`` (relative open circuit).

        Call on the Analyzer STA thread **before** ``start_*`` (separate lock).
        """
        vals = tuple(float(v) for v in values)
        if not rel_ocp:
            return vals
        ok, e_v, _i = self.read_ocp_ex()
        if not ok or e_v != e_v:
            raise RuntimeError("相对开路失败：GetOcpValueEx 未取得有效电位")
        out = tuple(float(e_v) + v for v in vals)
        log.info(
            "相对开路 OCP=%.4f V → %s",
            float(e_v),
            ", ".join(f"{v:.4f}" for v in out),
        )
        return out

    def resolve_sine_bias(self, bias: float, *, auto_ocp: bool = False) -> float:
        """Resolve EIS ``fSineBias``: vs reference, or OCP+offset when ``auto_ocp``/rel_ocp."""
        return self.resolve_vs_ocp(bias, rel_ocp=auto_ocp)[0]

    def _idle_keepalive(self, com) -> tuple[bool, str]:
        """
        Force a real device round-trip while idle.
        DeviceIsOpen/GetSerialNumber alone may be cached locally and report 0ms.
        """
        try:
            if hasattr(com, "GetOcpValueEx"):
                ok, ocp, _i = self._parse_ocp_ex_result(com.GetOcpValueEx())
            else:
                ok, ocp = self._parse_ocp_result(com.GetOcpValue())
            if ok:
                if ocp == ocp:  # not NaN
                    return True, f"OCP {ocp:.4f} V"
                return True, "OCP OK"
            err = ""
            try:
                err = str(com.GetLastError() or "").strip()
            except Exception:
                pass
            return False, err or tr("drv.az_ocp_fail")
        except Exception as e:
            return False, tr("drv.az_ocp_comm_fail").format(e=e)

    def health_check(self, timeout_s: float = 1.5) -> DeviceStatus:
        with self._lock:
            if self._connecting:
                return self.status
            if self.status.conn == ConnState.DISCONNECTED and not self.simulate:
                return self.status
            if self.simulate:
                if self.status.work == WorkState.PAUSED:
                    return self._mark(
                        ConnState.ONLINE,
                        tr("drv.az_paused_sn").format(sn=self.serial_number),
                        work=WorkState.PAUSED,
                        latency_ms=self.sim_latency(),
                    )
                if self.status.work == WorkState.RUNNING:
                    # 模拟模式同样不在健康检查里结束实验
                    return self._mark(
                        ConnState.BUSY,
                        tr("drv.az_running_sn").format(sn=self.serial_number),
                        work=WorkState.RUNNING,
                        latency_ms=self.sim_latency(),
                    )
                return self._mark(
                    ConnState.ONLINE,
                    tr("drv.az_idle_sn").format(sn=self.serial_number, detail=""),
                    work=WorkState.IDLE,
                    latency_ms=self.sim_latency(),
                )
            if self._com is None:
                return self.apply_health_result(False, tr("drv.az_not_connected"), None)
            try:
                t0 = time.perf_counter()
                open_ok = bool(self._com.DeviceIsOpen())
                if not open_ok:
                    ms = (time.perf_counter() - t0) * 1000
                    return self.apply_health_result(False, "DeviceIsOpen=False", ms)

                sn = str(self._com.GetSerialNumber() or "")
                self.serial_number = sn

                if self.status.work == WorkState.PAUSED:
                    ms = (time.perf_counter() - t0) * 1000
                    # Light keepalive without starting a new method
                    try:
                        open_ok2 = bool(self._com.DeviceIsOpen())
                    except Exception:
                        open_ok2 = open_ok
                    if not open_ok2:
                        return self.apply_health_result(False, "DeviceIsOpen=False", ms)
                    return self._mark(
                        ConnState.ONLINE,
                        tr("drv.az_paused_sn").format(sn=sn),
                        work=WorkState.PAUSED,
                        latency_ms=ms,
                    )

                if self.status.work == WorkState.RUNNING:
                    # 实验中仅做链路保活，不在此判定结束（避免与采样轮询/完成条件抢状态）
                    try:
                        self._com.GetLastValue()
                    except Exception:
                        pass
                    ms = (time.perf_counter() - t0) * 1000
                    return self._mark(
                        ConnState.BUSY, tr("drv.az_running_sn").format(sn=sn), work=WorkState.RUNNING, latency_ms=ms
                    )

                # Idle: OCP read as keepalive (true USB/LAN traffic)
                alive, detail = self._idle_keepalive(self._com)
                ms = (time.perf_counter() - t0) * 1000
                if not alive:
                    return self.apply_health_result(False, detail, ms)
                return self._mark(
                    ConnState.ONLINE,
                    tr("drv.az_idle_sn").format(sn=sn, detail=detail),
                    work=WorkState.IDLE,
                    latency_ms=ms,
                )
            except Exception as e:
                log.warning("analyzer health: %s", e)
                return self.apply_health_result(False, str(e), None)

from __future__ import annotations

import logging
import os
import struct
import subprocess
import winreg
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger("decor.csstudio_reg")

# 与 CSStudio6Lib / win32com Dispatch 相同的 CLSID
CSSTUDIO_CLSID = "{82423ECF-EFC0-47E0-8AB0-35ADE2CD3EEF}"

# REGDB_E_CLASSNOTREG / CO_E_CLASSSTRING
_COM_NOT_REG_HRESULTS = {-2147221164, -2147221005, 0x80040154, 0x800401F3}


class Cs100mComNotRegisteredError(RuntimeError):
    """CSStudio6Lib COM 未注册或位数不匹配。"""


@dataclass(frozen=True)
class CsStudioRegInfo:
    registered: bool
    inproc_path: str = ""
    dll_candidate: Optional[Path] = None
    process_bits: int = 64
    regsvr32: Path = Path(r"C:\Windows\System32\regsvr32.exe")
    manual_command: str = ""


def process_bits() -> int:
    return struct.calcsize("P") * 8


def regsvr32_path(bits: Optional[int] = None) -> Path:
    # 当前进程位数的原生 regsvr32（64 位应用 → System32）
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    bits = bits or process_bits()
    # 64 位 OS：System32 对应 64 位进程；SysWOW64 为 32 位工具
    if bits == 64:
        return root / "System32" / "regsvr32.exe"
    # 32 位进程在 64 位 OS 上 System32 会重定向到 SysWOW64
    return root / "System32" / "regsvr32.exe"


def is_com_registered(clsid: str = CSSTUDIO_CLSID) -> tuple[bool, str]:

    sub = rf"CLSID\{clsid}\InprocServer32"
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, sub) as key:
            val, _ = winreg.QueryValueEx(key, None)
            path = str(val or "").strip().strip('"')
            return bool(path), path
    except OSError:
        return False, ""


def is_com_error_not_registered(exc: BaseException) -> bool:
    hr = None
    args = getattr(exc, "args", ())
    if args:
        try:
            hr = int(args[0])
        except (TypeError, ValueError):
            hr = None
    if hr is not None and (hr in _COM_NOT_REG_HRESULTS or hr & 0xFFFFFFFF in _COM_NOT_REG_HRESULTS):
        return True
    text = str(exc).lower()
    needles = (
        "无效的类字符串",
        "class not registered",
        "invalid class string",
        "没有注册类",
        "未注册",
    )
    return any(n in text for n in needles)


def iter_dll_candidates(*base_dirs: Path) -> Iterable[Path]:
    bits = process_bits()
    folder = "64" if bits >= 64 else "32"
    roots: list[Path] = []
    for base_dir in base_dirs:
        if base_dir is None:
            continue
        roots.extend(
            [
                base_dir,
                base_dir / "CSStudio6Lib",
                base_dir / "CSStudio6Lib" / folder,
                base_dir / "lib" / "CSStudio6Lib",
                base_dir / "lib" / "CSStudio6Lib" / folder,
                base_dir.parent / "CS100M" / "CSStudio6Lib" / folder,
                base_dir.parent / "CS100M" / "CSStudio6Lib",
                base_dir / "_internal" / "CSStudio6Lib" / folder,
                base_dir / "_internal" / "lib" / "CSStudio6Lib" / folder,
            ]
        )
    seen: set[Path] = set()
    for root in roots:
        for name in ("CSStudio6Lib.dll",):
            p = (root / name).resolve() if root.is_file() else (root / name)
            try:
                p = p.resolve()
            except OSError:
                continue
            if p in seen:
                continue
            seen.add(p)
            if p.is_file():
                yield p


def find_dll(*base_dirs: Path, preferred: Optional[Path] = None) -> Optional[Path]:
    if preferred is not None and preferred.is_file():
        return preferred.resolve()
    for p in iter_dll_candidates(*base_dirs):
        return p
    return None


def format_manual_command(dll: Optional[Path], bits: Optional[int] = None) -> str:
    regsvr = regsvr32_path(bits)
    if dll is None:
        return f'{regsvr} "%~dp0\\CSStudio6Lib.dll"'
    return f'{regsvr} "{dll}"'


def probe(*base_dirs: Path, preferred_dll: Optional[Path] = None) -> CsStudioRegInfo:
    bits = process_bits()
    ok, inproc = is_com_registered()
    dll = find_dll(*base_dirs, preferred=preferred_dll)
    regsvr = regsvr32_path(bits)
    return CsStudioRegInfo(
        registered=ok,
        inproc_path=inproc,
        dll_candidate=dll,
        process_bits=bits,
        regsvr32=regsvr,
        manual_command=format_manual_command(dll, bits),
    )


# 提权运行 regsvr32 注册 DLL（需用户确认 UAC）
def register_dll(dll: Path, *, silent: bool = True) -> tuple[bool, str]:
    dll = dll.resolve()
    if not dll.is_file():
        return False, f"未找到 DLL：{dll}"
    bits = process_bits()
    # PE 位数与进程不匹配时提前警告（常见于 32/64 目录选错）
    pe_bits = _pe_bits(dll)
    if pe_bits and pe_bits != bits:
        return (
            False,
            f"DLL 为 {pe_bits} 位，而本软件为 {bits} 位进程，请选择 "
            f"CSStudio6Lib\\{'64' if bits == 64 else '32'}\\CSStudio6Lib.dll",
        )

    regsvr = regsvr32_path(bits)
    if not regsvr.is_file():
        return False, f"未找到 regsvr32：{regsvr}"

    args = ["/s", str(dll)] if silent else [str(dll)]
    # PowerShell Start-Process -Verb RunAs 提权；-Wait 等待 regsvr32 结束
    arg_list = ",".join(f"'{a}'" for a in args)
    ps = (
        f"$p = Start-Process -FilePath '{regsvr}' -ArgumentList @({arg_list}) "
        f"-Verb RunAs -Wait -PassThru; if ($null -eq $p) {{ exit 2 }}; exit $p.ExitCode"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return False, "注册超时（可能在 UAC 处取消或未响应）"
    except OSError as e:
        return False, f"无法启动注册过程：{e}"

    if proc.returncode == 2:
        return False, "已取消管理员授权（UAC），未能注册。"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return False, f"regsvr32 失败（退出码 {proc.returncode}）。{detail}"

    ok, inproc = is_com_registered()
    if ok:
        return True, f"注册成功：{inproc or dll}"
    return False, "regsvr32 已执行，但注册表仍未出现 COM 项，请确认 DLL 位数与管理员权限。"


def _pe_bits(path: Path) -> Optional[int]:
    try:
        data = path.read_bytes()[:4096]
        if data[:2] != b"MZ":
            return None
        pe_off = struct.unpack_from("<I", data, 0x3C)[0]
        machine = struct.unpack_from("<H", data, pe_off + 4)[0]
        if machine == 0x8664:
            return 64
        if machine == 0x14C:
            return 32
    except Exception:
        log.debug("PE probe failed for %s", path, exc_info=True)
    return None
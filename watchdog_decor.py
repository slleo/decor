#!/usr/bin/env python3
"""External watchdog: restart DECOR when process dies or heartbeat goes stale.

Works from source (python) or frozen DECORWatchdog.exe next to decor.exe.
Target PCs do NOT need a Python install when using the packaged exe.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundle_root() -> Path:
    """Read-only assets (_MEIPASS when frozen onefile)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", runtime_root()))
    return runtime_root()


ROOT = runtime_root()
HEARTBEAT = ROOT / "logs" / "decor.heartbeat.json"
LOG = ROOT / "logs" / "decor-watchdog.log"


def _set_windows_app_id() -> None:
    """Distinct taskbar / process identity (not python.exe when run from source)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "DECOR.Watchdog"
        )
    except Exception:
        pass


def _logo_candidates() -> list[Path]:
    """Possible logo paths for source runs / fallback console icon."""
    names = ("logo.ico", "logo.png")  # .ico preferred for LoadImageW
    dirs = (
        bundle_root() / "resources",
        ROOT / "resources",
        bundle_root(),
        ROOT,
    )
    out: list[Path] = []
    for d in dirs:
        for name in names:
            cand = d / name
            if cand.is_file() and cand not in out:
                out.append(cand)
    return out


def _apply_process_icon() -> None:
    """
    Apply logo to the console window (taskbar / title bar).
    Task Manager uses the PE icon embedded by PyInstaller ``icon=``.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        LR_DEFAULTSIZE = 0x0040

        hicon = None
        if getattr(sys, "frozen", False):
            hicon = shell32.ExtractIconW(0, str(Path(sys.executable)), 0)
            if hicon in (0, 1, None):
                hicon = None

        if hicon is None:
            LoadImageW = user32.LoadImageW
            LoadImageW.argtypes = [
                wintypes.HINSTANCE,
                wintypes.LPCWSTR,
                wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            LoadImageW.restype = wintypes.HANDLE
            for logo in _logo_candidates():
                h = LoadImageW(
                    None,
                    str(logo),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
                if h:
                    hicon = h
                    break

        if not hicon:
            return

        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon)
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon)
    except Exception:
        pass


_set_windows_app_id()
_apply_process_icon()


def _log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " | " + msg
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            h = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate_pid(pid: int, *, wait_s: float = 8.0) -> None:
    """Best-effort kill of a hung DECOR process before relaunch (avoid dual instances)."""
    if pid <= 0 or not _pid_alive(pid):
        return
    _log(f"terminating stale DECOR pid={pid}")
    if sys.platform == "win32":
        try:
            import ctypes

            PROCESS_TERMINATE = 0x0001
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if h:
                ctypes.windll.kernel32.TerminateProcess(h, 1)
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception as e:
            _log(f"TerminateProcess failed: {e}")
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
            except Exception as e2:
                _log(f"taskkill failed: {e2}")
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    deadline = time.time() + max(1.0, float(wait_s))
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.25)
    if _pid_alive(pid):
        _log(f"stale pid={pid} still alive after terminate attempt")


def _stale_decor_pid() -> int:
    """PID from heartbeat when process is still running but considered dead/hung."""
    if not HEARTBEAT.is_file():
        return 0
    try:
        data = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
    except Exception:
        return 0
    if data.get("clean_exit"):
        return 0
    pid = int(data.get("pid") or 0)
    if pid and _pid_alive(pid):
        return pid
    return 0


def app_alive(*, max_age_s: float, max_io_age_s: float = 120.0) -> bool:
    """
    True when DECOR is running healthily OR deliberately stopped (clean_exit).
    Watchdog must not relaunch after a user/UI clean quit.
    """
    if not HEARTBEAT.is_file():
        return False
    try:
        data = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
    except Exception:
        # Torn / unreadable file — treat as down so we can recover
        return False
    # Intentional exit: do not restart until the user (or install task) starts again
    if data.get("clean_exit"):
        return True
    if not data.get("alive", False):
        return False
    ts = float(data.get("ts") or 0)
    if time.time() - ts > max_age_s:
        return False
    pid = int(data.get("pid") or 0)
    if pid and not _pid_alive(pid):
        return False
    # GUI 心跳仍在，但设备 I/O 长时间无成功 → 视为假死，允许重启
    if "io_ok_age_s" in data:
        try:
            io_age = float(data.get("io_ok_age_s"))
        except (TypeError, ValueError):
            io_age = 0.0
        if io_age > max_io_age_s:
            return False
    return True


def find_launcher(*, prefer_exe: bool = True) -> list[str]:
    exe = ROOT / "decor.exe"
    if prefer_exe and exe.is_file():
        return [str(exe), "--autostart"]
    # Dev / source tree next to this script
    main_py = ROOT / "main.py"
    if main_py.is_file() and not getattr(sys, "frozen", False):
        py = sys.executable or "python"
        if sys.platform == "win32":
            tw = Path(py).with_name("pythonw.exe")
            if tw.is_file():
                py = str(tw)
        return [py, str(main_py), "--autostart"]
    if exe.is_file():
        return [str(exe), "--autostart"]
    raise FileNotFoundError(
        f"未找到 decor.exe（也无 main.py）。请将看门狗与主程序放在同一目录：{ROOT}"
    )


def launch(cmd: list[str]) -> None:
    _log("launch: " + " ".join(cmd))
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        kwargs["close_fds"] = True
    subprocess.Popen(cmd, cwd=str(ROOT), **kwargs)


def main() -> int:
    ap = argparse.ArgumentParser(description="DECOR watchdog (no Python needed when frozen)")
    ap.add_argument("--interval", type=float, default=30.0, help="check interval seconds")
    ap.add_argument("--stale", type=float, default=25.0, help="heartbeat max age seconds")
    ap.add_argument(
        "--io-stale",
        type=float,
        default=120.0,
        help="max seconds without successful device I/O before treating app as hung",
    )
    ap.add_argument(
        "--prefer-exe",
        action="store_true",
        default=True,
        help="prefer decor.exe (default on)",
    )
    ap.add_argument("--prefer-source", action="store_true", help="prefer main.py when developing")
    ap.add_argument("--once", action="store_true", help="single check then exit")
    args = ap.parse_args()
    prefer_exe = not args.prefer_source

    _log(f"watchdog start · frozen={getattr(sys, 'frozen', False)} · root={ROOT}")
    clean_exit_noted = False
    # When PID is still alive but heartbeat looks stale (common right after OS sleep/wake),
    # require several consecutive misses before kill+relaunch to avoid dual-instance races
    # and false positives on resume.
    stale_strikes = 0
    while True:
        if not app_alive(max_age_s=args.stale, max_io_age_s=float(args.io_stale)):
            clean_exit_noted = False
            stale_pid = _stale_decor_pid()
            if stale_pid:
                stale_strikes += 1
                if stale_strikes < 3:
                    _log(
                        f"heartbeat/io stale but pid={stale_pid} still alive · "
                        f"grace {stale_strikes}/3 (sleep-wake safe)"
                    )
                    time.sleep(max(5.0, args.interval))
                    continue
                _terminate_pid(stale_pid)
            stale_strikes = 0
            _log("app not alive · restarting")
            try:
                launch(find_launcher(prefer_exe=prefer_exe))
            except Exception as e:
                _log(f"launch failed: {e}")
            time.sleep(max(15.0, args.interval))
        else:
            stale_strikes = 0
            if not clean_exit_noted:
                try:
                    if HEARTBEAT.is_file():
                        meta = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
                        if meta.get("clean_exit"):
                            _log(
                                "app clean_exit recorded · not restarting "
                                "(start DECOR manually to resume)"
                            )
                            clean_exit_noted = True
                except Exception:
                    pass
        if args.once:
            break
        time.sleep(max(5.0, args.interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

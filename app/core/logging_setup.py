"""Logging initialization: decor.log, device-api.log, and crash hooks."""

from __future__ import annotations

import faulthandler
import logging
import sys
import threading
import traceback
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional


_LOG_DIR: Optional[Path] = None
_CRASH_HOOK_INSTALLED = False


def log_dir() -> Path:
    return _LOG_DIR or Path("logs")


# Install logging file and crash/faulthandler hooks
def setup_logging(log_dir_path: str | Path) -> logging.Logger:
    global _LOG_DIR
    path = Path(log_dir_path)
    path.mkdir(parents=True, exist_ok=True)
    _LOG_DIR = path

    logger = logging.getLogger("decor")
    if logger.handlers:
        _install_crash_hooks(path)
        return logger
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Legacy filename migration (console.log → decor.log)
    legacy = path / "console.log"
    target = path / "decor.log"
    if legacy.is_file() and not target.exists():
        try:
            legacy.rename(target)
        except OSError:
            pass

    fh = RotatingFileHandler(
        target,
        maxBytes=5_000_000,
        backupCount=8,
        encoding="utf-8",
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)

    logger.addHandler(fh)
    logger.addHandler(ch)

    api = logging.getLogger("decor.device_api")
    api.setLevel(logging.DEBUG)
    api.propagate = False
    if not api.handlers:
        af = RotatingFileHandler(
            path / "device-api.log",
            maxBytes=10_000_000,
            backupCount=10,
            encoding="utf-8",
        )
        af.setLevel(logging.DEBUG)
        af.setFormatter(
            logging.Formatter("%(asctime)s.%(msecs)03d | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        )
        api.addHandler(af)

    _install_crash_hooks(path)
    logger.info("logging ready · dir=%s", path.resolve())
    return logger


def _install_crash_hooks(path: Path) -> None:
    global _CRASH_HOOK_INSTALLED
    if _CRASH_HOOK_INSTALLED:
        return
    _CRASH_HOOK_INSTALLED = True

    fault_path = path / "decor-fault.log"
    try:
        fault_fp = open(fault_path, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=fault_fp, all_threads=True)
    except OSError:
        try:
            faulthandler.enable(all_threads=True)
        except Exception:
            pass

    def _write_crash(kind: str, exc_type, exc, tb, thread_name: str = "") -> None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        crash_file = path / f"decor-crash-{ts}.log"
        lines = [
            f"kind={kind}",
            f"time={datetime.now().isoformat(timespec='seconds')}",
            f"thread={thread_name or threading.current_thread().name}",
            "",
        ]
        if exc_type is not None:
            lines.extend(traceback.format_exception(exc_type, exc, tb))
        text = "\n".join(lines)
        try:
            crash_file.write_text(text, encoding="utf-8")
        except OSError:
            pass
        logging.getLogger("decor").error("CRASH %s\n%s", kind, text)
        _prune_crashes(path, keep=20)

    def _excepthook(exc_type, exc, tb) -> None:
        _write_crash("sys.excepthook", exc_type, exc, tb)
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _excepthook

    if hasattr(threading, "excepthook"):

        def _thread_hook(args) -> None:  # type: ignore[no-untyped-def]
            _write_crash(
                "threading.excepthook",
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
                thread_name=getattr(args.thread, "name", ""),
            )

        threading.excepthook = _thread_hook  # type: ignore[assignment]


def _prune_crashes(path: Path, keep: int = 20) -> None:
    files = sorted(path.glob("decor-crash-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass

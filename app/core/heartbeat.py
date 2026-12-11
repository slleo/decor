"""Process heartbeat for external watchdog crash detection."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QTimer

log = logging.getLogger("decor.ui")


# Periodically write to ROOT/logs/decor.heartbeat.json
class Heartbeat(QObject):

    def __init__(
        self,
        path: Path,
        parent: Optional[QObject] = None,
        *,
        io_age_provider: Optional[Callable[[], Optional[float]]] = None,
    ) -> None:
        super().__init__(parent)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._io_age_provider = io_age_provider
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.pulse)
        self._started = time.time()

    # 启动心跳定时写入
    def start(self) -> None:
        self.pulse()
        if not self._timer.isActive():
            self._timer.start()

    # 停止心跳并写入退出标记
    def stop(self, *, clean: bool = True) -> None:
        self._timer.stop()
        try:
            self._atomic_write(self._payload(alive=False, clean_exit=bool(clean)))
        except OSError as e:
            log.debug("heartbeat stop write: %s", e)

    def pulse(self) -> None:
        try:
            self._atomic_write(self._payload(alive=True, clean_exit=False))
        except OSError as e:
            log.debug("heartbeat: %s", e)

    def _atomic_write(self, payload: dict) -> None:
        # 临时文件+替换，避免看门狗读到半截 JSON
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self.path)

    def _payload(self, *, alive: bool, clean_exit: bool) -> dict:
        data = {
            "alive": alive,
            "clean_exit": clean_exit,
            "pid": os.getpid(),
            "ts": time.time(),
            "iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "uptime_s": round(time.time() - self._started, 1),
        }
        if self._io_age_provider is not None:
            try:
                age = self._io_age_provider()
            except Exception:
                age = None
            if age is not None:
                data["io_ok_age_s"] = round(float(age), 1)
        return data


# 心跳是否过期（缺失/崩溃/时间戳过旧；clean_exit 除外）
def heartbeat_stale(path: Path, *, max_age_s: float = 20.0) -> bool:
    try:
        if not path.is_file():
            return True
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("clean_exit"):
            return False
        if not data.get("alive", False):
            return True
        ts = float(data.get("ts") or 0)
        return (time.time() - ts) > max_age_s
    except Exception:
        return True

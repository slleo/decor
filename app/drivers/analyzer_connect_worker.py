from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from app.drivers.analyzer import AnalyzerDriver, FindHit
from app.drivers.csstudio_reg import Cs100mComNotRegisteredError


# 后台搜索 CS100M，避免阻塞 UI 线程
class AnalyzerConnectWorker(QThread):

    succeeded = Signal(object)  # FindHit
    failed = Signal(str)
    need_register = Signal(str)

    def __init__(self, name: str, prefer_com: bool, parent=None) -> None:
        super().__init__(parent)
        self._name = name
        self._prefer_com = prefer_com

    def run(self) -> None:
        try:
            hit: FindHit = AnalyzerDriver.discover(self._name, self._prefer_com)
            self.succeeded.emit(hit)
        except Cs100mComNotRegisteredError as e:
            self.need_register.emit(str(e))
        except Exception as e:
            self.failed.emit(str(e))

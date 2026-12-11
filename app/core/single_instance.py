"""Ensure only one DECOR GUI process occupies devices/ports."""

from __future__ import annotations

import logging
import sys
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

log = logging.getLogger("decor.ui")

# Local socket name (unique per user session on Windows)
SERVER_NAME = "DECOR.WorkflowEngine.SingleInstance.v1"
_ACTIVATE = b"ACTIVATE\n"


# 主实例监听；次实例通知后退出
class SingleInstanceGate(QObject):

    activate_requested = Signal()

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._server: Optional[QLocalServer] = None
        self._activate_busy = False


    def acquire_or_signal(self) -> bool:
        if self._ping_existing():
            return False
        return self._listen()

    def _ping_existing(self) -> bool:
        sock = QLocalSocket()
        sock.connectToServer(SERVER_NAME)
        if not sock.waitForConnected(400):
            sock.abort()
            return False
        # 次进程通常有前台权限，允许主窗口 SetForegroundWindow
        _allow_any_set_foreground()
        sock.write(_ACTIVATE)
        sock.flush()
        sock.waitForBytesWritten(400)
        sock.disconnectFromServer()
        if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            sock.waitForDisconnected(400)
        log.info("another instance is running · sent activate")
        return True

    def _listen(self) -> bool:
        # 崩溃后残留服务端
        QLocalServer.removeServer(SERVER_NAME)
        server = QLocalServer(self)
        if not server.listen(SERVER_NAME):
            # 竞态：另一实例先启动，再 ping 一次
            log.warning("listen failed: %s", server.errorString())
            if self._ping_existing():
                return False
            return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        return True

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            sock.setProperty("_cm_handled", False)
            sock.readyRead.connect(lambda s=sock: self._on_ready(s))
            # 部分客户端在 readyRead 连接前就写入
            if sock.bytesAvailable():
                self._on_ready(sock)
            else:
                # 短暂等待，避免对端断开前漏收 ACTIVATE
                if sock.waitForReadyRead(300):
                    self._on_ready(sock)

    def _on_ready(self, sock: QLocalSocket) -> None:
        if sock.property("_cm_handled"):
            return
        sock.setProperty("_cm_handled", True)
        try:
            if sock.bytesAvailable() == 0:
                sock.waitForReadyRead(200)
            data = bytes(sock.readAll()).decode("utf-8", errors="ignore")
        except Exception:
            data = ""
        finally:
            try:
                sock.disconnectFromServer()
            except Exception:
                pass
            sock.deleteLater()
        if "ACTIVATE" in data.upper():
            self._emit_activate()

    def _emit_activate(self) -> None:
        # 防抖：快速双击 / 重复 readyRead
        if self._activate_busy:
            return
        self._activate_busy = True
        try:
            self.activate_requested.emit()
        finally:
            QTimer.singleShot(400, self._clear_activate_busy)

    def _clear_activate_busy(self) -> None:
        self._activate_busy = False


def _allow_any_set_foreground() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ASFW_ANY = 0xFFFFFFFF
        ctypes.windll.user32.AllowSetForegroundWindow(ASFW_ANY)
    except Exception as e:
        log.debug("AllowSetForegroundWindow: %s", e)


def force_window_foreground(win) -> None:
    """Restore window (including from tray) and force it to the foreground on Windows."""
    try:
        if hasattr(win, "restore_from_tray"):
            win.restore_from_tray()
        else:
            win.showNormal()
            win.raise_()
            win.activateWindow()
    except Exception:
        pass

    app = QApplication.instance()
    if app is not None:
        app.processEvents()

    # 延迟 Win32 置顶，等 Qt 完成 show/restore
    QTimer.singleShot(0, lambda w=win: _win32_force_foreground(w))
    QTimer.singleShot(120, lambda w=win: _win32_force_foreground(w))


def _win32_force_foreground(win) -> None:
    if sys.platform != "win32":
        return
    try:
        if not win.isVisible():
            win.showNormal()
        win.raise_()
        win.activateWindow()

        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        hwnd = int(win.winId())
        if not hwnd:
            return

        SW_RESTORE = 9
        SW_SHOW = 5
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040
        SWP_FLAGS = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW

        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)

        # 附着前台线程，使 SetForegroundWindow 可用
        fg = user32.GetForegroundWindow()
        tid_fg = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        tid_self = user32.GetWindowThreadProcessId(hwnd, None)
        tid_cur = kernel32.GetCurrentThreadId()
        attached_fg = False
        attached_self = False
        if tid_fg and tid_fg != tid_cur:
            attached_fg = bool(user32.AttachThreadInput(tid_fg, tid_cur, True))
        if tid_self and tid_self != tid_cur:
            attached_self = bool(user32.AttachThreadInput(tid_self, tid_cur, True))

        user32.BringWindowToTop(hwnd)
        # 短暂 TOPMOST 可突破 AttachThreadInput 失败时的 z-order 停滞
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)
        user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)

        if attached_self:
            user32.AttachThreadInput(tid_self, tid_cur, False)
        if attached_fg:
            user32.AttachThreadInput(tid_fg, tid_cur, False)

        # 仍未前台时再试一次
        if user32.GetForegroundWindow() != hwnd:
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)
            user32.SetForegroundWindow(hwnd)
            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS)
    except Exception as e:
        log.debug("force_foreground: %s", e)
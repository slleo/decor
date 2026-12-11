from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget

from app.core.models import ConnState, WorkState
from app.i18n import Translator, tr


# 连接成功：绿色；其余：灰色（按用户要求的二元状态）
_OK_STATES = {ConnState.ONLINE, ConnState.BUSY, ConnState.DEGRADED}
_GREEN = "#2a9d8f"
_GRAY = "#8a9aaa"

_CONN_LABEL_KEYS = {
    ConnState.DISCONNECTED: "status.disconnected",
    ConnState.CONNECTING: "status.connecting",
    ConnState.ONLINE: "status.connected",
    ConnState.DEGRADED: "status.degraded",
    ConnState.OFFLINE: "status.offline",
    ConnState.ERROR: "status.error",
    ConnState.BUSY: "status.busy",
}


class StatusPill(QWidget):
    def __init__(self, title_key: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("statusPill")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMaximumHeight(28)
        self._title_key = title_key

        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 8, 2)
        lay.setSpacing(4)

        self.dot = QLabel("●")
        self.dot.setFixedWidth(10)
        self.dot.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title = QLabel(tr(title_key))
        self.title.setStyleSheet("font-weight: 700; font-size: 10px;")
        self.state = QLabel(tr("status.disconnected"))
        self.state.setObjectName("muted")
        self.state.setStyleSheet("font-size: 9px;")

        lay.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.title, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.state, 0, Qt.AlignmentFlag.AlignVCenter)

        self.apply(ConnState.DISCONNECTED, WorkState.IDLE, "")
        
        Translator.instance().language_changed.connect(self._on_language_changed)
    
    def _on_language_changed(self, code: str) -> None:
        """Update text when language changes."""
        self.title.setText(tr(self._title_key))

    def apply(
        self,
        conn: ConnState,
        work: WorkState,
        message: str = "",
        latency_ms=None,
        *,
        device_id: str = "",
        detail: dict | None = None,
    ) -> None:
        ok = conn in _OK_STATES
        color = _GREEN if ok else _GRAY
        cname_key = _CONN_LABEL_KEYS.get(conn, "status.unknown")
        cname = tr(cname_key)
        self.dot.setStyleSheet(f"color:{color}; font-size:11px;")
        self.title.setStyleSheet(
            f"font-weight: 700; font-size: 10px; color: {color};"
        )
        self.state.setStyleSheet(f"font-size: 9px; color: {color};")
        # 仅在连通且测得真实 RTT 时显示延迟（避免本地 0ms 误导）
        lat = ""
        if ok and latency_ms is not None and latency_ms > 0:
            lat = f" {latency_ms:.0f}ms" if latency_ms >= 1 else f" {latency_ms:.1f}ms"
        work_bit = self._work_brief(device_id, conn, work, detail or {}, message)
        if ok and work_bit:
            self.state.setText(f"{work_bit}{lat}")
        else:
            self.state.setText(f"{cname}{lat}")
        tip = message or cname
        if work_bit and work_bit not in tip:
            tip = f"{work_bit}\n{tip}"
        if latency_ms is not None and latency_ms > 0:
            tip += f"\n{tr('status.latency')} {latency_ms:.1f} ms"
        self.setToolTip(tip)
        self.setProperty("connected", "true" if ok else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    @staticmethod
    def _work_brief(
        device_id: str,
        conn: ConnState,
        work: WorkState,
        detail: dict,
        message: str,
    ) -> str:
        if conn not in _OK_STATES:
            return ""
        if device_id == "analyzer":
            if work == WorkState.PAUSED:
                return tr("work.paused")
            if work == WorkState.RUNNING or conn == ConnState.BUSY:
                return tr("work.running")
            return tr("work.idle")
        if device_id == "ctd":
            if work == WorkState.RUNNING or conn == ConnState.BUSY:
                return tr("work.monitoring")
            return tr("work.idle")
        if device_id == "motor":
            if work == WorkState.FAULT:
                return tr("work.fault")
            if work == WorkState.RUNNING or conn == ConnState.BUSY:
                return tr("work.moving")
            return tr("work.idle")
        if device_id == "relay":
            n = detail.get("on_count")
            if n is None:
                if ("ON" in (message or "").upper() or "开" in (message or "")) and "/" in (message or ""):
                    try:
                        return message.split("·")[-1].strip()[:12]
                    except Exception:
                        pass
                return tr("work.online")
            return tr("work.on_n").format(n=int(n))
        if work == WorkState.RUNNING or conn == ConnState.BUSY:
            return tr("work.busy")
        return tr("work.online")

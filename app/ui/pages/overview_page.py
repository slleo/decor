from __future__ import annotations

from collections import deque
from typing import Deque

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.models import ConnState, DeviceStatus, WorkState
from app.i18n import Translator, tr
from app.ui.widgets.page_header import make_page_header, update_page_header


_DEVICE_ORDER = ("analyzer", "ctd", "motor", "relay")
_DEVICE_KEYS = {
    "analyzer": "device.analyzer",
    "motor": "device.motor",
    "relay": "device.relay",
    "ctd": "device.ctd",
}
_HINT_KEYS = {
    "analyzer": "overview.hint.analyzer",
    "ctd": "overview.hint.ctd",
    "motor": "overview.hint.motor",
    "relay": "overview.hint.relay",
}
_SERIES_COLORS = {
    "analyzer": "#4ea8de",
    "motor": "#e09f3e",
    "relay": "#2a9d8f",
    "ctd": "#5b9bd5",
}


def _chip_style(bg: str, fg: str = "#ffffff") -> str:
    return (
        f"background-color:{bg}; color:{fg}; border:none; border-radius:10px; "
        f"padding:2px 8px; font-size:11px; font-weight:700; min-height:18px;"
    )


class OverviewPage(QWidget):
    HISTORY = 40

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._device_name_labels: dict[str, QLabel] = {}
        self._hint_labels: dict[str, QLabel] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 6, 4)
        root.setSpacing(8)

        self.page_header = make_page_header(
            tr("overview.title"),
            tr("overview.subtitle"),
            icon_name="view-dashboard-outline",
        )
        root.addWidget(self.page_header)

        grid = QGridLayout()
        grid.setSpacing(8)
        self.cards: dict[str, QLabel] = {}
        self._chips: dict[str, QLabel] = {}
        self._card_frames: dict[str, QFrame] = {}
        for i, key in enumerate(_DEVICE_ORDER):
            card = QFrame()
            card.setObjectName("card")
            card.setMinimumHeight(68)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(8)
            rail = QFrame()
            rail.setObjectName("accentRail")
            rail.setFixedWidth(3)
            cl.addWidget(rail)
            text = QVBoxLayout()
            text.setSpacing(2)
            top = QHBoxLayout()
            h = QLabel(tr(_DEVICE_KEYS[key]))
            h.setStyleSheet("font-size:13px; font-weight:700;")
            self._device_name_labels[key] = h
            chip = QLabel(tr("overview.chip.disconnected"))
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            chip.setStyleSheet(_chip_style("#6b7c8a"))
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.mousePressEvent = lambda _ev, k=key: self._on_badge_click(k)
            top.addWidget(h)
            top.addStretch(1)
            top.addWidget(chip, 0, Qt.AlignmentFlag.AlignTop)
            body_lbl = QLabel(tr(_HINT_KEYS[key]))
            body_lbl.setObjectName("sectionSub")
            body_lbl.setWordWrap(True)
            self._hint_labels[key] = body_lbl
            text.addLayout(top)
            text.addWidget(body_lbl)
            cl.addLayout(text, 1)
            self.cards[key] = body_lbl
            self._chips[key] = chip
            self._card_frames[key] = card
            grid.addWidget(card, i // 2, i % 2)
        root.addLayout(grid)

        self._probe_box = QGroupBox(tr("overview.device_status"))
        pl = QVBoxLayout(self._probe_box)
        pl.setContentsMargins(8, 10, 8, 8)
        pl.setSpacing(6)

        stage_row = QHBoxLayout()
        stage_row.setSpacing(6)
        self.lbl_cycle = QLabel(tr("overview.probe_stage"))
        self.lbl_cycle.setObjectName("muted")
        stage_row.addWidget(self.lbl_cycle, 0, Qt.AlignmentFlag.AlignVCenter)
        stage_row.addStretch(1)
        self._stage_labels: dict[str, QLabel] = {}
        for key in _DEVICE_ORDER:
            lab = QLabel(tr(_DEVICE_KEYS[key]))
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lab.setFixedHeight(22)
            lab.setMaximumWidth(72)
            lab.setMinimumWidth(52)
            lab.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            # 初始样式：analyzer 激活（绿色背景），其他非激活（边框）
            if key == "analyzer":
                lab.setStyleSheet(
                    "font-size:11px; font-weight:700; padding:1px 6px; border-radius:6px;"
                    "background-color:#4ea8de !important; color:#0b1520 !important; border:none !important;"
                )
            else:
                c = _SERIES_COLORS[key]
                lab.setStyleSheet(
                    f"font-size:11px; padding:1px 6px; border-radius:6px;"
                    f"color:{c} !important; border:1px solid {c} !important; background-color:transparent !important;"
                )
            self._stage_labels[key] = lab
            stage_row.addWidget(lab, 0, Qt.AlignmentFlag.AlignVCenter)
        pl.addLayout(stage_row)

        pg.setConfigOptions(antialias=True)
        self.plot = pg.PlotWidget()
        self.plot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.plot.setMinimumHeight(120)
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("left", tr("overview.latency_chart"), units="ms")
        self.plot.setLabel("bottom", tr("overview.samples"))
        self.plot.addLegend(offset=(8, 8))
        self._curves: dict[str, pg.PlotDataItem] = {}
        self._hist: dict[str, Deque[float]] = {}
        for key in _DEVICE_ORDER:
            self._hist[key] = deque(maxlen=self.HISTORY)
            pen = pg.mkPen(_SERIES_COLORS[key], width=2)
            self._curves[key] = self.plot.plot([], [], pen=pen, name=tr(_DEVICE_KEYS[key]))
        pl.addWidget(self.plot, 1)

        self._tip_label = QLabel(tr("overview.tip"))
        self._tip_label.setObjectName("sectionSub")
        self._tip_label.setWordWrap(True)
        pl.addWidget(self._tip_label)

        root.addWidget(self._probe_box, 1)

        self._active_probe = "analyzer"
        self._theme = "dark"
        self.apply_theme("dark")

        Translator.instance().language_changed.connect(self._on_language_changed)

    def _on_language_changed(self, _code: str) -> None:
        update_page_header(self.page_header, tr("overview.title"), tr("overview.subtitle"))
        self._probe_box.setTitle(tr("overview.device_status"))
        self._tip_label.setText(tr("overview.tip"))
        self.lbl_cycle.setText(tr("overview.probe_stage"))
        for key in _DEVICE_ORDER:
            self._device_name_labels[key].setText(tr(_DEVICE_KEYS[key]))
            self._hint_labels[key].setText(tr(_HINT_KEYS[key]))
            self._stage_labels[key].setText(tr(_DEVICE_KEYS[key]))
        for key in _DEVICE_ORDER:
            self._curves[key].opts["name"] = tr(_DEVICE_KEYS[key])
        self._refresh_stage_highlight()

    def update_status(self, device_id: str, st: DeviceStatus) -> None:
        if device_id not in self._chips:
            return

        chip = self._chips[device_id]
        body = self.cards[device_id]
        work_line = self._work_summary(device_id, st)
        hint = tr(_HINT_KEYS.get(device_id, "overview.hint.analyzer"))
        body.setText(f"{hint}\n{work_line}\n{st.message or ''}")

        lat = ""
        if st.latency_ms is not None and st.latency_ms > 0:
            lat = f" {st.latency_ms / 1000:.2f}s"

        if st.conn == ConnState.DISCONNECTED:
            chip.setText(tr("overview.chip.disconnected"))
            chip.setStyleSheet(_chip_style("#6b7c8a"))
        elif st.conn == ConnState.CONNECTING:
            chip.setText(tr("overview.chip.connecting"))
            chip.setStyleSheet(_chip_style("#c9a227", "#1a1200"))
        elif st.conn in (ConnState.OFFLINE, ConnState.ERROR):
            chip.setText(f"{tr('overview.chip.error')}{lat}")
            chip.setStyleSheet(_chip_style("#c1121f"))
        elif st.conn == ConnState.DEGRADED:
            chip.setText(f"{tr('overview.chip.degraded')}{lat}")
            chip.setStyleSheet(_chip_style("#e09f3e", "#1a1200"))
        else:
            label, style = self._work_chip(device_id, st, lat)
            chip.setText(label)
            chip.setStyleSheet(style)

        if st.latency_ms is not None and st.conn not in (
            ConnState.DISCONNECTED,
            ConnState.CONNECTING,
        ):
            self._hist[device_id].append(float(st.latency_ms))
            ys = list(self._hist[device_id])
            self._curves[device_id].setData(list(range(len(ys))), ys)

    @staticmethod
    def _work_summary(device_id: str, st: DeviceStatus) -> str:
        if st.conn in (ConnState.DISCONNECTED, ConnState.CONNECTING):
            return ""
        work = st.work
        if device_id == "analyzer":
            if work == WorkState.PAUSED:
                return tr("overview.work.analyzer.paused")
            if work == WorkState.RUNNING or st.conn == ConnState.BUSY:
                return tr("overview.work.analyzer.running")
            return tr("overview.work.analyzer.idle")
        if device_id == "ctd":
            if work == WorkState.RUNNING or st.conn == ConnState.BUSY:
                return tr("overview.work.ctd.running")
            return tr("overview.work.ctd.idle")
        if device_id == "motor":
            if work == WorkState.RUNNING or st.conn == ConnState.BUSY:
                return tr("overview.work.motor.running")
            if work == WorkState.FAULT:
                return tr("overview.work.motor.fault")
            return tr("overview.work.motor.idle")
        if device_id == "relay":
            n = int(st.detail.get("on_count", -1))
            if n < 0:
                return tr("overview.work.relay.pending")
            if n > 0:
                return tr("overview.work.relay.on").format(n=n)
            return tr("overview.work.relay.off")
        return work.value if hasattr(work, "value") else str(work)

    @staticmethod
    def _work_chip(device_id: str, st: DeviceStatus, lat: str) -> tuple[str, str]:
        work = st.work
        busy_style = _chip_style("#3d8fd1")
        idle_style = _chip_style("#2a9d8f")
        pause_style = _chip_style("#c9a227", "#1a1200")
        fault_style = _chip_style("#c1121f")

        if device_id == "analyzer":
            if work == WorkState.PAUSED:
                return f"{tr('overview.chip.paused')}{lat}", pause_style
            if work == WorkState.RUNNING or st.conn == ConnState.BUSY:
                return f"{tr('overview.chip.running')}{lat}", busy_style
            return f"{tr('overview.chip.idle')}{lat}", idle_style
        if device_id == "ctd":
            if work == WorkState.RUNNING or st.conn == ConnState.BUSY:
                return f"{tr('overview.chip.sampling')}{lat}", busy_style
            return f"{tr('overview.chip.idle')}{lat}", idle_style
        if device_id == "motor":
            if work == WorkState.FAULT:
                return f"{tr('overview.chip.fault')}{lat}", fault_style
            if work == WorkState.RUNNING or st.conn == ConnState.BUSY:
                return f"{tr('overview.chip.moving')}{lat}", busy_style
            return f"{tr('overview.chip.idle')}{lat}", idle_style
        if device_id == "relay":
            n = int(st.detail.get("on_count", 0))
            if n > 0:
                return tr("overview.chip.on").format(n=n) + lat, busy_style
            return f"{tr('overview.chip.off')}{lat}", idle_style
        if st.conn == ConnState.BUSY:
            return f"{tr('status.busy')}{lat}", busy_style
        return f"{tr('overview.chip.idle')}{lat}", idle_style

    def _refresh_stage_highlight(self) -> None:
        cur = tr(_DEVICE_KEYS.get(self._active_probe, "device.analyzer"))
        self.lbl_cycle.setText(tr("overview.current_probe").format(device=cur))
        for key, lab in self._stage_labels.items():
            active = key == self._active_probe
            c = _SERIES_COLORS[key]
            if active:
                # 使用 inline stylesheet 配合 !important 确保样式不被覆盖
                lab.setStyleSheet(
                    "font-size:11px; font-weight:700; padding:1px 6px; border-radius:6px;"
                    "background-color:#4ea8de !important; color:#0b1520 !important; border:none !important;"
                )
            else:
                lab.setStyleSheet(
                    f"font-size:11px; padding:1px 6px; border-radius:6px;"
                    f"color:{c} !important; border:1px solid {c} !important; background-color:transparent !important;"
                )

    def _on_badge_click(self, device_id: str) -> None:
        """Switch the active probe highlight when user clicks a badge chip."""
        if device_id in _DEVICE_ORDER:
            self._active_probe = device_id
            self._refresh_stage_highlight()

    def apply_theme(self, theme: str) -> None:
        self._theme = theme
        dark = theme != "light"
        bg = "#0a1520" if dark else "#ffffff"
        axis = "#9bb0c4" if dark else "#5a6f82"
        self.plot.setBackground(bg)
        self.plot.getAxis("left").setPen(axis)
        self.plot.getAxis("bottom").setPen(axis)
        self.plot.getAxis("left").setTextPen(axis)
        self.plot.getAxis("bottom").setTextPen(axis)
        self._refresh_stage_highlight()

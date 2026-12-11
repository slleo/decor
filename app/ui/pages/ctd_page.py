from __future__ import annotations
from app.i18n import Translator, tr

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.port_match import combo_selected_port, fill_port_combo
from app.ui import icons as ic
from app.ui.widgets.busy_button import BusyButton, polish_object_name
from app.ui.widgets.page_header import make_page_header, update_page_header


class CtdPage(QWidget):
    request_connect = Signal(str, int)
    request_disconnect = Signal()
    ports_refresh = Signal()
    scan = Signal()
    monitor_start = Signal()
    monitor_stop = Signal()
    send_cmd = Signal(str)
    run_mode_changed = Signal(str)  # manual | auto

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._busy_conn: BusyButton | None = None
        self._busy_refresh: BusyButton | None = None
        self._link_active = False
        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)
        self.page_header = make_page_header(
            "CTD · AML-3 / AML-6 XC",
            tr("ctd.subtitle"),
            icon_name="waves",
        )
        root.addWidget(self.page_header)

        conn = QGroupBox(tr("button.connect"))
        cl = QHBoxLayout(conn)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.baud.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for rate in (9600, 19200, 38400, 57600, 115200, 230400):
            self.baud.addItem(str(rate), rate)
        self.baud.setCurrentIndex(self.baud.findData(115200))
        self.baud.setFixedWidth(96)
        self.run_mode = QComboBox()
        self.run_mode.addItem(tr("ctd.manual_run"), "manual")
        self.run_mode.addItem(tr("ctd.auto_run"), "auto")
        self.run_mode.setCurrentIndex(0)
        self.run_mode.setMinimumWidth(110)
        self.run_mode.setToolTip(
            tr("ctd.run_mode_tip.manual")
            + "\n" + tr("ctd.run_mode_tip.auto")
        )
        self.btn_refresh = QPushButton(tr("button.refresh_port"))
        self.btn_conn = QPushButton(tr("button.connect"))
        self.btn_disc = QPushButton(tr("button.disconnect"))
        cl.addWidget(QLabel(tr("label.port")))
        cl.addWidget(self.port, 1)
        cl.addWidget(QLabel(tr("label.baud")))
        cl.addWidget(self.baud)
        cl.addWidget(QLabel(tr("ctd.run_mode")))
        cl.addWidget(self.run_mode)
        cl.addWidget(self.btn_refresh)
        cl.addWidget(self.btn_conn)
        cl.addWidget(self.btn_disc)
        root.addWidget(conn)

        ops = QGroupBox(tr("ctd.sampling"))
        ol = QHBoxLayout(ops)
        self.btn_scan = QPushButton("SCAN")
        self.btn_mon = QPushButton("MONITOR")
        self.btn_stop = QPushButton(tr("ctd.stop_monitor"))
        ol.addWidget(self.btn_scan)
        ol.addWidget(self.btn_mon)
        ol.addWidget(self.btn_stop)
        ol.addStretch(1)
        root.addWidget(ops)
        self._monitor_active = False
        self._theme = "dark"

        mid = QHBoxLayout()
        table_box = QGroupBox(tr("ctd.realtime"))
        tl = QVBoxLayout(table_box)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("ctd.param"), tr("label.value")])
        self.table.horizontalHeader().setStretchLastSection(True)
        tl.addWidget(self.table)
        mid.addWidget(table_box, 1)

        term = QGroupBox(tr("ctd.advanced_cmd"))
        ter_l = QVBoxLayout(term)
        self.cmd = QLineEdit()
        self.cmd.setPlaceholderText(tr("ctd.cli_placeholder"))
        row = QHBoxLayout()
        self.btn_send = QPushButton(tr("button.send"))
        self.btn_send.setObjectName("primaryBtn")
        row.addWidget(self.cmd, 1)
        row.addWidget(self.btn_send)
        self.term = QPlainTextEdit()
        self.term.setReadOnly(True)
        # Bound history so long-running MONITOR / repeated CLI cannot balloon RAM
        self.term.setMaximumBlockCount(2000)
        ter_l.addLayout(row)
        ter_l.addWidget(self.term)
        mid.addWidget(term, 1)
        root.addLayout(mid, 1)

        self._busy_conn = BusyButton(
            self.btn_conn, idle_text=tr("button.connect"), idle_icon="connection", idle_color="fg"
        )
        self._busy_refresh = BusyButton(
            self.btn_refresh, idle_text=tr("button.refresh_port"), idle_icon="refresh", idle_color="fg"
        )
        self.btn_refresh.clicked.connect(self.ports_refresh.emit)
        self.btn_conn.clicked.connect(self._emit_connect)
        self.btn_disc.clicked.connect(self.request_disconnect.emit)
        self.btn_scan.clicked.connect(self.scan.emit)
        self.btn_mon.clicked.connect(self.monitor_start.emit)
        self.btn_stop.clicked.connect(self.monitor_stop.emit)
        self.btn_send.clicked.connect(lambda: self.send_cmd.emit(self.cmd.text().strip()))
        self.cmd.returnPressed.connect(lambda: self.send_cmd.emit(self.cmd.text().strip()))
        self.run_mode.currentIndexChanged.connect(self._emit_run_mode)
        self.refresh_ports()
        self.apply_action_icons("dark")
        self._sync_ops_for_mode()

    def apply_action_icons(self, theme: str) -> None:
        self._theme = theme
        if self._busy_conn:
            self._busy_conn.set_theme(theme)
        if self._busy_refresh:
            self._busy_refresh.set_theme(theme)
        self.btn_disc.setIcon(ic.icon("link-off", "fg", theme))
        self.btn_scan.setIcon(ic.icon("magnify", "fg", theme))
        mon_color = "primary" if self._monitor_active else "fg"
        stop_color = "danger" if self._monitor_active else "fg"
        self.btn_mon.setIcon(ic.icon("broadcast", mon_color, theme))
        self.btn_stop.setIcon(ic.icon("stop", stop_color, theme))
        self.btn_send.setIcon(ic.icon("send", "primary", theme))

    def set_monitor_active(self, active: bool) -> None:
        """Only light MONITOR (green) / 停止 (red) while monitoring."""
        active = bool(active)
        if active == self._monitor_active:
            self._sync_ops_for_mode()
            return
        self._monitor_active = active
        polish_object_name(self.btn_mon, "primaryBtn" if active else "")
        polish_object_name(self.btn_stop, "dangerBtn" if active else "")
        self.apply_action_icons(self._theme)
        self._sync_ops_for_mode()

    def run_mode_value(self) -> str:
        data = self.run_mode.currentData()
        return str(data or "manual")

    def set_run_mode(self, mode: str) -> None:
        mode = "auto" if str(mode or "").strip().lower() in (
            "auto",
            "automatic",
            "monitor",
            tr("ctd.auto"),
            tr("ctd.auto_run"),
        ) else "manual"
        idx = self.run_mode.findData(mode)
        if idx < 0:
            idx = 0
        if self.run_mode.currentIndex() == idx:
            self._sync_ops_for_mode()
            return
        self.run_mode.blockSignals(True)
        try:
            self.run_mode.setCurrentIndex(idx)
        finally:
            self.run_mode.blockSignals(False)
        self._sync_ops_for_mode()

    def _emit_run_mode(self, *_args) -> None:
        self._sync_ops_for_mode()
        self.run_mode_changed.emit(self.run_mode_value())

    def _sync_ops_for_mode(self) -> None:
        """Auto mode owns MONITOR start; SCAN remains available."""
        auto = self.run_mode_value() == "auto"
        self.btn_mon.setEnabled(not auto)
        # Allow stop while monitoring even in auto (or switch to manual first)
        self.btn_stop.setEnabled(True)
        if auto:
            self.btn_mon.setToolTip(tr("ctd.btn_mon_tip.auto"))
            self.btn_stop.setToolTip(tr("ctd.btn_stop_tip"))
        else:
            self.btn_mon.setToolTip("")
            self.btn_stop.setToolTip("")

    def _baud_value(self) -> int:
        data = self.baud.currentData()
        if data is not None:
            return int(data)
        text = (self.baud.currentText() or "").strip()
        try:
            return int(text)
        except ValueError:
            return 115200

    def set_baud(self, baud: int) -> None:
        baud = int(baud)
        idx = self.baud.findData(baud)
        if idx >= 0:
            self.baud.setCurrentIndex(idx)
        else:
            self.baud.setEditText(str(baud))

    def _emit_connect(self) -> None:
        if not self.btn_conn.isEnabled():
            return
        self.request_connect.emit(combo_selected_port(self.port), int(self._baud_value()))

    def set_connecting(self, busy: bool) -> None:
        if self._busy_conn:
            self._busy_conn.set_busy(busy)
        self.btn_disc.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.baud.setEnabled(not busy)
        self.run_mode.setEnabled(not busy)
        if self._busy_refresh and not self._busy_refresh.busy:
            self.btn_refresh.setEnabled(not busy)

    def set_link_active(self, active: bool) -> None:
        active = bool(active)
        if active == self._link_active:
            return
        self._link_active = active
        polish_object_name(self.btn_conn, "primaryBtn" if active else "")
        if self._busy_conn:
            self._busy_conn.set_idle_style(
                color="primary" if active else "fg",
                text=tr("status.connected") if active else tr("button.connect"),
            )

    def set_refresh_busy(self, busy: bool) -> None:
        if self._busy_refresh:
            self._busy_refresh.set_busy(busy)
        if self._busy_conn and not self._busy_conn.busy:
            self.btn_conn.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.baud.setEnabled(not busy)
        self.run_mode.setEnabled(not busy)

    def refresh_ports(self, preferred: str = "") -> None:
        fill_port_combo(self.port, preferred=preferred, include_auto=False)
        self.port.setEditable(True)

    def apply_smart_port(self, device: str, reason: str = "", baud: int | None = None) -> None:
        if not device:
            return
        idx = self.port.findData(device)
        if idx >= 0:
            self.port.setCurrentIndex(idx)
        elif self.port.isEditable():
            self.port.setEditText(device)
        if baud:
            self.set_baud(int(baud))
        elif device:
            self.set_baud(115200)

    def set_scan(self, data: dict[str, str]) -> None:
        self.table.setRowCount(0)
        for k, v in data.items():
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(k))
            self.table.setItem(r, 1, QTableWidgetItem(v))

    def append_term(self, text: str) -> None:
        self.term.appendPlainText(text)

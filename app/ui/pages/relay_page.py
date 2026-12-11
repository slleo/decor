from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.port_match import combo_selected_port, fill_port_combo
from app.i18n import Translator, tr
from app.drivers.relay import (
    CMD_ALL_CLOSE,
    CMD_ALL_OPEN,
    CMD_CLOSE,
    CMD_DELAY,
    CMD_INTERLOCK,
    CMD_JOG,
    CMD_LATCH,
    CMD_OPEN,
)
from app.ui import icons as ic
from app.ui.widgets.busy_button import BusyButton, polish_object_name
from app.ui.widgets.page_header import make_page_header, update_page_header


class RelayPage(QWidget):
    request_connect = Signal(str, int, int)
    request_disconnect = Signal()
    ports_refresh = Signal()
    channel_action = Signal(int, int, int)
    all_action = Signal(int)
    refresh_status = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._mode = CMD_OPEN
        self.buttons: list[QPushButton] = []
        self._busy_conn: BusyButton | None = None
        self._busy_refresh: BusyButton | None = None
        self._link_active = False

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(6)
        self.page_header = make_page_header(
            tr("relay.title"),
            tr("relay.subtitle"),
            icon_name="electric-switch",
        )
        root.addWidget(self.page_header)


        conn = QGroupBox(tr("group.connection"))
        cl = QHBoxLayout(conn)
        cl.setContentsMargins(8, 6, 8, 6)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.baud.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        for rate in (4800, 9600, 19200, 38400, 57600, 115200):
            self.baud.addItem(str(rate), rate)
        self.baud.setCurrentIndex(self.baud.findData(9600))
        self.baud.setFixedWidth(88)
        self.slave = QSpinBox()
        self.slave.setRange(1, 247)
        self.slave.setValue(2)
        self.slave.setFixedWidth(72)
        self.slave.setToolTip(tr("relay.slave_tip"))
        self.btn_conn = QPushButton(tr("button.connect"))
        self.btn_disc = QPushButton(tr("button.disconnect"))
        self.btn_refresh = QPushButton(tr("button.refresh_port"))
        cl.addWidget(QLabel(tr("label.port")))
        cl.addWidget(self.port, 1)
        cl.addWidget(QLabel(tr("label.baud")))
        cl.addWidget(self.baud)
        cl.addWidget(QLabel(tr("label.address")))
        cl.addWidget(self.slave)
        cl.addWidget(self.btn_refresh)
        cl.addWidget(self.btn_conn)
        cl.addWidget(self.btn_disc)
        root.addWidget(conn)


        mid = QHBoxLayout()
        mid.setSpacing(8)

        ops = QGroupBox(tr("group.control"))
        ol = QHBoxLayout(ops)
        ol.setContentsMargins(8, 6, 8, 6)
        ol.setSpacing(6)
        self.btn_all_on = QPushButton(tr("relay.all_on"))
        self.btn_all_off = QPushButton(tr("relay.all_off"))
        self.btn_refresh_st = QPushButton(tr("relay.refresh_state"))
        for b in (self.btn_all_on, self.btn_all_off, self.btn_refresh_st):
            b.setMaximumHeight(28)
            ol.addWidget(b)
        ol.addStretch(1)
        mid.addWidget(ops, 1)

        mode = QGroupBox(tr("relay.mode"))
        ml = QHBoxLayout(mode)
        ml.setContentsMargins(8, 6, 8, 6)
        ml.setSpacing(4)
        self.mode_btns: dict[int, QPushButton] = {}
        self._mode_picked = False  # 用户未点选前不亮模式按钮
        for code, name in (
            (CMD_OPEN, tr("relay.mode.open")),
            (CMD_CLOSE, tr("relay.mode.close")),
            (CMD_LATCH, tr("relay.mode.latch")),
            (CMD_INTERLOCK, tr("relay.mode.interlock")),
            (CMD_JOG, tr("relay.mode.jog")),
            (CMD_DELAY, tr("relay.mode.delay")),
        ):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(False)
            b.setMaximumHeight(28)
            b.clicked.connect(lambda _=False, c=code: self._on_mode_clicked(c))
            self.mode_btns[code] = b
            ml.addWidget(b)
        self.delay = QSpinBox()
        self.delay.setRange(1, 255)
        self.delay.setValue(10)
        self.delay.setFixedWidth(52)
        ml.addWidget(QLabel(tr("relay.delay_unit")))
        ml.addWidget(self.delay)
        self._mode = CMD_OPEN
        mid.addWidget(mode, 2)
        root.addLayout(mid)
        self._theme = "dark"

        grid_box = QGroupBox(tr("group.channel"))
        gl = QGridLayout(grid_box)
        gl.setContentsMargins(6, 8, 6, 6)
        gl.setHorizontalSpacing(3)
        gl.setVerticalSpacing(3)
        for c in range(8):
            gl.setColumnStretch(c, 1)
        for r in range(4):
            gl.setRowStretch(r, 1)
        for i in range(32):
            b = QPushButton(f"{i + 1}")
            b.setObjectName("channelBtn")
            b.setMinimumSize(36, 40)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            b.setToolTip(f"CH{i + 1} · OFF")
            b.setProperty("channelOn", "false")
            b.clicked.connect(lambda _=False, ch=i + 1: self._on_ch(ch))
            self.buttons.append(b)
            gl.addWidget(b, i // 8, i % 8)
        root.addWidget(grid_box, 1)

        self._busy_conn = BusyButton(
            self.btn_conn, idle_text=tr("button.connect"), idle_icon="connection", idle_color="fg"
        )
        self._busy_refresh = BusyButton(
            self.btn_refresh, idle_text=tr("button.refresh_port"), idle_icon="refresh", idle_color="fg"
        )
        self.btn_refresh.clicked.connect(self.ports_refresh.emit)
        self.btn_conn.clicked.connect(self._connect)
        self.btn_disc.clicked.connect(self.request_disconnect.emit)
        self.btn_all_on.clicked.connect(lambda: self.all_action.emit(CMD_ALL_OPEN))
        self.btn_all_off.clicked.connect(lambda: self.all_action.emit(CMD_ALL_CLOSE))
        self.btn_refresh_st.clicked.connect(self.refresh_status.emit)
        self.refresh_ports()
        self.apply_action_icons("dark")
        Translator.instance().language_changed.connect(self._on_language_changed)


    def _on_language_changed(self, _code: str) -> None:
        update_page_header(self.page_header, tr("relay.title"), tr("relay.subtitle"))
        self.btn_conn.setText(tr("button.connect") if not self._link_active else tr("status.connected"))
        self.btn_disc.setText(tr("button.disconnect"))
        self.btn_refresh.setText(tr("button.refresh_port"))

    def apply_action_icons(self, theme: str) -> None:
        self._theme = theme
        if self._busy_conn:
            self._busy_conn.set_theme(theme)
        if self._busy_refresh:
            self._busy_refresh.set_theme(theme)
        self.btn_disc.setIcon(ic.icon("link-off", "fg", theme))
        on_active = self.btn_all_on.objectName() == "primaryBtn"
        off_active = self.btn_all_off.objectName() == "dangerBtn"
        self.btn_all_on.setIcon(
            ic.icon("lightbulb-on-outline", "primary" if on_active else "fg", theme)
        )
        self.btn_all_off.setIcon(
            ic.icon("lightbulb-off-outline", "danger" if off_active else "fg", theme)
        )
        self.btn_refresh_st.setIcon(ic.icon("sync", "fg", theme))

    def _on_mode_clicked(self, code: int) -> None:
        self._mode_picked = True
        self._set_mode(code)

    def _set_mode(self, code: int) -> None:
        self._mode = code
        for c, b in self.mode_btns.items():
            # 未点选过时全部不亮；点选后只有当前模式亮
            b.setChecked(self._mode_picked and c == code)

    def _on_ch(self, ch: int) -> None:
        delay = self.delay.value() if self._mode == CMD_DELAY else 0
        if self._mode in (CMD_OPEN, CMD_CLOSE):
            prop = self.buttons[ch - 1].property("channelOn")
            on = prop in (True, "true", 1, "1")
            cmd = CMD_CLOSE if on else CMD_OPEN
            self.channel_action.emit(ch, cmd, delay)
        else:
            self.channel_action.emit(ch, self._mode, delay)


    def _connect(self) -> None:
        if not self.btn_conn.isEnabled():
            return
        self.request_connect.emit(
            combo_selected_port(self.port),
            self._baud_value(),
            int(self.slave.value()),
        )

    def _baud_value(self) -> int:
        data = self.baud.currentData()
        if data is not None:
            return int(data)
        text = (self.baud.currentText() or "").strip()
        try:
            return int(text)
        except ValueError:
            return 9600


    def set_connecting(self, busy: bool) -> None:
        if self._busy_conn:
            self._busy_conn.set_busy(busy)
        self.btn_disc.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.baud.setEnabled(not busy)
        self.slave.setEnabled(not busy)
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
        if not active:

            polish_object_name(self.btn_all_on, "")
            polish_object_name(self.btn_all_off, "")
            self.apply_action_icons(self._theme)

    def set_refresh_busy(self, busy: bool) -> None:
        if self._busy_refresh:
            self._busy_refresh.set_busy(busy)
        if self._busy_conn and not self._busy_conn.busy:
            self.btn_conn.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.baud.setEnabled(not busy)
        self.slave.setEnabled(not busy)


    def refresh_ports(self, preferred: str = "") -> None:
        fill_port_combo(self.port, preferred=preferred, include_auto=False)
        self.port.setEditable(True)

    def apply_smart_port(self, device: str, reason: str = "") -> None:
        if not device:
            return
        idx = self.port.findData(device)
        if idx >= 0:
            self.port.setCurrentIndex(idx)
        elif self.port.isEditable():
            self.port.setEditText(device)
        tip = f"Suggested: {device}"
        if reason:
            tip += f" · {reason}"
        self.port.setToolTip(tip)

    def set_states(self, states: list[int]) -> None:
        for i, on in enumerate(states[:32]):
            b = self.buttons[i]
            b.setText(f"{i + 1}")
            active = bool(on)
            b.setToolTip(f"CH{i + 1} · {'ON' if active else 'OFF'}")
            b.setProperty("channelOn", "true" if active else "false")
            b.style().unpolish(b)
            b.style().polish(b)
            b.update()
        # 操作按钮：仅当全开/全关状态吻合时点亮
        n = min(32, len(states))
        if n <= 0 or not self._link_active:
            polish_object_name(self.btn_all_on, "")
            polish_object_name(self.btn_all_off, "")
        else:
            ons = sum(1 for x in states[:n] if x)
            polish_object_name(self.btn_all_on, "primaryBtn" if ons == n else "")
            polish_object_name(self.btn_all_off, "dangerBtn" if ons == 0 else "")
        self.apply_action_icons(self._theme)
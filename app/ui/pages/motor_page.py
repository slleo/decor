from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.core.port_match import combo_selected_port, fill_port_combo
from app.i18n import Translator, tr
from app.drivers.motor import MotorDriver
from app.ui import dialogs
from app.ui import icons as ic
from app.ui.widgets.busy_button import BusyButton, polish_object_name
from app.ui.widgets.page_header import make_page_header, update_page_header

_DIR_LABEL = {
    "forward": tr("motor.dir.forward"),
    "reverse": tr("motor.dir.reverse"),
    "stop": tr("motor.dir.stop"),
    "—": "—",
    "": "—",
}

_WORK_LABEL = {
    "idle": tr("motor.work.idle"),
    "running": tr("motor.work.running"),
    "fault": tr("motor.work.fault"),
    "paused": tr("motor.work.paused"),
}


class MotorPage(QWidget):
    request_connect = Signal(str, int, int)
    request_disconnect = Signal()
    ports_refresh = Signal()
    refresh_status = Signal()
    set_speed = Signal(float)
    move_deg = Signal(float, bool)
    stop = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._busy_conn: BusyButton | None = None
        self._busy_refresh: BusyButton | None = None
        self._link_active = False
        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)
        self.page_header = make_page_header(
            tr("motor.title"),
            tr("motor.subtitle"),
            icon_name="engine-outline",
        )
        root.addWidget(self.page_header)

        conn = QGroupBox(tr("group.connection"))
        cl = QHBoxLayout(conn)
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
        self.slave.setValue(1)
        self.slave.setFixedWidth(72)
        self.slave.setToolTip(tr("motor.slave_tip"))
        self.btn_refresh = QPushButton(tr("button.refresh_port"))
        self.btn_conn = QPushButton(tr("button.connect"))
        self.btn_disc = QPushButton(tr("button.disconnect"))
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

        status = QGroupBox(tr("group.status"))
        sv = QVBoxLayout(status)
        sv.setContentsMargins(10, 10, 10, 10)
        sv.setSpacing(6)
        st_bar = QHBoxLayout()
        self.lbl_st_note = QLabel("—")
        self.lbl_st_note.setObjectName("muted")
        self.lbl_st_note.setWordWrap(True)
        self.btn_refresh_status = QPushButton(tr("button.refresh"))
        st_bar.addWidget(self.lbl_st_note, 1)
        st_bar.addWidget(self.btn_refresh_status)
        sv.addLayout(st_bar)
        fl = QFormLayout()
        fl.setHorizontalSpacing(16)
        fl.setVerticalSpacing(6)
        self.lbl_st_rpm = QLabel("—")
        self.lbl_st_dir = QLabel("—")
        self.lbl_st_move = QLabel("—")
        self.lbl_st_work = QLabel(tr("motor.not_connected"))
        self.lbl_st_param = QLabel("—")
        for w in (
            self.lbl_st_rpm,
            self.lbl_st_dir,
            self.lbl_st_move,
            self.lbl_st_param,
        ):
            w.setStyleSheet("font-weight:600;")
        self.lbl_st_work.setStyleSheet("font-weight:600;")
        fl.addRow(tr("motor.set_rpm"), self.lbl_st_rpm)
        fl.addRow(tr("label.direction"), self.lbl_st_dir)
        fl.addRow(tr("motor.last_move"), self.lbl_st_move)
        fl.addRow(tr("motor.running"), self.lbl_st_work)
        fl.addRow(tr("motor.speed_param"), self.lbl_st_param)
        sv.addLayout(fl)
        root.addWidget(status)
        self._theme = "dark"

        speed = QGroupBox(tr("motor.speed_set"))
        sl = QHBoxLayout(speed)
        self.rpm = QDoubleSpinBox()
        self.rpm.setRange(0.1, 30.0)
        self.rpm.setValue(30.0)
        self.rpm.setDecimals(1)
        self.btn_speed = QPushButton(tr("motor.write_speed"))
        self.btn_speed.setObjectName("primaryBtn")
        self.lbl_param = QLabel("")
        self.lbl_param.setObjectName("muted")
        sl.addWidget(QLabel("RPM"))
        sl.addWidget(self.rpm)
        sl.addWidget(self.btn_speed)
        sl.addWidget(self.lbl_param, 1)
        root.addWidget(speed)

        move = QGroupBox(tr("motor.angular_move"))
        ml = QHBoxLayout(move)
        self.deg = QDoubleSpinBox()
        self.deg.setRange(0.1, 360000.0)
        self.deg.setValue(22.5)
        self.lbl_counts = QLabel("")
        self.lbl_counts.setObjectName("muted")
        self.btn_fwd = QPushButton(tr("motor.forward"))
        self.btn_fwd.setObjectName("primaryBtn")
        self.btn_rev = QPushButton(tr("motor.reverse"))
        self.btn_stop = QPushButton(tr("motor.estop"))
        self.btn_stop.setObjectName("dangerBtn")
        ml.addWidget(QLabel(tr("motor.angle_deg")))
        ml.addWidget(self.deg)
        ml.addWidget(self.lbl_counts)
        ml.addWidget(self.btn_fwd)
        ml.addWidget(self.btn_rev)
        ml.addWidget(self.btn_stop)
        root.addWidget(move)

        tip = QLabel(tr("motor.formula_tip"))
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        root.addWidget(tip)
        root.addStretch(1)

        self.rpm.valueChanged.connect(self._update_hints)
        self.deg.valueChanged.connect(self._update_hints)
        self._busy_conn = BusyButton(
            self.btn_conn, idle_text=tr("button.connect"), idle_icon="connection", idle_color="fg"
        )
        self._busy_refresh = BusyButton(
            self.btn_refresh, idle_text=tr("button.refresh_port"), idle_icon="refresh", idle_color="fg"
        )
        self.btn_refresh.clicked.connect(self.ports_refresh.emit)
        self.btn_refresh_status.clicked.connect(self.refresh_status.emit)
        self.btn_conn.clicked.connect(self._emit_connect)
        self.btn_disc.clicked.connect(self.request_disconnect.emit)
        self.btn_speed.clicked.connect(lambda: self.set_speed.emit(float(self.rpm.value())))
        self.btn_fwd.clicked.connect(self._fwd)
        self.btn_rev.clicked.connect(self._rev)
        self.btn_stop.clicked.connect(self.stop.emit)
        self.refresh_ports()
        self._update_hints()
        self.apply_action_icons("dark")
        Translator.instance().language_changed.connect(self._on_language_changed)

    def _on_language_changed(self, _code: str) -> None:
        update_page_header(self.page_header, tr("motor.title"), tr("motor.subtitle"))
        self.btn_fwd.setText(tr("motor.forward"))
        self.btn_rev.setText(tr("motor.reverse"))
        self.btn_stop.setText(tr("motor.estop"))
        self.btn_speed.setText(tr("motor.write_speed"))
        self.btn_refresh.setText(tr("button.refresh_port"))
        self.btn_disc.setText(tr("button.disconnect"))

    def update_live_status(self, snap: dict) -> None:
        """Refresh status panel from MotorDriver.snapshot()."""
        if not snap.get("connected"):
            self.lbl_st_rpm.setText("—")
            self.lbl_st_dir.setText("—")
            self.lbl_st_move.setText("—")
            self.lbl_st_work.setText(tr("status.disconnected"))
            self._set_work_color("offline")
            self.lbl_st_param.setText("—")
            self.lbl_st_note.setText("—")
            return
        rpm = float(snap.get("rpm") or 0)
        param = int(snap.get("speed_param") or 0)
        direction = str(snap.get("direction") or "")
        deg = float(snap.get("deg") or 0)
        counts = int(snap.get("counts") or 0)
        work = str(snap.get("work") or "idle")
        msg = str(snap.get("message") or "")
        self.lbl_st_rpm.setText(f"{rpm:.1f} RPM" if rpm > 0 else tr("motor.rpm_unset"))
        self.lbl_st_dir.setText(_DIR_LABEL.get(direction, direction or "—"))
        if deg > 0 or counts > 0:
            self.lbl_st_move.setText(f"{deg:.2f}° · {counts} counts")
        else:
            self.lbl_st_move.setText("—")
        self.lbl_st_work.setText(_WORK_LABEL.get(work, work))
        # 故障红 / 不成功橙 / 成功(空闲·运动中)绿
        kind = "ok"
        if work == "fault":
            kind = "fault"
        elif any(
            k in msg
            for k in ("失败", "超时", "无回显", "error", "Error", "fail", "CRC")
        ):
            kind = "warn"
        elif work in ("idle", "running", "paused"):
            kind = "ok"
        self._set_work_color(kind)
        self.lbl_st_param.setText(str(param) if param else "—")
        port = snap.get("port") or "—"
        slave = snap.get("slave") or "—"
        self.lbl_st_note.setText(f"{port} · {tr("motor.note_port")} {slave}" + (f" · {msg}" if msg else ""))

    def _set_work_color(self, kind: str) -> None:
        theme = getattr(self, "_theme", "dark")
        if theme == "light":
            colors = {
                "ok": "#1f8a7c",
                "warn": "#c07918",
                "fault": "#c94b57",
                "offline": "#6a8093",
            }
        else:
            colors = {
                "ok": "#2a9d8f",
                "warn": "#e09f3e",
                "fault": "#f07178",
                "offline": "#9bb0c4",
            }
        color = colors.get(kind, colors["offline"])
        self.lbl_st_work.setStyleSheet(f"font-weight:700; color: {color};")

    def apply_action_icons(self, theme: str) -> None:
        self._theme = theme
        if self._busy_conn:
            self._busy_conn.set_theme(theme)
        if self._busy_refresh:
            self._busy_refresh.set_theme(theme)
        self.btn_disc.setIcon(ic.icon("link-off", "fg", theme))
        self.btn_refresh_status.setIcon(ic.icon("sync", "fg", theme))
        self.btn_speed.setIcon(ic.icon("speedometer", "primary", theme))
        self.btn_fwd.setIcon(ic.icon("rotate-right", "primary", theme))
        self.btn_rev.setIcon(ic.icon("rotate-left", "fg", theme))
        self.btn_stop.setIcon(ic.icon("stop", "primary", theme))

    def _emit_connect(self) -> None:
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

    def set_refresh_busy(self, busy: bool) -> None:
        if self._busy_refresh:
            self._busy_refresh.set_busy(busy)
        if self._busy_conn and not self._busy_conn.busy:
            self.btn_conn.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.baud.setEnabled(not busy)
        self.slave.setEnabled(not busy)

    def _update_hints(self) -> None:
        p = MotorDriver.rpm_to_param(self.rpm.value())
        c = MotorDriver.degrees_to_counts(self.deg.value())
        self.lbl_param.setText(f"{tr("motor.param_reg")} ≈ {p}")
        self.lbl_counts.setText(f"≈ {c} counts")

    def _fwd(self) -> None:
        if not dialogs.sys_ask(self, tr("motor.ask_fwd").format(deg=self.deg.value())):
            return
        self.move_deg.emit(float(self.deg.value()), True)

    def _rev(self) -> None:
        if not dialogs.sys_ask(self, tr("motor.ask_rev").format(deg=self.deg.value())):
            return
        self.move_deg.emit(float(self.deg.value()), False)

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

from __future__ import annotations

import math

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

import pyqtgraph as pg

from app.core.port_match import combo_selected_port, fill_port_combo
from app.i18n import Translator, tr
from app.ui import icons as ic
from app.ui.widgets.busy_button import BusyButton, polish_object_name
from app.ui.widgets.page_header import make_page_header, update_page_header

_AUTO_PORT = tr("port.auto")


class AnalyzerPage(QWidget):
    request_connect = Signal(str, bool)
    request_disconnect = Signal()
    ports_refresh = Signal()
    start_method = Signal(str, dict)
    stop = Signal()
    pause = Signal()
    resume = Signal()

    METHODS = ["OCP", "Pot", "Gal", "LSV", "CV", "EIS", "DPV", "IMPE"]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._busy_conn: BusyButton | None = None
        self._busy_refresh: BusyButton | None = None
        self._busy_start: BusyButton | None = None
        self._running = False
        self._link_active = False
        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(6)
        self.page_header = make_page_header(
            tr("analyzer.title"),
            tr("analyzer.subtitle"),
            icon_name="flash-outline",
        )
        root.addWidget(self.page_header)

        conn = QGroupBox(tr("group.connection"))
        cl = QHBoxLayout(conn)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setMinimumWidth(220)
        self.port.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.port.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        for rate in (9600, 19200, 38400, 57600, 115200, 230400):
            self.baud.addItem(str(rate), rate)
        self.baud.setCurrentIndex(self.baud.findData(115200))
        self.baud.setFixedWidth(96)
        self.btn_refresh = QPushButton(tr("button.refresh_port"))
        # Kept for setting.ini / legacy API; USB-only field workflow hides them
        self.name = QLineEdit()
        self.name.setPlaceholderText(tr("analyzer.placeholder"))
        self.name.hide()
        self.prefer = QComboBox()
        self.prefer.addItems([tr("port.prefer_com"), tr("port.prefer_lan")])
        self.prefer.setCurrentIndex(0)
        self.prefer.hide()
        self.btn_conn = QPushButton(tr("button.connect"))
        self.btn_disc = QPushButton(tr("button.disconnect"))
        self.lbl_sn = QLabel("")
        self.lbl_sn.setObjectName("muted")
        cl.addWidget(QLabel(tr("label.port")))
        cl.addWidget(self.port, 1)
        cl.addWidget(QLabel(tr("label.baud")))
        cl.addWidget(self.baud)
        cl.addWidget(self.btn_refresh)
        cl.addWidget(self.btn_conn)
        cl.addWidget(self.btn_disc)
        cl.addWidget(self.lbl_sn, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(conn)
        self.port.currentIndexChanged.connect(self._on_port_chosen)
        self.port.editTextChanged.connect(self._on_port_text)

        methods = QGroupBox(tr("group.method"))
        ml = QVBoxLayout(methods)
        ml.setSpacing(6)
        ml.setContentsMargins(8, 8, 8, 8)
        row = QHBoxLayout()
        self.method_btns: dict[str, QPushButton] = {}
        for m in self.METHODS:
            b = QPushButton(m)
            b.setCheckable(True)
            b.setMaximumHeight(28)
            if m == "IMPE":
                b.setToolTip(tr("az.impe_tooltip"))
            b.clicked.connect(lambda _=False, name=m: self._select(name))
            self.method_btns[m] = b
            row.addWidget(b, 1)
        ml.addLayout(row)

        # params + compact icon controls
        param_row = QHBoxLayout()
        param_row.setSpacing(6)
        self.stack = QStackedWidget()
        self.stack.setMaximumHeight(40)
        self.forms: dict[str, dict] = {}
        self.stack.addWidget(self._form_ocp())
        self.stack.addWidget(self._form_pot())
        self.stack.addWidget(self._form_gal())
        self.stack.addWidget(self._form_lsv())
        self.stack.addWidget(self._form_cv())
        self.stack.addWidget(self._form_eis())
        self.stack.addWidget(self._form_dpv())
        self.stack.addWidget(self._form_impe())
        param_row.addWidget(self.stack, 1)

        self.btn_start = QToolButton()
        self.btn_start.setObjectName("iconBtn")
        self.btn_start.setToolTip(tr("button.start"))
        self.btn_start.setCheckable(True)
        self.btn_start.setAutoExclusive(False)
        self.btn_pause = QToolButton()
        self.btn_pause.setObjectName("iconBtn")
        self.btn_pause.setToolTip(tr("button.pause"))
        self.btn_resume = QToolButton()
        self.btn_resume.setObjectName("iconBtn")
        self.btn_resume.setToolTip(tr("button.resume"))
        self.btn_stop = QToolButton()
        self.btn_stop.setObjectName("iconBtnDanger")
        self.btn_stop.setToolTip(tr("button.stop"))
        for b in (self.btn_start, self.btn_pause, self.btn_resume, self.btn_stop):
            b.setFixedSize(28, 28)
            b.setAutoRaise(True)
            b.setIconSize(QSize(18, 18))
            param_row.addWidget(b)
        ml.addLayout(param_row)
        root.addWidget(methods)

        plot_box = QGroupBox(tr("group.realtime"))
        pl = QHBoxLayout(plot_box)
        pl.setContentsMargins(6, 8, 6, 6)
        pg.setConfigOptions(antialias=True)
        self.plot_e = pg.PlotWidget(title=tr("plot.voltage"))
        self.plot_i = pg.PlotWidget(title=tr("plot.current"))
        self.curve_e = self.plot_e.plot(pen=pg.mkPen("#3d8fd1", width=2))
        self.curve_i = self.plot_i.plot(pen=pg.mkPen("#2a9d8f", width=2))
        for p in (self.plot_e, self.plot_i):
            p.showGrid(x=True, y=True, alpha=0.25)
            p.setMinimumHeight(220)
        pl.addWidget(self.plot_e)
        pl.addWidget(self.plot_i)
        root.addWidget(plot_box, 2)
        self.apply_theme("dark")

        self._xs: list[float] = []
        self._es: list[float] = []
        self._is: list[float] = []
        self._phases: list[float] = []
        self._eis_seen: set[str] = set()
        self._impe_seen: set[str] = set()
        self._plot_mode = "dc"  # dc | eis | impe
        self._plot_dirty = False
        self._plot_flush = QTimer(self)
        self._plot_flush.setSingleShot(True)
        self._plot_flush.setInterval(120)
        self._plot_flush.timeout.connect(self._flush_plot_curves)
        self._current = "OCP"
        self._select("OCP")

        self._busy_conn = BusyButton(
            self.btn_conn,
            idle_text=tr("button.connect"),
            idle_icon="connection",
            idle_color="fg",
            busy_text=tr("analyzer.busy_wait"),
        )
        self._busy_refresh = BusyButton(
            self.btn_refresh, idle_text=tr("button.refresh_port"), idle_icon="refresh", idle_color="fg"
        )
        self._busy_start = BusyButton(
            self.btn_start,
            idle_text="",
            idle_icon="play",
            idle_color="accent",
            busy_text="",  # icon-only while running
            busy_icon="loading",
            # Checked/lit background is already accent teal — spinner must contrast
            busy_color="primary",
        )
        self.btn_refresh.clicked.connect(self.ports_refresh.emit)
        self.btn_conn.clicked.connect(self._emit_connect)
        self.btn_disc.clicked.connect(self.request_disconnect.emit)
        self.btn_start.clicked.connect(self._start)
        self.btn_pause.clicked.connect(self.pause.emit)
        self.btn_resume.clicked.connect(self.resume.emit)
        self.btn_stop.clicked.connect(self._on_stop)
        self.refresh_ports()
        self.setProperty("_theme", "dark")
        self.apply_action_icons("dark")

    def apply_action_icons(self, theme: str) -> None:
        self.setProperty("_theme", theme)
        if self._busy_conn:
            self._busy_conn.set_theme(theme)
        if self._busy_refresh:
            self._busy_refresh.set_theme(theme)
        if self._busy_start:
            self._busy_start.set_theme(theme)
        self.btn_disc.setIcon(ic.icon("link-off", "fg", theme))
        sz = QSize(18, 18)
        for b in (self.btn_start, self.btn_pause, self.btn_resume, self.btn_stop):
            b.setText("")
            b.setIconSize(sz)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        # Start icon is owned by BusyButton when idle/busy; don't clobber spinner
        if not self._running:
            self.btn_start.setIcon(ic.icon("play", "accent", theme))
        self.btn_pause.setIcon(ic.icon("pause", "fg", theme))
        self.btn_resume.setIcon(ic.icon("play-pause", "fg", theme))
        self.btn_stop.setIcon(ic.icon("stop", "danger", theme))

    def set_running(self, running: bool) -> None:
        """Lit+spinner start button while an experiment session is active."""
        running = bool(running)
        self._running = running
        if self._busy_start:
            # keep_enabled: Qt greys disabled icons → spinner blends into teal checked bg
            self._busy_start.set_busy(running, keep_enabled=True)
        self.btn_start.blockSignals(True)
        try:
            self.btn_start.setChecked(running)
        finally:
            self.btn_start.blockSignals(False)
        self.btn_start.setToolTip(tr("analyzer.running") if running else tr("button.start"))
        # Method tabs locked while running
        for b in self.method_btns.values():
            b.setEnabled(not running)
        self.stack.setEnabled(not running)

    def _on_stop(self) -> None:
        self.stop.emit()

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
        else:
            self.set_baud(115200)
        if reason:
            self.lbl_sn.setText(f"Suggested: {device} · {reason}")

    def _on_port_chosen(self, _idx: int) -> None:
        if self._link_active:
            return
        port = combo_selected_port(self.port, _AUTO_PORT)
        if port:
            # USB CDC Analyzer 常见 115200；用户仍可改
            self.set_baud(115200)

    def _on_port_text(self, _text: str) -> None:
        pass

    def set_baud(self, baud: int) -> None:
        baud = int(baud)
        idx = self.baud.findData(baud)
        if idx >= 0:
            self.baud.setCurrentIndex(idx)
        else:
            self.baud.setEditText(str(baud))

    def baud_value(self) -> int:
        data = self.baud.currentData()
        if data is not None:
            return int(data)
        text = (self.baud.currentText() or "").strip()
        try:
            return int(text)
        except ValueError:
            return 115200

    def _resolve_target(self) -> str:
        """USB/COM port from editable combo (LAN 控件已隐藏)."""
        return combo_selected_port(self.port, _AUTO_PORT)

    def _emit_connect(self) -> None:
        if not self.btn_conn.isEnabled():
            return
        # Field use is USB/COM only
        self.prefer.setCurrentIndex(0)
        self.request_connect.emit(self._resolve_target(), True)

    def set_connecting(self, busy: bool) -> None:
        """Disable connect controls and show spinning 「稍候…」 while discovery runs."""
        if self._busy_conn:
            self._busy_conn.set_busy(busy)
        self.btn_disc.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.baud.setEnabled(not busy)
        if self._busy_refresh and not self._busy_refresh.busy:
            self.btn_refresh.setEnabled(not busy)

    def _on_language_changed(self, _code: str) -> None:
        update_page_header(self.page_header, tr("analyzer.title"), tr("analyzer.subtitle"))
        self.btn_conn.setText(tr("button.connect") if not self._link_active else tr("status.connected"))
        self.btn_disc.setText(tr("button.disconnect"))
        self.btn_refresh.setText(tr("button.refresh_port"))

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

    def _select(self, name: str) -> None:
        self._current = name
        for n, b in self.method_btns.items():
            b.setChecked(n == name)
        self.stack.setCurrentIndex(self.METHODS.index(name))
        # allow taller form for multi-field / wrapped methods
        multi = name in ("CV", "EIS", "DPV", "IMPE", "LSV", "Pot", "Gal")
        self.stack.setMaximumHeight(76 if name in ("CV", "DPV", "IMPE") else (48 if multi else 40))

    def _rel_ocp_checkbox(self) -> QCheckBox:
        chk = QCheckBox(tr("analyzer.ocp_check"))
        chk.setToolTip(tr("az.ocp_tip"))
        chk.setMaximumHeight(28)
        return chk

    def _spin(self, val: float, lo: float, hi: float, decimals: int = 3, width: int = 84) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setValue(val)
        s.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        s.setMinimumWidth(width)
        s.setFixedWidth(width)
        return s

    def _int_spin(self, val: int, lo: int, hi: int, width: int = 72) -> QSpinBox:
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setValue(val)
        s.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        s.setMinimumWidth(width)
        s.setFixedWidth(width)
        return s

    def _inline_form(self, pairs: list[tuple[str, object]]) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for lab, widget in pairs:
            lay.addWidget(QLabel(lab))
            lay.addWidget(widget)  # type: ignore[arg-type]
        lay.addStretch(1)
        return w

    def _grid_form(self, pairs: list[tuple[str, object]], cols: int = 4) -> QWidget:
        """两行网格，避免 DPV/CV 等参数被挤窄。"""
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        for i, (lab, widget) in enumerate(pairs):
            r, c = divmod(i, cols)
            cell = QHBoxLayout()
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(4)
            cell.addWidget(QLabel(lab))
            cell.addWidget(widget)  # type: ignore[arg-type]
            cell.addStretch(1)
            grid.addLayout(cell, r, c)
        for c in range(cols):
            grid.setColumnStretch(c, 1)
        return w

    def _form_ocp(self) -> QWidget:
        fields = {
            "time": self._spin(100, 0.1, 1e6, 1, 120),
            "freq": self._spin(1, 0.1, 1e5, 1, 120),
        }
        self.forms["OCP"] = fields
        return self._inline_form([(tr("field.time"), fields["time"]), (tr("field.freq"), fields["freq"])])

    def _form_pot(self) -> QWidget:
        fields = {
            "wait": self._spin(3, 0, 1e4, 1, 80),
            "pot": self._spin(0.0, -10, 10, 4, 88),
            "time": self._spin(100, 0.1, 1e6, 1, 88),
            "freq": self._spin(1, 0.1, 1e5, 1, 88),
            "rel_ocp": self._rel_ocp_checkbox(),
        }
        self.forms["Pot"] = fields
        fields["pot"].setToolTip(tr("az.pot_tip"))
        return self._inline_form(
            [
                (tr("field.wait"), fields["wait"]),
                (tr("field.pot"), fields["pot"]),
                ("", fields["rel_ocp"]),
                (tr("field.time"), fields["time"]),
                (tr("field.freq"), fields["freq"]),
            ]
        )

    def _form_gal(self) -> QWidget:
        fields = {
            "wait": self._spin(3, 0, 1e4, 1, 80),
            "current": self._spin(0.001, -1, 1, 6, 96),
            "time": self._spin(100, 0.1, 1e6, 1, 88),
            "freq": self._spin(1, 0.1, 1e5, 1, 88),
        }
        self.forms["Gal"] = fields
        return self._inline_form(
            [
                (tr("field.wait"), fields["wait"]),
                (tr("field.current"), fields["current"]),
                (tr("field.time"), fields["time"]),
                (tr("field.freq"), fields["freq"]),
            ]
        )

    def _form_lsv(self) -> QWidget:
        fields = {
            "wait": self._spin(3, 0, 1e4, 1, 80),
            "init": self._spin(0.0, -10, 10, 4, 88),
            "final": self._spin(0.8, -10, 10, 4, 88),
            "rate": self._spin(0.05, 1e-6, 10, 6, 96),
            "freq": self._spin(1, 0.1, 1e5, 1, 80),
            "rel_ocp": self._rel_ocp_checkbox(),
        }
        self.forms["LSV"] = fields
        tip = tr("az.cv_tip")
        fields["init"].setToolTip(tip)
        fields["final"].setToolTip(tip)
        return self._inline_form(
            [
                (tr("field.wait"), fields["wait"]),
                (tr("field.init"), fields["init"]),
                (tr("field.final"), fields["final"]),
                ("", fields["rel_ocp"]),
                (tr("az.field.rate"), fields["rate"]),
                (tr("field.sample"), fields["freq"]),
            ]
        )

    def _form_cv(self) -> QWidget:
        fields = {
            "wait": self._spin(3, 0, 1e4, 1, 80),
            "e1": self._spin(0.0, -10, 10, 3, 84),
            "e2": self._spin(0.8, -10, 10, 3, 84),
            "e3": self._spin(0.8, -10, 10, 3, 84),
            "e4": self._spin(0.0, -10, 10, 3, 84),
            "rate": self._spin(0.05, 1e-6, 10, 5, 96),
            "freq": self._spin(10, 0.1, 1e5, 1, 80),
            "cycles": self._int_spin(1, 1, 10000, 72),
            "rel_ocp": self._rel_ocp_checkbox(),
        }
        self.forms["CV"] = fields
        fields["rate"].setSuffix(" V/s")
        fields["rate"].setToolTip(tr("az.rate_tip"))
        fields["freq"].setToolTip(tr("az.freq_tip"))
        tip = tr("az.sweep_tip")
        for k in ("e1", "e2", "e3", "e4"):
            fields[k].setToolTip(tip)
        return self._grid_form(
            [
                (tr("field.wait"), fields["wait"]),
                ("E1", fields["e1"]),
                ("E2", fields["e2"]),
                ("E3", fields["e3"]),
                ("E4", fields["e4"]),
                ("", fields["rel_ocp"]),
                (tr("az.field.rate"), fields["rate"]),
                (tr("field.sample"), fields["freq"]),
                (tr("field.cycles"), fields["cycles"]),
            ],
            cols=4,
        )

    def _form_eis(self) -> QWidget:
        fields = {
            "init_f": self._spin(100000, 1e-3, 1e7, 1, 104),
            "final_f": self._spin(0.1, 1e-3, 1e7, 3, 88),
            "bias": self._spin(0.0, -10, 10, 3, 84),
            "amp": self._spin(0.01, 0, 1, 3, 84),  # V；驱动按厂商接口转为 mV
            "points": self._int_spin(60, 1, 500, 72),
            "rel_ocp": self._rel_ocp_checkbox(),
        }
        self.forms["EIS"] = fields
        fields["amp"].setToolTip(
            tr("az.eis_amp_tip")
        )
        fields["bias"].setToolTip(
            tr("az.eis_bias_tip")
        )
        return self._inline_form(
            [
                (tr("field.init_f"), fields["init_f"]),
                (tr("field.final_f"), fields["final_f"]),
                (tr("field.bias"), fields["bias"]),
                ("", fields["rel_ocp"]),
                (tr("field.amp"), fields["amp"]),
                (tr("field.points"), fields["points"]),
            ]
        )

    def _form_dpv(self) -> QWidget:
        # decimals 按量级设置，避免统一 4 位导致 "10.0000" 在窄框里截断
        specs = [
            ("wait", 3, tr("field.wait"), 1, 80),
            ("init", 0.5, tr("az.field.init"), 3, 84),
            ("final", 0.1, tr("az.field.final"), 3, 84),
            ("inc", 0.004, tr("field.inc"), 4, 88),
            ("amp", 0.05, tr("az.field.amp"), 3, 84),
            ("width", 0.05, tr("field.width"), 3, 84),
            ("period", 0.5, tr("field.period"), 3, 84),
            ("sample", 1, tr("field.sample"), 1, 80),
        ]
        fields = {}
        pairs = []
        for k, v, lab, dec, w in specs:
            fields[k] = self._spin(v, -1e6, 1e6, dec, w)
            pairs.append((lab, fields[k]))
        fields["rel_ocp"] = self._rel_ocp_checkbox()
        tip = tr("az.dpv_pot_tip")
        fields["init"].setToolTip(tip)
        fields["final"].setToolTip(tip)
        # 插在「终止」后
        pairs.insert(3, ("", fields["rel_ocp"]))
        self.forms["DPV"] = fields
        return self._grid_form(pairs, cols=4)

    def _form_impe(self) -> QWidget:
        """Mott–Schottky / IMPE — SetEISVSPotParams(fFreq, amp, initE, finalE, incE)."""
        fields = {
            "freq": self._spin(1000, 0.1, 1e7, 1, 96),
            "amp": self._spin(0.01, 0, 1, 3, 84),
            "init": self._spin(-0.5, -10, 10, 3, 84),
            "final": self._spin(0.5, -10, 10, 3, 84),
            "inc": self._spin(0.05, 1e-4, 5, 4, 84),
            "rel_ocp": self._rel_ocp_checkbox(),
        }
        self.forms["IMPE"] = fields
        fields["amp"].setToolTip(tr("az.dpv_amp_tip"))
        fields["freq"].setToolTip(tr("az.dpv_freq_tip"))
        fields["inc"].setToolTip(tr("az.dpv_inc_tip"))
        tip = tr("az.dpv_bias_tip")
        fields["init"].setToolTip(tip)
        fields["final"].setToolTip(tip)
        return self._inline_form(
            [
                (tr("field.freq_hz"), fields["freq"]),
                (tr("field.amp"), fields["amp"]),
                (tr("field.start_e"), fields["init"]),
                (tr("field.final"), fields["final"]),
                ("", fields["rel_ocp"]),
                (tr("field.step"), fields["inc"]),
            ]
        )

    def _start(self) -> None:
        if self._running:
            # keep_enabled=True so spinner isn't greyed; swallow re-clicks
            self.btn_start.blockSignals(True)
            try:
                self.btn_start.setChecked(True)
            finally:
                self.btn_start.blockSignals(False)
            return
        f = self.forms[self._current]
        params: dict = {}
        for k, v in f.items():
            if isinstance(v, QCheckBox):
                params[k] = v.isChecked()
            elif hasattr(v, "value") and callable(getattr(v, "value", None)):
                params[k] = v.value()
        mode = "dc"
        cur = self._current.upper()
        if cur == "EIS":
            mode = "eis"
        elif cur == "IMPE":
            mode = "impe"
        self.set_plot_mode(mode)
        self.clear_plot()
        self.set_running(True)
        self.start_method.emit(self._current, params)

    def set_plot_mode(self, mode: str) -> None:
        """dc = E/I vs t；eis = Nyquist+Bode；impe = Mott–Schottky 1/C² + |Z| vs E."""
        raw = str(mode or "dc").lower()
        if raw in ("eis",):
            mode = "eis"
        elif raw in ("impe", "mott", "schottky", "ms"):
            mode = "impe"
        else:
            mode = "dc"
        changed = mode != self._plot_mode
        self._plot_mode = mode
        if changed:
            self.clear_plot()
        if mode == "eis":
            self.plot_e.setTitle("Nyquist（Z′ / −Z″）")
            self.plot_i.setTitle(tr("plot.bode_phase"))
            self.plot_e.setLabel("bottom", "Z′ (Ω)")
            self.plot_e.setLabel("left", "−Z″ (Ω)")
            self.plot_i.setLabel("bottom", tr("plot.freq"))
            self.plot_i.setLabel("left", tr("plot.phase"))
            self.plot_i.setLogMode(x=True, y=False)
            self.plot_e.setLogMode(x=False, y=False)
            self._set_scatter_style()
        elif mode == "impe":
            self.plot_e.setTitle("Mott–Schottky（1/C²）")
            self.plot_i.setTitle("|Z| vs E")
            self.plot_e.setLabel("bottom", "E (V)")
            self.plot_e.setLabel("left", "1/C² (F⁻²)")
            self.plot_i.setLabel("bottom", "E (V)")
            self.plot_i.setLabel("left", "|Z| (Ω)")
            self.plot_e.setLogMode(x=False, y=False)
            self.plot_i.setLogMode(x=False, y=False)
            self._set_scatter_style()
        else:
            self.plot_e.setTitle(tr("plot.voltage"))
            self.plot_i.setTitle(tr("plot.current"))
            self.plot_e.setLabel("bottom", "t (s)")
            self.plot_e.setLabel("left", "E (V)")
            self.plot_i.setLabel("bottom", "t (s)")
            self.plot_i.setLabel("left", "I (μA)")
            self.plot_e.setLogMode(x=False, y=False)
            self.plot_i.setLogMode(x=False, y=False)
            self.curve_e.setSymbol(None)
            self.curve_i.setSymbol(None)
            self.curve_e.setPen(pg.mkPen("#3d8fd1", width=2))
            self.curve_i.setPen(pg.mkPen("#2a9d8f", width=2))

    def _set_scatter_style(self) -> None:
        self.curve_e.setPen(None)
        self.curve_i.setPen(None)
        self.curve_e.setSymbol("o")
        self.curve_i.setSymbol("o")
        self.curve_e.setSymbolSize(7)
        self.curve_i.setSymbolSize(7)
        self.curve_e.setSymbolBrush("#3d8fd1")
        self.curve_i.setSymbolBrush("#2a9d8f")
        self.curve_e.setSymbolPen(None)
        self.curve_i.setSymbolPen(None)

    def clear_plot(self) -> None:
        self._xs.clear()
        self._es.clear()
        self._is.clear()
        self._phases.clear()
        self._eis_seen.clear()
        self._impe_seen.clear()
        self._plot_dirty = False
        self._plot_flush.stop()
        self.curve_e.setData([], [])
        self.curve_i.setData([], [])

    def _schedule_plot_flush(self) -> None:
        self._plot_dirty = True
        if not self._plot_flush.isActive():
            self._plot_flush.start()

    def _flush_plot_curves(self) -> None:
        if not self._plot_dirty:
            return
        self._plot_dirty = False
        mode = self._plot_mode
        if mode == "eis":
            self.curve_e.setData(self._es, self._is)
            self.curve_i.setData(self._xs, self._phases)
        else:
            # dc / impe：x=_xs，双曲线 _es/_is
            self.curve_e.setData(self._xs, self._es)
            self.curve_i.setData(self._xs, self._is)

    def append_point(self, v: float, i: float, t: float) -> None:
        """Append one DC sample (E, I, t). Keeps time monotonic to avoid rewind spikes."""
        if self._plot_mode != "dc":
            self.set_plot_mode("dc")
        t = float(t)
        if self._xs and t + 1e-12 < self._xs[-1]:
            # Device/buffer quirk would draw a line back toward t≈0 — drop it
            return
        self._xs.append(t)
        self._es.append(float(v))
        self._is.append(float(i) * 1e6)
        self._schedule_plot_flush()

    @staticmethod
    def _eis_freq_key(freq: float) -> str:
        """Stable key so the same frequency is never plotted twice (buffer replay)."""
        f = float(freq)
        if f <= 0 or f != f:
            return ""
        return f"{f:.8g}"

    def append_eis_point(
        self,
        *,
        freq: float,
        real: float,
        imag: float,
        z: float | None = None,
        phase: float | None = None,
    ) -> bool:
        """Append one EIS sample. Left: Nyquist；right: Bode phase vs log freq.

        Returns False if the point was skipped (duplicate freq / invalid).
        Duplicate freqs (common when COM returns the full/history buffer again)
        would draw a polyline back toward earlier points / the origin.
        """
        del z  # recorded to CSV; Bode |Z| unused on this pane
        if self._plot_mode != "eis":
            self.set_plot_mode("eis")
        re = float(real)
        im = float(imag)
        f = float(freq)
        key = self._eis_freq_key(f)
        if not key:
            return False
        if key in self._eis_seen:
            return False
        # Placeholder that collapses Nyquist to origin
        if re == 0.0 and im == 0.0:
            return False
        ph = float(phase) if phase is not None else 0.0
        self._eis_seen.add(key)
        # Nyquist: x=Z', y=-Z''  (acquisition order = frequency sweep order)
        self._es.append(re)
        self._is.append(-im)
        # Bode phase: freq vs phase
        self._xs.append(f)
        self._phases.append(ph)
        self._schedule_plot_flush()
        return True

    def append_impe_point(
        self,
        *,
        bias: float,
        freq: float,
        real: float,
        imag: float,
        z: float | None = None,
        phase: float | None = None,
    ) -> bool:
        """Append Mott–Schottky sample. Left: 1/C² vs E；right: |Z| vs E."""
        if self._plot_mode != "impe":
            self.set_plot_mode("impe")
        e = float(bias)
        f_ac = float(freq)
        re = float(real)
        im = float(imag)
        key = f"{e:.8g}"
        if key in self._impe_seen:
            return False
        if re == 0.0 and im == 0.0:
            return False
        if f_ac <= 0 or f_ac != f_ac:
            return False
        # Series capacitance: C = -1 / (ω · Z'')
        omega = 2.0 * math.pi * f_ac
        if abs(im) < 1e-30:
            return False
        c = -1.0 / (omega * im)
        if c == 0.0 or c != c:
            return False
        inv_c2 = 1.0 / (c * c)
        if inv_c2 != inv_c2:  # NaN
            return False
        z_mod = float(z) if z is not None else math.hypot(re, im)
        self._impe_seen.add(key)
        self._xs.append(e)  # E
        self._es.append(inv_c2)  # 1/C²
        self._is.append(z_mod)  # |Z|
        self._phases.append(float(phase) if phase is not None else 0.0)
        self._schedule_plot_flush()
        return True

    def set_device_info(self, sn: str, lib: str) -> None:
        self.lbl_sn.setText(f"SN {sn} · Lib {lib}")

    def apply_theme(self, theme: str) -> None:
        dark = theme != "light"
        bg = "#0a1520" if dark else "#ffffff"
        axis = "#9bb0c4" if dark else "#5a6f82"
        for p in (self.plot_e, self.plot_i):
            p.setBackground(bg)
            p.getAxis("left").setPen(axis)
            p.getAxis("bottom").setPen(axis)
            p.getAxis("left").setTextPen(axis)
            p.getAxis("bottom").setTextPen(axis)
from __future__ import annotations
from app.i18n import tr

"""Device parameter forms + step builders for mission editor."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

_SPIN_W = 130
_COMBO_W = 160


def _lab(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return lab


def _grid(parent: QWidget) -> QGridLayout:
    g = QGridLayout(parent)
    g.setContentsMargins(0, 0, 0, 0)
    g.setHorizontalSpacing(8)
    g.setVerticalSpacing(4)
    # 两列字段 + 右侧弹性空白，整体居左
    g.setColumnStretch(0, 0)
    g.setColumnStretch(1, 0)
    g.setColumnStretch(2, 0)
    g.setColumnStretch(3, 0)
    g.setColumnStretch(4, 1)
    return g


def _pack_pairs(grid: QGridLayout, pairs: list[tuple[QLabel, QWidget]]) -> None:
    """Place (label, widget) pairs as 2 columns per row (4 grid cells).

    Never setParent(None) then show(): an orphaned widget becomes a top-level
    window and briefly flashes the app logo/icon before re-parenting.
    """
    host = grid.parentWidget()
    while grid.count():
        item = grid.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
    for i, (lbl, w) in enumerate(pairs):
        r, col = divmod(i, 2)
        c0 = col * 2
        # Keep (or restore) parent before show — addWidget alone is enough to show,
        # but keep widgets parented to the params host so they never float.
        if host is not None:
            if lbl.parent() is not host:
                lbl.setParent(host)
            if w.parent() is not host:
                w.setParent(host)
        grid.addWidget(lbl, r, c0)
        grid.addWidget(w, r, c0 + 1)
        lbl.show()
        w.show()


def _tip_line(text: str) -> QLabel:
    """Single-line hint under fields (compact, no wrap)."""
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(False)
    lab.setContentsMargins(0, 0, 0, 0)
    lab.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def _cap(w: QWidget, width: int) -> QWidget:
    w.setMaximumWidth(width)
    w.setMinimumWidth(min(80, width))
    w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    return w


def _stretch_line(w: QWidget) -> QWidget:
    w.setMinimumWidth(120)
    w.setMaximumWidth(16777215)
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return w


def _hrow(*widgets: QWidget) -> QWidget:
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    for w in widgets:
        row.addWidget(w)
    row.addStretch(1)
    return wrap


class AnalyzerForm(QWidget):
    """Mission-editor form for CS100M methods — params align with analyzer_page / Set*Params."""

    METHODS = ["OCP", "Pot", "Gal", "LSV", "CV", "EIS", "DPV", "IMPE"]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self.method = QComboBox()
        self.method.addItems(self.METHODS)
        _cap(self.method, _COMBO_W)


        self.wait = QDoubleSpinBox()
        self.wait.setRange(0, 1e4)
        self.wait.setDecimals(1)
        self.wait.setValue(3)
        self.wait.setSuffix(" s")
        _cap(self.wait, _SPIN_W)

        self.time = QDoubleSpinBox()
        self.time.setRange(0.1, 1e6)
        self.time.setDecimals(1)
        self.time.setValue(100)
        self.time.setSuffix(" s")
        _cap(self.time, _SPIN_W)

        self.freq = QDoubleSpinBox()
        self.freq.setRange(0.1, 1e5)
        self.freq.setDecimals(1)
        self.freq.setValue(1)
        self.freq.setSuffix(" Hz")
        _cap(self.freq, _SPIN_W)

        self.pot = QDoubleSpinBox()
        self.pot.setRange(-10, 10)
        self.pot.setDecimals(4)
        self.pot.setValue(0.0)
        self.pot.setSuffix(" V")
        _cap(self.pot, _SPIN_W)

        self.current = QDoubleSpinBox()
        self.current.setRange(-1, 1)
        self.current.setDecimals(6)
        self.current.setValue(0.001)
        self.current.setSuffix(" A")
        _cap(self.current, _SPIN_W)

        self.e1 = QDoubleSpinBox()
        self.e1.setRange(-10, 10)
        self.e1.setDecimals(3)
        self.e1.setValue(0.0)
        self.e1.setSuffix(" V")
        _cap(self.e1, _SPIN_W)

        self.e2 = QDoubleSpinBox()
        self.e2.setRange(-10, 10)
        self.e2.setDecimals(3)
        self.e2.setValue(0.8)
        self.e2.setSuffix(" V")
        _cap(self.e2, _SPIN_W)

        self.e3 = QDoubleSpinBox()
        self.e3.setRange(-10, 10)
        self.e3.setDecimals(3)
        self.e3.setValue(0.8)
        self.e3.setSuffix(" V")
        _cap(self.e3, _SPIN_W)

        self.e4 = QDoubleSpinBox()
        self.e4.setRange(-10, 10)
        self.e4.setDecimals(3)
        self.e4.setValue(0.0)
        self.e4.setSuffix(" V")
        _cap(self.e4, _SPIN_W)

        self.init_e = QDoubleSpinBox()
        self.init_e.setRange(-10, 10)
        self.init_e.setDecimals(4)
        self.init_e.setValue(0.0)
        self.init_e.setSuffix(" V")
        _cap(self.init_e, _SPIN_W)

        self.final_e = QDoubleSpinBox()
        self.final_e.setRange(-10, 10)
        self.final_e.setDecimals(4)
        self.final_e.setValue(0.8)
        self.final_e.setSuffix(" V")
        _cap(self.final_e, _SPIN_W)

        self.rate = QDoubleSpinBox()
        self.rate.setRange(1e-6, 10)
        self.rate.setDecimals(6)
        self.rate.setValue(0.05)
        self.rate.setSuffix(" V/s")
        _cap(self.rate, _SPIN_W)

        self.cycles = QSpinBox()
        self.cycles.setRange(1, 10000)
        self.cycles.setValue(1)
        _cap(self.cycles, _SPIN_W)

        self.init_f = QDoubleSpinBox()
        self.init_f.setRange(1e-3, 1e7)
        self.init_f.setDecimals(1)
        self.init_f.setValue(100000)
        self.init_f.setSuffix(" Hz")
        _cap(self.init_f, _SPIN_W)

        self.final_f = QDoubleSpinBox()
        self.final_f.setRange(1e-3, 1e7)
        self.final_f.setDecimals(3)
        self.final_f.setValue(0.1)
        self.final_f.setSuffix(" Hz")
        _cap(self.final_f, _SPIN_W)

        self.bias = QDoubleSpinBox()
        self.bias.setRange(-10, 10)
        self.bias.setDecimals(3)
        self.bias.setValue(0.0)
        self.bias.setSuffix(" V")
        self.bias.setToolTip(
            "直流偏置 fSineBias（V）。勾选「相对开路」时下发 = OCP + 设定值"
        )
        _cap(self.bias, _SPIN_W)

        self.rel_ocp = QCheckBox(tr("mf.relative_ocp"))
        self.rel_ocp.setToolTip(
            "勾选：启动时 GetOcpValueEx 读开路电位，下发电位 = OCP + 设定值；"
            "未勾选：设定值相对参比电极（厂商默认）"
        )

        self.amp = QDoubleSpinBox()
        self.amp.setRange(0, 1)
        self.amp.setDecimals(3)
        self.amp.setValue(0.01)
        self.amp.setSuffix(" V")
        self.amp.setToolTip(
            "EIS 交流幅值（V）。厂商接口以 mV 接收，0.01 V = 10 mV（官方示例）"
        )
        _cap(self.amp, _SPIN_W)

        self.points = QSpinBox()
        self.points.setRange(1, 500)
        self.points.setValue(60)
        _cap(self.points, _SPIN_W)

        # DPV
        self.dpv_init = QDoubleSpinBox()
        self.dpv_init.setRange(-1e6, 1e6)
        self.dpv_init.setDecimals(3)
        self.dpv_init.setValue(0.5)
        self.dpv_init.setSuffix(" V")
        _cap(self.dpv_init, _SPIN_W)

        self.dpv_final = QDoubleSpinBox()
        self.dpv_final.setRange(-1e6, 1e6)
        self.dpv_final.setDecimals(3)
        self.dpv_final.setValue(0.1)
        self.dpv_final.setSuffix(" V")
        _cap(self.dpv_final, _SPIN_W)

        self.inc = QDoubleSpinBox()
        self.inc.setRange(-1e6, 1e6)
        self.inc.setDecimals(4)
        self.inc.setValue(0.004)
        self.inc.setSuffix(" V")
        _cap(self.inc, _SPIN_W)

        self.dpv_amp = QDoubleSpinBox()
        self.dpv_amp.setRange(-1e6, 1e6)
        self.dpv_amp.setDecimals(3)
        self.dpv_amp.setValue(0.05)
        self.dpv_amp.setSuffix(" V")
        _cap(self.dpv_amp, _SPIN_W)

        self.width = QDoubleSpinBox()
        self.width.setRange(0, 1e6)
        self.width.setDecimals(3)
        self.width.setValue(0.05)
        self.width.setSuffix(" s")
        _cap(self.width, _SPIN_W)

        self.period = QDoubleSpinBox()
        self.period.setRange(0, 1e6)
        self.period.setDecimals(3)
        self.period.setValue(0.5)
        self.period.setSuffix(" s")
        _cap(self.period, _SPIN_W)

        self.sample = QDoubleSpinBox()
        self.sample.setRange(0.1, 1e6)
        self.sample.setDecimals(1)
        self.sample.setValue(1)
        self.sample.setSuffix(" Hz")
        _cap(self.sample, _SPIN_W)

        self._lbl_wait = _lab(tr("mf.lbl_wait"))
        self._lbl_time = _lab(tr("mf.lbl_time"))
        self._lbl_freq = _lab(tr("mf.lbl_freq"))
        self._lbl_pot = _lab(tr("mf.lbl_pot"))
        self._lbl_current = _lab(tr("mf.lbl_current"))
        self._lbl_e1 = _lab("E1")
        self._lbl_e2 = _lab("E2")
        self._lbl_e3 = _lab("E3")
        self._lbl_e4 = _lab("E4")
        self._lbl_init_e = _lab(tr("mf.lbl_init_e"))
        self._lbl_final_e = _lab(tr("mf.lbl_final_e"))
        self._lbl_rate = _lab(tr("mf.lbl_rate"))
        self._lbl_cycles = _lab(tr("mf.lbl_cycles"))
        self._lbl_init_f = _lab(tr("mf.lbl_init_f"))
        self._lbl_final_f = _lab(tr("mf.lbl_final_f"))
        self._lbl_bias = _lab(tr("mf.lbl_bias"))
        self._lbl_rel_ocp = _lab("")
        self._lbl_amp = _lab(tr("mf.lbl_amp"))
        self._lbl_points = _lab(tr("mf.lbl_points"))
        self._lbl_dpv_init = _lab(tr("mf.lbl_init_e"))
        self._lbl_dpv_final = _lab(tr("mf.lbl_final_e"))
        self._lbl_inc = _lab(tr("mf.lbl_inc"))
        self._lbl_dpv_amp = _lab(tr("mf.lbl_dpv_amp"))
        self._lbl_width = _lab(tr("mf.lbl_width"))
        self._lbl_period = _lab(tr("mf.lbl_period"))
        self._lbl_sample = _lab(tr("mf.lbl_sample"))

        # 选择框单独一行（居左）
        sel = QHBoxLayout()
        sel.setContentsMargins(0, 0, 0, 0)
        sel.setSpacing(8)
        sel.addWidget(_lab(tr("mf.lbl_method")))
        sel.addWidget(self.method)
        tip = _tip_line("Aligns params to Set*Params · use wait_end / stop after")
        sel.addWidget(tip)
        sel.addStretch(1)
        root.addLayout(sel)

        # 联动参数：单独区域，按方法重排，一行 2 列
        self._params_host = QWidget()
        self._params_host.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        self._params_grid = _grid(self._params_host)
        root.addWidget(self._params_host, 0, Qt.AlignmentFlag.AlignLeft)

        self._all_pairs: list[tuple[QLabel, QWidget]] = [
            (self._lbl_wait, self.wait),
            (self._lbl_time, self.time),
            (self._lbl_freq, self.freq),
            (self._lbl_pot, self.pot),
            (self._lbl_current, self.current),
            (self._lbl_cycles, self.cycles),
            (self._lbl_init_e, self.init_e),
            (self._lbl_final_e, self.final_e),
            (self._lbl_rate, self.rate),
            (self._lbl_e1, self.e1),
            (self._lbl_e2, self.e2),
            (self._lbl_e3, self.e3),
            (self._lbl_e4, self.e4),
            (self._lbl_init_f, self.init_f),
            (self._lbl_final_f, self.final_f),
            (self._lbl_bias, self.bias),
            (self._lbl_rel_ocp, self.rel_ocp),
            (self._lbl_amp, self.amp),
            (self._lbl_points, self.points),
            (self._lbl_dpv_init, self.dpv_init),
            (self._lbl_dpv_final, self.dpv_final),
            (self._lbl_inc, self.inc),
            (self._lbl_dpv_amp, self.dpv_amp),
            (self._lbl_width, self.width),
            (self._lbl_period, self.period),
            (self._lbl_sample, self.sample),
        ]
        # Parent to host before any show() — orphan QWidgets are top-level windows.
        for lbl, w in self._all_pairs:
            lbl.setParent(self._params_host)
            w.setParent(self._params_host)
            lbl.hide()
            w.hide()

        self.method.currentTextChanged.connect(self._on_method_changed)
        self._loading_steps = False
        self._sync_method_fields()

    def _pairs_for_method(self, m: str) -> list[tuple[QLabel, QWidget]]:
        if m == "OCP":
            return [(self._lbl_time, self.time), (self._lbl_freq, self.freq)]
        if m == "Pot":
            return [
                (self._lbl_wait, self.wait),
                (self._lbl_pot, self.pot),
                (self._lbl_rel_ocp, self.rel_ocp),
                (self._lbl_time, self.time),
                (self._lbl_freq, self.freq),
            ]
        if m == "Gal":
            return [
                (self._lbl_wait, self.wait),
                (self._lbl_current, self.current),
                (self._lbl_time, self.time),
                (self._lbl_freq, self.freq),
            ]
        if m == "LSV":
            return [
                (self._lbl_wait, self.wait),
                (self._lbl_init_e, self.init_e),
                (self._lbl_final_e, self.final_e),
                (self._lbl_rel_ocp, self.rel_ocp),
                (self._lbl_rate, self.rate),
                (self._lbl_freq, self.freq),
            ]
        if m == "CV":
            return [
                (self._lbl_wait, self.wait),
                (self._lbl_e1, self.e1),
                (self._lbl_e2, self.e2),
                (self._lbl_e3, self.e3),
                (self._lbl_e4, self.e4),
                (self._lbl_rel_ocp, self.rel_ocp),
                (self._lbl_rate, self.rate),
                (self._lbl_freq, self.freq),
                (self._lbl_cycles, self.cycles),
            ]
        if m == "EIS":
            self._lbl_init_f.setText(tr("mf.lbl_init_f_eis"))
            return [
                (self._lbl_init_f, self.init_f),
                (self._lbl_final_f, self.final_f),
                (self._lbl_bias, self.bias),
                (self._lbl_rel_ocp, self.rel_ocp),
                (self._lbl_amp, self.amp),
                (self._lbl_points, self.points),
            ]
        if m == "IMPE":
            self._lbl_init_f.setText(tr("mf.lbl_freq_swv"))
            self._lbl_inc.setText(tr("mf.lbl_inc_swv"))
            return [
                (self._lbl_init_f, self.init_f),
                (self._lbl_amp, self.amp),
                (self._lbl_init_e, self.init_e),
                (self._lbl_final_e, self.final_e),
                (self._lbl_rel_ocp, self.rel_ocp),
                (self._lbl_inc, self.inc),
            ]
        # DPV
        self._lbl_inc.setText(tr("mf.lbl_inc"))
        return [
            (self._lbl_wait, self.wait),
            (self._lbl_dpv_init, self.dpv_init),
            (self._lbl_dpv_final, self.dpv_final),
            (self._lbl_rel_ocp, self.rel_ocp),
            (self._lbl_inc, self.inc),
            (self._lbl_dpv_amp, self.dpv_amp),
            (self._lbl_width, self.width),
            (self._lbl_period, self.period),
            (self._lbl_sample, self.sample),
        ]

    def _on_method_changed(self, *_args) -> None:
        m = self.method.currentText()
        if not self._loading_steps and m == "IMPE":
            # Shared init_f/inc widgets default to EIS/DPV; apply Mott–Schottky values.
            self.init_f.setValue(1000)
            self.amp.setValue(0.01)
            self.init_e.setValue(-0.5)
            self.final_e.setValue(0.5)
            self.inc.setValue(0.05)
        self._sync_method_fields()

    def _sync_method_fields(self, *_args) -> None:
        want = self._pairs_for_method(self.method.currentText())
        want_ids = {id(x) for pair in want for x in pair}
        for lbl, w in self._all_pairs:
            if id(lbl) not in want_ids:
                lbl.hide()
                w.hide()
        _pack_pairs(self._params_grid, want)
        self._params_host.adjustSize()
        self.adjustSize()
        self.updateGeometry()

    def load_steps(self, steps: list[dict]) -> None:
        self._loading_steps = True
        method = "OCP"
        try:
            for s in steps:
                op = str(s.get("op", "")).lower()
                method_map = {
                    "ocp": "OCP",
                    "pot": "Pot",
                    "gal": "Gal",
                    "lsv": "LSV",
                    "cv": "CV",
                    "eis": "EIS",
                    "dpv": "DPV",
                    "impe": "IMPE",
                }
                if op not in method_map:
                    continue
                method = method_map[op]
                if op == "ocp":
                    self.time.setValue(float(s.get("time", 30)))
                    self.freq.setValue(float(s.get("freq", 1)))
                elif op == "pot":
                    self.wait.setValue(float(s.get("wait", 0)))
                    self.pot.setValue(float(s.get("pot", 0)))
                    self.time.setValue(float(s.get("time", 30)))
                    self.freq.setValue(float(s.get("freq", 1)))
                    self._load_rel_ocp(s)
                elif op == "gal":
                    self.wait.setValue(float(s.get("wait", 0)))
                    self.current.setValue(float(s.get("current", 1e-3)))
                    self.time.setValue(float(s.get("time", 30)))
                    self.freq.setValue(float(s.get("freq", 1)))
                elif op == "cv":
                    self.wait.setValue(float(s.get("wait", 0)))
                    self.e1.setValue(float(s.get("e1", 0)))
                    self.e2.setValue(float(s.get("e2", 0.8)))
                    self.e3.setValue(float(s.get("e3", s.get("e2", 0.8))))
                    self.e4.setValue(float(s.get("e4", s.get("e1", 0))))
                    self.rate.setValue(float(s.get("rate", 0.05)))
                    self.cycles.setValue(int(s.get("cycles", 1)))
                    self.freq.setValue(float(s.get("freq", 1)))
                    self._load_rel_ocp(s)
                elif op == "lsv":
                    self.wait.setValue(float(s.get("wait", 0)))
                    self.init_e.setValue(float(s.get("init", -0.2)))
                    self.final_e.setValue(float(s.get("final", 0.6)))
                    self.rate.setValue(float(s.get("rate", 0.05)))
                    self.freq.setValue(float(s.get("freq", 1)))
                    self._load_rel_ocp(s)
                elif op == "eis":
                    self.init_f.setValue(float(s.get("init_f", 100000)))
                    self.final_f.setValue(float(s.get("final_f", 0.1)))
                    self.bias.setValue(float(s.get("bias", 0)))
                    self.bias.setEnabled(True)
                    self._load_rel_ocp(s)
                    self.amp.setValue(float(s.get("amp", 0.01)))
                    self.points.setValue(int(s.get("points", 60)))
                elif op == "dpv":
                    self.wait.setValue(float(s.get("wait", 0)))
                    self.dpv_init.setValue(float(s.get("init", 0.5)))
                    self.dpv_final.setValue(float(s.get("final", 0.1)))
                    self.inc.setValue(float(s.get("inc", 0.004)))
                    self.dpv_amp.setValue(float(s.get("amp", 0.05)))
                    self.width.setValue(float(s.get("width", 0.05)))
                    self.period.setValue(float(s.get("period", 0.5)))
                    self.sample.setValue(float(s.get("sample", 1)))
                    self._load_rel_ocp(s)
                elif op == "impe":
                    self.init_f.setValue(float(s.get("freq", 1000)))
                    self.amp.setValue(float(s.get("amp", 0.01)))
                    self.init_e.setValue(float(s.get("init", -0.5)))
                    self.final_e.setValue(float(s.get("final", 0.5)))
                    self.inc.setValue(float(s.get("inc", 0.05)))
                    self._load_rel_ocp(s)
                break
            idx = self.method.findText(method)
            if idx >= 0:
                self.method.setCurrentIndex(idx)
            self._sync_method_fields()
        finally:
            self._loading_steps = False

    def _load_rel_ocp(self, step: dict) -> None:
        """Load rel_ocp; accept legacy bias_auto_ocp."""
        if "rel_ocp" in step:
            self.rel_ocp.setChecked(bool(step.get("rel_ocp")))
        else:
            self.rel_ocp.setChecked(bool(step.get("bias_auto_ocp", False)))

    def build_steps(self) -> list[dict]:
        method = self.method.currentText()
        if method == "OCP":
            body = {"op": "ocp", "time": self.time.value(), "freq": self.freq.value()}
            timeout = max(120.0, self.time.value() * 2)
        elif method == "Pot":
            body = {
                "op": "pot",
                "wait": self.wait.value(),
                "pot": self.pot.value(),
                "rel_ocp": self.rel_ocp.isChecked(),
                "time": self.time.value(),
                "freq": self.freq.value(),
            }
            timeout = max(120.0, self.time.value() * 2 + self.wait.value())
        elif method == "Gal":
            body = {
                "op": "gal",
                "wait": self.wait.value(),
                "current": self.current.value(),
                "time": self.time.value(),
                "freq": self.freq.value(),
            }
            timeout = max(120.0, self.time.value() * 2 + self.wait.value())
        elif method == "LSV":
            body = {
                "op": "lsv",
                "wait": self.wait.value(),
                "init": self.init_e.value(),
                "final": self.final_e.value(),
                "rel_ocp": self.rel_ocp.isChecked(),
                "rate": self.rate.value(),
                "freq": self.freq.value(),
            }
            rate = abs(float(self.rate.value())) or 0.05
            sweep_s = abs(float(self.final_e.value()) - float(self.init_e.value())) / rate
            # Must cover wait + full sweep; old fixed 600s timed out slow scans (log: wait_end timeout)
            timeout = max(600.0, float(self.wait.value()) + sweep_s * 1.5 + 120.0)
        elif method == "CV":
            body = {
                "op": "cv",
                "wait": self.wait.value(),
                "e1": self.e1.value(),
                "e2": self.e2.value(),
                "e3": self.e3.value(),
                "e4": self.e4.value(),
                "rel_ocp": self.rel_ocp.isChecked(),
                "rate": self.rate.value(),
                "freq": self.freq.value(),
                "cycles": self.cycles.value(),
            }
            rate = abs(float(self.rate.value())) or 0.05
            path = (
                abs(float(self.e2.value()) - float(self.e1.value()))
                + abs(float(self.e3.value()) - float(self.e2.value()))
                + abs(float(self.e4.value()) - float(self.e3.value()))
                + abs(float(self.e1.value()) - float(self.e4.value()))
            )
            timeout = max(
                1200.0,
                float(self.wait.value())
                + (path / rate) * max(1, int(self.cycles.value())) * 1.5
                + 120.0,
            )
        elif method == "EIS":
            body = {
                "op": "eis",
                "init_f": self.init_f.value(),
                "final_f": self.final_f.value(),
                "bias": self.bias.value(),
                "rel_ocp": self.rel_ocp.isChecked(),
                "amp": self.amp.value(),
                "points": self.points.value(),
            }
            timeout = 3600.0
        elif method == "IMPE":
            body = {
                "op": "impe",
                "freq": self.init_f.value(),
                "amp": self.amp.value(),
                "init": self.init_e.value(),
                "final": self.final_e.value(),
                "rel_ocp": self.rel_ocp.isChecked(),
                "inc": self.inc.value(),
            }
            timeout = 3600.0
        else:  # DPV
            body = {
                "op": "dpv",
                "wait": self.wait.value(),
                "init": self.dpv_init.value(),
                "final": self.dpv_final.value(),
                "rel_ocp": self.rel_ocp.isChecked(),
                "inc": self.inc.value(),
                "amp": self.dpv_amp.value(),
                "width": self.width.value(),
                "period": self.period.value(),
                "sample": self.sample.value(),
            }
            timeout = 1800.0
        return [body, {"op": "wait_end", "timeout_s": timeout}, {"op": "stop"}]


class MotorForm(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self.rpm = QDoubleSpinBox()
        self.rpm.setRange(0.1, 30)
        self.rpm.setValue(10)
        self.rpm.setSuffix(" rpm")
        _cap(self.rpm, _SPIN_W)

        self.deg = QDoubleSpinBox()
        self.deg.setRange(0.1, 3600)
        self.deg.setValue(22.5)
        self.deg.setSuffix(" °")
        _cap(self.deg, _SPIN_W)

        self.fwd = QCheckBox(tr("mf.motor_fwd"))
        self.fwd.setChecked(True)

        self.settle = QDoubleSpinBox()
        self.settle.setRange(0, 600)
        self.settle.setValue(8)
        self.settle.setSuffix(" s")
        _cap(self.settle, _SPIN_W)

        host = QWidget()
        g = _grid(host)
        _pack_pairs(
            g,
            [
                (_lab(tr("mf.lbl_speed")), self.rpm),
                (_lab(tr("mf.lbl_angle")), self.deg),
                (_lab(tr("mf.lbl_direction")), self.fwd),
                (_lab(tr("mf.lbl_settle")), self.settle),
            ],
        )
        root.addWidget(host, 0, Qt.AlignmentFlag.AlignLeft)
        tip = _tip_line("Set RPM then move by angle; delay then stop on arrival")
        root.addWidget(tip, 0, Qt.AlignmentFlag.AlignLeft)

    def load_steps(self, steps: list[dict]) -> None:
        for s in steps:
            op = str(s.get("op", "")).lower()
            if op == "set_speed":
                self.rpm.setValue(float(s.get("rpm", 10)))
            elif op == "move_deg":
                self.deg.setValue(float(s.get("deg", 22.5)))
                self.fwd.setChecked(bool(s.get("forward", True)))
            elif op == "delay_s":
                self.settle.setValue(float(s.get("value", 8)))

    def build_steps(self) -> list[dict]:
        return [
            {"op": "set_speed", "rpm": self.rpm.value()},
            {"op": "move_deg", "deg": self.deg.value(), "forward": self.fwd.isChecked()},
            {"op": "delay_s", "value": self.settle.value()},
            {"op": "stop"},
        ]


class RelayForm(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.actions = QTextEdit()
        self.actions.setPlaceholderText(
            tr("mf.relay_actions_tip")
        )
        self.actions.setFixedHeight(88)
        self.actions.setMinimumWidth(240)
        self.actions.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(_lab(tr("mf.lbl_relay_actions")))
        row.addWidget(self.actions, 1)
        root.addLayout(row)
        root.addWidget(
            _tip_line(
                "One command per line · open n / close n (n = channel) · delay s · all_open / all_close"
            ),
            0,
            Qt.AlignmentFlag.AlignLeft,
        )

    def load_steps(self, steps: list[dict]) -> None:
        lines: list[str] = []
        for s in steps:
            op = str(s.get("op", "")).lower()
            if op == "delay_s":
                lines.append(f"delay {s.get('value', 1)}")
            elif op in ("all_open", "all_close"):
                lines.append(op)
            elif op in ("open", "close", "jog", "latch", "interlock"):
                lines.append(f"{op} {s.get('channel', 1)}")
        self.actions.setPlainText("\n".join(lines) or "open 1\ndelay 1\nclose 1")

    def build_steps(self) -> list[dict]:
        out: list[dict] = []
        for raw in self.actions.toPlainText().splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            op = parts[0].lower()
            if op == "delay" and len(parts) >= 2:
                out.append({"op": "delay_s", "value": float(parts[1])})
            elif op in ("all_open", "all_close"):
                out.append({"op": op})
            elif op in ("open", "close", "jog", "latch", "interlock"):
                ch = int(parts[1]) if len(parts) >= 2 else 1
                out.append({"op": op, "channel": ch})
            else:
                raise ValueError(f"Cannot parse relay action: {line}")
        if not out:
            raise ValueError("Relay node needs at least one action")
        return out


class CtdForm(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self.mode = QComboBox()
        self.mode.addItems(["SCAN", "MONITOR", "VERSION+SCAN"])
        _cap(self.mode, _COMBO_W)

        self.mon_s = QDoubleSpinBox()
        self.mon_s.setRange(1, 86400)
        self.mon_s.setValue(60)
        self.mon_s.setSuffix(" s")
        _cap(self.mon_s, _SPIN_W)

        self._lbl_mon = _lab(tr("mf.lbl_mon_time"))

        # 选择框单独一行
        sel = QHBoxLayout()
        sel.setContentsMargins(0, 0, 0, 0)
        sel.setSpacing(8)
        sel.addWidget(_lab(tr("mf.lbl_acq_mode")))
        sel.addWidget(self.mode)
        tip = _tip_line("SCAN: single read · MONITOR: continuous · VERSION+SCAN: read version first")
        sel.addWidget(tip)
        sel.addStretch(1)
        root.addLayout(sel)

        # 联动参数单独区域，一行两列
        self._params_host = QWidget()
        self._params_grid = _grid(self._params_host)
        root.addWidget(self._params_host, 0, Qt.AlignmentFlag.AlignLeft)
        self._lbl_mon.setParent(self._params_host)
        self.mon_s.setParent(self._params_host)
        self._lbl_mon.hide()
        self.mon_s.hide()

        self.mode.currentTextChanged.connect(self._sync_mode)
        self._sync_mode()

    def _sync_mode(self, *_args) -> None:
        if self.mode.currentText() == "MONITOR":
            _pack_pairs(self._params_grid, [(self._lbl_mon, self.mon_s)])
            self._params_host.show()
        else:
            _pack_pairs(self._params_grid, [])
            self._params_host.hide()
        self.adjustSize()
        self.updateGeometry()

    def load_steps(self, steps: list[dict]) -> None:
        ops = [str(s.get("op", "")).lower() for s in steps]
        if "monitor_start" in ops:
            self.mode.setCurrentText("MONITOR")
            for s in steps:
                if str(s.get("op")).lower() == "delay_s":
                    self.mon_s.setValue(float(s.get("value", 60)))
                    break
        elif "command" in ops:
            self.mode.setCurrentText("VERSION+SCAN")
        else:
            self.mode.setCurrentText("SCAN")
        self._sync_mode()

    def build_steps(self) -> list[dict]:
        mode = self.mode.currentText()
        if mode == "MONITOR":
            return [
                {"op": "monitor_start"},
                {"op": "delay_s", "value": self.mon_s.value()},
                {"op": "monitor_stop"},
            ]
        if mode == "VERSION+SCAN":
            return [{"op": "command", "cmd": "DISPLAY VERSION"}, {"op": "scan"}]
        return [{"op": "scan"}]


class DelayForm(QWidget):
    """Standalone timeline wait node (no physical device)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        self.value = QDoubleSpinBox()
        self.value.setRange(0.1, 86400)
        self.value.setDecimals(1)
        self.value.setValue(30)
        _cap(self.value, _SPIN_W)

        self.unit = QComboBox()
        self.unit.addItem(tr("mf.unit_sec"), 1.0)
        self.unit.addItem(tr("mf.unit_min"), 60.0)
        self.unit.addItem(tr("mf.unit_hour"), 3600.0)
        _cap(self.unit, 88)

        host = QWidget()
        g = _grid(host)
        _pack_pairs(g, [(_lab(tr("mf.lbl_delay_time")), _hrow(self.value, self.unit))])
        root.addWidget(host, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(
            _tip_line("Fires at the scheduled time · no serial port or analyzer occupied"),
            0,
            Qt.AlignmentFlag.AlignLeft,
        )

    def load_steps(self, steps: list[dict]) -> None:
        seconds = 30.0
        for s in steps:
            if str(s.get("op", "")).lower() == "delay_s":
                seconds = float(s.get("value", 30))
                break
        if seconds >= 3600 and abs(seconds % 3600) < 1e-6:
            self.unit.setCurrentIndex(2)
            self.value.setValue(seconds / 3600.0)
        elif seconds >= 60 and abs(seconds % 60) < 1e-6:
            self.unit.setCurrentIndex(1)
            self.value.setValue(seconds / 60.0)
        else:
            self.unit.setCurrentIndex(0)
            self.value.setValue(seconds)

    def seconds(self) -> float:
        return float(self.value.value()) * float(self.unit.currentData() or 1.0)

    def build_steps(self) -> list[dict]:
        return [{"op": "delay_s", "value": self.seconds()}]

    def suggest_label(self) -> str:
        from app.missions.stage_defaults import _format_delay_label

        return _format_delay_label(self.seconds())


class ScriptRefForm(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.path = QLineEdit()
        self.path.setPlaceholderText("analyzer/ocp_short.json")
        self.path.setMinimumWidth(200)
        self.path.setMaximumWidth(420)
        self.path.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(_lab(tr("mf.lbl_script_path")))
        row.addWidget(self.path, 1)
        row.addStretch(1)
        root.addLayout(row)
        root.addWidget(
            _tip_line("Path relative to script/ · reuse any existing leaf script"),
            0,
            Qt.AlignmentFlag.AlignLeft,
        )
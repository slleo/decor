from __future__ import annotations
from app.i18n import tr, Translator

import copy
import json
import logging
from pathlib import Path

from PySide6.QtCore import QPoint, QRegularExpression, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.missions.loader import (
    PackageDoc,
    mission_to_dict,
    safe_filename,
    save_package,
    suite_to_dict,
    validate_mission_dict,
    validate_suite_dict,
)
from app.missions.models import (
    CompleteWhen,
    Condition,
    CompleteMode,
    Concurrency,
    MissionDoc,
    OnFail,
    OnOffline,
    Schedule,
    Stage,
    SuiteDoc,
    SuiteItem,
)
from app.missions.runner import RunSnapshot
from app.missions.stage_defaults import make_delay_stage, make_stage
from app.ui import dialogs
from app.ui import icons as ic
from app.ui.pages._mission_forms import (
    AnalyzerForm,
    CtdForm,
    DelayForm,
    MotorForm,
    RelayForm,
    ScriptRefForm,
)
from app.ui.pages._mission_swimlanes import MissionSwimlanePanel
from app.ui.widgets.page_header import make_page_header, update_page_header

log = logging.getLogger("decor.mission_page")

_ROLE_NAME = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1
_COL_CHECK = 0
_COL_NAME = 1
_COL_TYPE = 2
_COL_STATUS = 3
_LIBRARY_UI_FILE = ".library_ui.json"
# 唯一标识：字母/数字/下划线，兼作配置文件名
_ID_RE = QRegularExpression(r"^[A-Za-z0-9_]+$")

# 允许空，或一个/多个 HH:MM（逗号分隔，可有空格）
_SCHEDULE_TIMES_RE = QRegularExpression(
    r"^$|^(?:[01]\d|2[0-3]):[0-5]\d(?:\s*,\s*(?:[01]\d|2[0-3]):[0-5]\d)*$"
)
_ONE_TIME_RE = QRegularExpression(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class _LegendGroupBox(QGroupBox):
    """GroupBox with compact chrome on the title row and/or bottom frame edge."""

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(title, parent)
        self._corner: QWidget | None = None
        self._bottom_corner: QWidget | None = None

    def set_corner_widget(self, widget: QWidget) -> None:
        self._corner = widget
        widget.setParent(self)
        widget.raise_()
        self._reposition_corner()

    def set_bottom_corner_widget(self, widget: QWidget) -> None:
        """Control that straddles the bottom frame line (parented to outer host).

        Must not be a child of this GroupBox — Qt clips children to the frame,
        so the overhanging half would be invisible.
        """
        self._bottom_corner = widget
        self._attach_bottom_corner()
        self._reposition_corner()

    def _attach_bottom_corner(self) -> None:
        btn = self._bottom_corner
        if btn is None:
            return
        # Prefer the GroupBox parent so the button can paint past our bottom edge
        host = self.parentWidget() or self
        if btn.parentWidget() is not host:
            btn.setParent(host)
        btn.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._reposition_corner()

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._reposition_corner()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._attach_bottom_corner()
        self._reposition_corner()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        btn = self._bottom_corner
        if btn is not None and btn.parentWidget() is not self:
            btn.hide()

    def _reposition_corner(self) -> None:
        margin = 8
        if self._corner is not None:
            self._corner.adjustSize()
            x = self.width() - self._corner.width() - margin
            self._corner.move(max(margin, x), 2)
            self._corner.raise_()
        btn = self._bottom_corner
        if btn is None:
            return
        self._attach_bottom_corner()
        btn.adjustSize()
        bw = btn.width()
        bh = btn.height()
        # Straddle the bottom border (half inside / half outside)
        local = QPoint(self.width() - bw - margin, self.height() - (bh // 2) - 1)
        host = btn.parentWidget()
        if host is None or host is self:
            btn.move(max(margin, local.x()), max(0, local.y()))
        else:
            pos = self.mapTo(host, local)
            btn.move(pos)
            btn.setVisible(self.isVisible())
        btn.raise_()


def _mk_icon_btn(tooltip: str, *, danger: bool = False) -> QToolButton:
    b = QToolButton()
    b.setObjectName("iconBtnDanger" if danger else "iconBtn")
    b.setAutoRaise(True)
    b.setFixedSize(22, 22)
    b.setIconSize(QSize(14, 14))
    b.setToolTip(tooltip)
    b.setToolTipDuration(4000)
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def _mk_run_row_icon_btn(tooltip: str) -> QToolButton:
    """Library up/down control — same height as 立即运行 / 终止."""
    b = QToolButton()
    b.setObjectName("runRowIconBtn")
    b.setAutoRaise(False)
    b.setFixedSize(28, 28)
    b.setIconSize(QSize(16, 16))
    b.setToolTip(tooltip)
    b.setToolTipDuration(4000)
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def _mk_corner_text_btn(text: str, tooltip: str) -> QToolButton:
    """Legend corner control: small icon + 11px caption (matches dirtyBadge)."""
    b = QToolButton()
    b.setObjectName("cornerTextBtn")
    b.setAutoRaise(False)
    b.setText(text)
    b.setIconSize(QSize(12, 12))
    b.setFixedHeight(20)
    b.setToolTip(tooltip)
    b.setToolTipDuration(4000)
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def _fit_compact_menu(menu: QMenu) -> None:
    """Keep menu close to content width without clipping item hover on the right."""

    def _on_show() -> None:
        menu.setMinimumWidth(0)
        menu.setMaximumWidth(16777215)
        fm = menu.fontMetrics()
        content = 0
        for act in menu.actions():
            if act.isSeparator() or not act.isVisible():
                continue
            text_w = fm.horizontalAdvance(act.text())
            icon_w = 16 if not act.icon().isNull() else 0
            gap = 6 if icon_w else 0
            content = max(content, icon_w + gap + text_w)
        # item padding L/R (4+8) + menu padding/border
        by_content = content + 28
        hint = menu.sizeHint().width()
        # sizeHint may still reserve a little gutter; trim lightly, never undershoot content
        menu.setFixedWidth(max(by_content, hint - 4, 96))

    menu.aboutToShow.connect(_on_show)


class _CurrentPageStack(QStackedWidget):
    """Stack that reports the current page's height (avoids empty gap under short forms)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.currentChanged.connect(self._on_page_changed)

    def _on_page_changed(self, *_args) -> None:
        self.updateGeometry()
        parent = self.parentWidget()
        if parent is not None:
            parent.updateGeometry()

    def sizeHint(self):
        w = self.currentWidget()
        return w.sizeHint() if w is not None else super().sizeHint()

    def minimumSizeHint(self):
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else super().minimumSizeHint()


class MissionPage(QWidget):
    reload_requested = Signal()
    run_requested = Signal(object)  # list[str] 勾选名称，按库表顺序
    abort_requested = Signal()
    scheduler_toggled = Signal(bool)

    def __init__(self, missions_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self.missions_dir = Path(missions_dir)
        self._missions: dict[str, MissionDoc] = {}
        self._suites: dict[str, SuiteDoc] = {}
        self._editing: PackageDoc | None = None
        self._stage_i = -1
        self._dirty = False
        self._loading_ui = False
        self._prefer_select: str | None = None
        self._lib_order: list[str] = []
        self._lib_checked: set[str] = set()
        self._load_library_ui()

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(4)
        self.page_header = make_page_header(
            tr("mission.title"),
            tr("mission.subtitle"),
            icon_name="timeline-clock-outline",
        )
        root.addWidget(self.page_header)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)


        left_col = QWidget()
        left_col.setMinimumWidth(280)
        left_col.setMaximumWidth(440)
        left_l = QVBoxLayout(left_col)
        left_l.setContentsMargins(0, 0, 0, 0)
        left_l.setSpacing(4)

        lib_box = _LegendGroupBox(tr("mission.library"))
        ll = QVBoxLayout(lib_box)
        ll.setContentsMargins(6, 10, 6, 6)
        ll.setSpacing(4)

        self.btn_lib_ops = _mk_corner_text_btn(tr("mission.btn_ops"), tr("mission.btn_ops_tip"))
        self.btn_lib_ops.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        lib_menu = QMenu(self.btn_lib_ops)
        lib_menu.setObjectName("compactMenu")
        self._lib_ops_menu = lib_menu
        for label, key in (
            (tr("mission.new"), "new_mission"),
            (tr("mission.new_suite"), "new_suite"),
            (tr("button.edit"), "duplicate"),
            (tr("button.delete"), "delete"),
        ):
            act = QAction(label, lib_menu)
            act.setData(key)
            lib_menu.addAction(act)
        self.btn_lib_ops.setMenu(lib_menu)
        _fit_compact_menu(lib_menu)
        lib_box.set_corner_widget(self.btn_lib_ops)

        self.pkg_table = QTableWidget(0, 4)
        self.pkg_table.setObjectName("pkgLibTable")
        self.pkg_table.setHorizontalHeaderLabels(["", tr("label.name"), tr("label.type"), tr("group.status")])
        self.pkg_table.verticalHeader().setVisible(False)
        self.pkg_table.verticalHeader().setDefaultSectionSize(26)
        self.pkg_table.setAlternatingRowColors(True)
        self.pkg_table.setShowGrid(False)
        self.pkg_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pkg_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.pkg_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pkg_table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.pkg_table.setCornerButtonEnabled(False)
        hdr = self.pkg_table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hdr.setFixedHeight(24)
        hdr.setSectionResizeMode(_COL_CHECK, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(_COL_NAME, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(_COL_TYPE, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(_COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        ll.addWidget(self.pkg_table, 1)

        run_row = QHBoxLayout()
        run_row.setSpacing(4)
        run_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.btn_lib_refresh = _mk_run_row_icon_btn(tr("mission.btn_refresh_tip"))
        self.btn_lib_refresh.setToolTip(tr("mission.btn_refresh_tip"))
        self.btn_lib_up = _mk_run_row_icon_btn(tr("mission.btn_up_tip"))
        self.btn_lib_down = _mk_run_row_icon_btn(tr("mission.btn_down_tip"))
        self.btn_lib_up.setToolTip(tr("mission.btn_up_tip"))
        self.btn_lib_down.setToolTip(tr("mission.btn_down_tip"))
        self.btn_run = _mk_run_row_icon_btn(tr("mission.btn_run_tip"))
        self.btn_run.setObjectName("primaryBtn")
        self.btn_abort = _mk_run_row_icon_btn(tr("mission.btn_abort_tip"))
        self.btn_abort.setObjectName("dangerBtn")
        self.btn_abort.setEnabled(False)
        self.btn_timer = QToolButton()
        self.btn_timer.setObjectName("runRowTimerBtn")
        self.btn_timer.setAutoRaise(False)
        self.btn_timer.setFixedSize(28, 28)
        self.btn_timer.setIconSize(QSize(16, 16))
        self.btn_timer.setToolTip(tr("mission.btn_timer_tip"))
        self.btn_timer.setToolTipDuration(4000)
        self.btn_timer.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_timer.setCursor(Qt.CursorShape.PointingHandCursor)
        self._countdown_left: int | None = None
        self._countdown_default_s = 60
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)
        run_row.addWidget(self.btn_lib_refresh)
        run_row.addWidget(self.btn_lib_up)
        run_row.addWidget(self.btn_lib_down)
        run_row.addWidget(self.btn_run)
        run_row.addWidget(self.btn_abort)
        run_row.addWidget(self.btn_timer)
        run_row.addStretch(1)
        ll.addLayout(run_row)
        from app.ui.widgets.busy_button import BusyButton

        self._run_busy = BusyButton(
            self.btn_run,
            idle_text="",
            idle_icon="play",
            idle_color="primary",
            busy_text="",
            busy_icon="loading",
            busy_color="accent",
        )
        self._theme_name = "dark"
        self.chk_sched_global = QCheckBox(tr("mission.enable_schedule"))
        self.chk_sched_global.setChecked(True)
        ll.addWidget(self.chk_sched_global)

        left_l.addWidget(lib_box, 1)
        split.addWidget(left_col)


        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)

        meta = _LegendGroupBox(tr("mission.properties"))
        meta.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.meta_box = meta
        corner = QWidget()
        corner_lay = QHBoxLayout(corner)
        corner_lay.setContentsMargins(0, 0, 0, 0)
        corner_lay.setSpacing(6)
        self.lbl_dirty = QLabel(tr("mission.dirty"))
        self.lbl_dirty.setObjectName("dirtyBadge")
        self.lbl_dirty.setToolTip(tr("mission.dirty_tip"))
        self.lbl_dirty.hide()
        self.btn_view_lanes = QPushButton(tr("mission.btn_view_lanes"))
        self.btn_view_lanes.setObjectName("ghostBtnCompact")
        self.btn_view_lanes.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_lanes.setToolTip(
            tr("mission.btn_view_lanes_tip")
        )
        self.btn_view_lanes.setFixedHeight(20)
        self.btn_view_lanes.setIconSize(QSize(12, 12))
        corner_lay.addWidget(self.lbl_dirty)
        corner_lay.addWidget(self.btn_view_lanes)
        meta.set_corner_widget(corner)
        self._meta_corner = corner
        self._lane_preview = False
        self._meta_collapsed = False

        meta_root = QVBoxLayout(meta)
        # Extra bottom pad so last row clears the fold button on the frame line
        meta_root.setContentsMargins(8, 6, 8, 10)
        meta_root.setSpacing(2)

        # Always visible: 唯一标识 + 名称/样品
        id_row = QWidget()
        mg = QGridLayout(id_row)
        mg.setContentsMargins(0, 0, 0, 0)
        mg.setHorizontalSpacing(8)
        mg.setVerticalSpacing(4)
        self.ed_id = QLineEdit()
        self.ed_id.setPlaceholderText(tr("mission.id_placeholder"))
        self.ed_id.setValidator(QRegularExpressionValidator(_ID_RE, self))
        self.ed_id.setToolTip(tr("mission.id_tip"))
        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText(tr("mission.title_placeholder"))
        self.ed_times = QLineEdit()
        self.ed_times.setPlaceholderText(tr("mission.times_placeholder"))
        self.ed_times.setValidator(QRegularExpressionValidator(_SCHEDULE_TIMES_RE, self))
        self.ed_times.setToolTip(tr("mission.times_tip"))
        self.ed_desc = QLineEdit()
        self.chk_enabled = QCheckBox(tr("mission.chk_enabled"))
        self.chk_enabled.setChecked(True)
        self.chk_sched = QCheckBox(tr("mission.chk_sched"))
        self.chk_sched.setChecked(True)
        self.cmb_on_fail = QComboBox()
        self.cmb_on_fail.addItem(tr("mission.on_fail.abort"), "abort")
        self.cmb_on_fail.addItem(tr("mission.on_fail.continue"), "continue")
        self.cmb_on_offline = QComboBox()
        self.cmb_on_offline.addItem(tr("mission.on_offline.wait"), "wait_reconnect")
        self.cmb_on_offline.addItem(tr("mission.on_offline.abort"), "abort")
        self.cmb_on_offline.addItem(tr("mission.on_offline.skip"), "continue")
        self.sp_reconnect_iv = QDoubleSpinBox()
        self.sp_reconnect_iv.setRange(1, 120)
        self.sp_reconnect_iv.setValue(3)
        self.sp_reconnect_iv.setSuffix(" s")
        self.sp_reconnect_iv.setFixedWidth(72)
        self.sp_reconnect_max = QDoubleSpinBox()
        self.sp_reconnect_max.setRange(0, 86400)
        self.sp_reconnect_max.setValue(0)
        self.sp_reconnect_max.setSpecialValueText(tr("mission.reconnect_unlimited"))
        self.sp_reconnect_max.setSuffix(" s")
        self.sp_reconnect_max.setFixedWidth(78)

        def _lbl(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setObjectName("muted")
            return lab

        self._lbl_id = _lbl(tr("mission.lbl_id"))
        self._lbl_title = _lbl(tr("mission.lbl_title"))
        mg.addWidget(self._lbl_id, 0, 0)
        mg.addWidget(self.ed_id, 0, 1)
        mg.addWidget(self._lbl_title, 0, 2)
        mg.addWidget(self.ed_title, 0, 3)
        for c in (1, 3):
            mg.setColumnStretch(c, 1)
        meta_root.addWidget(id_row)

        # Collapsible detail block (everything except id/title)
        self._meta_details = QWidget()
        dg = QGridLayout(self._meta_details)
        dg.setContentsMargins(0, 2, 0, 0)
        dg.setHorizontalSpacing(8)
        dg.setVerticalSpacing(4)
        dg.addWidget(_lbl(tr("mission.lbl_times")), 0, 0)
        dg.addWidget(self.ed_times, 0, 1)
        dg.addWidget(_lbl(tr("mission.lbl_desc")), 0, 2)
        dg.addWidget(self.ed_desc, 0, 3)

        # 掉线处理：下拉与「定时启动」同列；重连间隔标签对齐「说明」，控件对齐说明输入框
        dg.addWidget(_lbl(tr("mission.lbl_offline")), 1, 0)
        dg.addWidget(self.cmb_on_offline, 1, 1)
        dg.addWidget(_lbl(tr("mission.lbl_reconnect")), 1, 2)
        off_extra = QHBoxLayout()
        off_extra.setContentsMargins(0, 0, 0, 0)
        off_extra.setSpacing(8)
        off_extra.addWidget(self.sp_reconnect_iv)
        off_extra.addWidget(_lbl(tr("mission.lbl_max_wait")))
        off_extra.addWidget(self.sp_reconnect_max)
        off_extra.addStretch(1)
        dg.addLayout(off_extra, 1, 3)

        en_row = QHBoxLayout()
        en_row.setSpacing(8)
        en_row.addWidget(self.chk_enabled)
        en_row.addWidget(self.chk_sched)
        en_row.addStretch(1)
        dg.addWidget(_lbl(tr("mission.lbl_on_fail")), 2, 0)
        dg.addWidget(self.cmb_on_fail, 2, 1)
        dg.addWidget(_lbl(tr("mission.lbl_enabled")), 2, 2)
        dg.addLayout(en_row, 2, 3)

        self.chk_timeline = QCheckBox(tr("mission.chk_timeline"))
        self.chk_timeline.setToolTip(tr("mission.timeline_tip"))
        dg.addWidget(self.chk_timeline, 3, 0, 1, 4)
        self.chk_timeline.toggled.connect(self._on_timeline_toggled)
        for c in (1, 3):
            dg.setColumnStretch(c, 1)
        meta_root.addWidget(self._meta_details)

        # Fold control sits on the bottom frame line (same height chrome as 查看泳道)
        self.btn_meta_fold = QPushButton()
        self.btn_meta_fold.setObjectName("ghostBtnCompact")
        self.btn_meta_fold.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_meta_fold.setFixedHeight(20)
        self.btn_meta_fold.setFixedWidth(22)
        self.btn_meta_fold.setIconSize(QSize(12, 12))
        self.btn_meta_fold.setToolTip(tr("mission.fold_tip"))
        self.btn_meta_fold.setToolTipDuration(4000)
        self.btn_meta_fold.clicked.connect(self._toggle_meta_collapsed)

        # 右侧：编辑页（含流程属性）与泳道页二选一，泳道时属性一并收起
        edit_page = QWidget()
        el = QVBoxLayout(edit_page)
        el.setContentsMargins(0, 0, 0, 0)
        el.setSpacing(4)
        el.addWidget(meta)
        self._edit_page = edit_page
        # Attach after meta has a parent so the fold btn can overhang the frame
        meta.set_bottom_corner_widget(self.btn_meta_fold)

        self.editor_stack = QStackedWidget()

        # —— 流程：时间线 | 参数 ——
        miss_w = QWidget()
        miss_w.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        mv = QVBoxLayout(miss_w)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(4)
        body_split = QSplitter(Qt.Orientation.Horizontal)
        body_split.setChildrenCollapsible(False)

        tl_box = _LegendGroupBox(tr("mission.tasks"))
        tl_box.setMinimumWidth(160)
        tl_box.setMaximumWidth(240)
        tl_box.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
        )
        tlv = QVBoxLayout(tl_box)
        tlv.setContentsMargins(6, 10, 6, 6)
        tlv.setSpacing(4)

        self.btn_add_stage = _mk_corner_text_btn(tr("mission.btn_add_stage"), tr("mission.btn_add_stage_tip"))
        self.btn_add_stage.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        add_menu = QMenu(self.btn_add_stage)
        add_menu.setObjectName("compactMenu")
        self._add_stage_menu = add_menu
        for label, kind in (
            (tr("mission.stage.analyzer"), "analyzer"),
            (tr("mission.stage.motor"), "motor"),
            (tr("mission.stage.relay"), "relay"),
            (tr("mission.stage.ctd"), "ctd"),
            (tr("mission.stage.script"), "script"),
            (tr("mission.stage.timer"), "timer"),
        ):
            act = QAction(label, add_menu)
            act.setData(kind)
            add_menu.addAction(act)
        self.btn_add_stage.setMenu(add_menu)
        _fit_compact_menu(add_menu)
        tl_box.set_corner_widget(self.btn_add_stage)

        self.stage_list = QListWidget()
        self.stage_list.setMinimumHeight(40)
        self.stage_list.setSpacing(1)
        self.stage_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.stage_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.stage_list.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        tlv.addWidget(self.stage_list, 1)
        st_ops = QHBoxLayout()
        st_ops.setSpacing(2)
        st_ops.addStretch(1)
        self.btn_up = _mk_icon_btn(tr("mission.btn_up_stage"))
        self.btn_down = _mk_icon_btn(tr("mission.btn_down_stage"))
        self.btn_skip = _mk_icon_btn(tr("mission.btn_skip_stage"))
        self.btn_rm_stage = _mk_icon_btn(tr("mission.btn_rm_stage"), danger=True)
        for b in (self.btn_up, self.btn_down, self.btn_skip, self.btn_rm_stage):
            st_ops.addWidget(b)
        st_ops.addStretch(1)
        tlv.addLayout(st_ops)
        body_split.addWidget(tl_box)

        stage_box = _LegendGroupBox(tr("mission.task_params"))
        stage_box.setObjectName("taskParamsBox")
        self.stage_params_box = stage_box
        stage_box.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        sb_outer = QVBoxLayout(stage_box)
        sb_outer.setContentsMargins(6, 10, 6, 6)
        sb_outer.setSpacing(0)
        stage_scroll = QScrollArea()
        stage_scroll.setWidgetResizable(True)
        stage_scroll.setFrameShape(QFrame.Shape.NoFrame)
        stage_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        stage_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        stage_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        stage_inner = QWidget()
        stage_inner.setMinimumWidth(0)
        stage_inner.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        sb = QVBoxLayout(stage_inner)
        sb.setContentsMargins(2, 2, 8, 2)
        sb.setSpacing(2)
        sb.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.stage_form = _CurrentPageStack()
        self.stage_form.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        self.form_an = AnalyzerForm()
        self.form_mo = MotorForm()
        self.form_re = RelayForm()
        self.form_delay = DelayForm()
        self.form_sc = ScriptRefForm()
        self.form_removed = QLabel(tr("mission.stage_removed"))
        self.form_removed.setObjectName("muted")
        self.form_removed.setWordWrap(True)
        self.form_removed.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stage_form.addWidget(self.form_an)  # 0 analyzer
        self.stage_form.addWidget(self.form_mo)  # 1 motor
        self.stage_form.addWidget(self.form_re)  # 2 relay
        self.stage_form.addWidget(self.form_delay)  # 3 timer
        self.stage_form.addWidget(self.form_sc)  # 4 script
        self.form_ctd = CtdForm()
        self.stage_form.addWidget(self.form_ctd)       # 5 ctd
        self.stage_form.addWidget(self.form_removed)   # 6 legacy removed
        empty = QLabel(tr("mission.stage_empty"))
        empty.setObjectName("muted")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stage_form.addWidget(empty)  # 7
        sb.addWidget(self.stage_form, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

        # 节点通用：无选中任务时整块隐藏
        self._stage_common_wrap = QWidget()
        common_wrap_lay = QVBoxLayout(self._stage_common_wrap)
        common_wrap_lay.setContentsMargins(0, 0, 0, 0)
        common_wrap_lay.setSpacing(2)

        # 用固定高度包裹层拉开间距（QSS margin / 小 spacer 在滚动区里常被压扁看不见）
        sep_row = QWidget()
        sep_row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sep_row.setFixedHeight(11)  # 5 + 1px 线 + 5
        sep_lay = QVBoxLayout(sep_row)
        sep_lay.setContentsMargins(0, 5, 0, 5)
        sep_lay.setSpacing(0)
        sep = QFrame()
        sep.setObjectName("formSep")
        sep.setFrameShape(QFrame.Shape.NoFrame)
        sep.setFixedHeight(1)
        sep_lay.addWidget(sep)
        common_wrap_lay.addWidget(sep_row)

        common_title = QLabel(tr("mission.node_common"))
        common_title.setObjectName("muted")
        common_wrap_lay.addWidget(common_title)

        def _clab(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setObjectName("muted")
            lab.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            return lab

        common = QGridLayout()
        common.setContentsMargins(0, 0, 0, 0)
        common.setHorizontalSpacing(8)
        common.setVerticalSpacing(4)
        common.setColumnStretch(1, 1)
        common.setColumnStretch(3, 1)

        def _field_w(w: QWidget) -> QWidget:
            """Uniform width policy for 节点通用 value columns."""
            w.setMinimumWidth(0)
            w.setMaximumWidth(16777215)
            w.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            return w

        self.st_label = QLineEdit()
        self.st_label.setToolTip(tr("mission.node_display_tip"))
        _field_w(self.st_label)
        self.st_id = QLineEdit()
        self.st_id.setToolTip(tr("mission.node_id_tip"))
        _field_w(self.st_id)
        self.st_tags = QLineEdit()
        self.st_tags.setPlaceholderText(tr("mission.tags_placeholder"))
        self.st_tags.setToolTip(tr("mission.node_tags_tip"))
        _field_w(self.st_tags)
        self.st_delay_after = QDoubleSpinBox()
        self.st_delay_after.setRange(0, 3600)
        self.st_delay_after.setDecimals(1)
        self.st_delay_after.setSuffix("")
        self.st_delay_after.setToolTip(
            tr("mission.node_delay_tip")

        )
        _field_w(self.st_delay_after)
        self.st_max_dur = QDoubleSpinBox()
        self.st_max_dur.setRange(0, 86400)
        self.st_max_dur.setDecimals(1)
        self.st_max_dur.setSuffix("")
        self.st_max_dur.setSpecialValueText(tr("mission.max_dur_unlimited"))
        self.st_max_dur.setToolTip(
            tr("mission.node_maxdur_tip")

        )
        _field_w(self.st_max_dur)
        self.chk_exp_end = QCheckBox(tr("mission.chk_exp_end"))
        self.chk_exp_end.setToolTip(tr("mission.chk_exp_end_tip"))
        self.chk_data_stall = QCheckBox(tr("mission.chk_data_stall"))
        self.chk_data_stall.setToolTip(tr("mission.chk_data_stall_tip"))
        self.chk_script_done = QCheckBox(tr("mission.chk_script_done"))
        self.chk_script_done.setToolTip(tr("mission.chk_script_done_tip"))

        common.addWidget(_lbl(tr("mission.lbl_display")), 0, 0)
        common.addWidget(self.st_label, 0, 1)
        common.addWidget(_lbl(tr("mission.lbl_node_id")), 0, 2)
        common.addWidget(self.st_id, 0, 3)
        common.addWidget(_lbl(tr("mission.lbl_tags")), 1, 0)
        common.addWidget(self.st_tags, 1, 1)
        common.addWidget(_lbl(tr("mission.lbl_post_delay")), 1, 2)
        common.addWidget(self.st_delay_after, 1, 3)
        common.addWidget(_lbl(tr("mission.lbl_max_dur")), 2, 0)
        common.addWidget(self.st_max_dur, 2, 1)
        self.st_lane = QComboBox()
        self.st_lane.setEditable(True)
        self.st_lane.addItems(
            ["", "analyzer", "motor", "relay", "timer"]
        )
        self.st_lane.setToolTip(tr("mission.swimlane_tip"))
        _field_w(self.st_lane)
        self.st_start_at = QDoubleSpinBox()
        self.st_start_at.setRange(0, 86400)
        self.st_start_at.setDecimals(1)
        self.st_start_at.setSuffix("")
        self.st_start_at.setToolTip(tr("mission.start_time_tip"))
        _field_w(self.st_start_at)
        common.addWidget(_lbl(tr("mission.lbl_swimlane")), 2, 2)
        common.addWidget(self.st_lane, 2, 3)
        common.addWidget(_lbl(tr("mission.lbl_start_time")), 3, 0)
        common.addWidget(self.st_start_at, 3, 1)
        cw_wrap = QWidget()
        cw_wrap.setToolTip(tr("mission.completion_tip"))
        cw_row = QHBoxLayout(cw_wrap)
        cw_row.setContentsMargins(0, 0, 0, 0)
        cw_row.setSpacing(10)
        cw_row.addWidget(self.chk_exp_end)
        cw_row.addWidget(self.chk_data_stall)
        cw_row.addWidget(self.chk_script_done)
        cw_row.addStretch(1)
        # 完成条件单独占一整行，便于横向排列勾选项
        common.addWidget(_lbl(tr("mission.lbl_completion")), 4, 0)
        common.addWidget(cw_wrap, 4, 1, 1, 3)
        common_wrap_lay.addLayout(common)
        self._stage_common_wrap.hide()
        sb.addWidget(self._stage_common_wrap)
        stage_scroll.setWidget(stage_inner)
        sb_outer.addWidget(stage_scroll)
        body_split.addWidget(stage_box)
        body_split.setStretchFactor(0, 1)
        body_split.setStretchFactor(1, 4)
        body_split.setSizes([200, 500])
        # Fill remaining height down to 校验/保存 按钮区；两侧各自滚动，避免外层再包一层导致底被裁切
        body_split.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        body_split.setMinimumHeight(120)
        mv.addWidget(body_split, 1)
        self.editor_stack.addWidget(miss_w)

        # —— 实验包 ——
        suite_w = QWidget()
        sv = QVBoxLayout(suite_w)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(4)
        suite_box = _LegendGroupBox(tr("mission.suite_sequence"))
        suite_box.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        suite_inner = QVBoxLayout(suite_box)
        suite_inner.setContentsMargins(6, 10, 6, 6)
        suite_inner.setSpacing(4)
        tip = QLabel(tr("mission.suite_tip"))
        tip.setObjectName("sectionSub")
        tip.setWordWrap(True)
        suite_inner.addWidget(tip)
        self.suite_list = QListWidget()
        suite_inner.addWidget(self.suite_list, 1)
        sops = QHBoxLayout()
        sops.setSpacing(4)
        self.cmb_add_mission = QComboBox()
        self.btn_suite_add = QPushButton(tr("mission.btn_suite_add"))
        self.btn_suite_up = QPushButton(tr("mission.btn_suite_up"))
        self.btn_suite_down = QPushButton(tr("mission.btn_suite_down"))
        self.btn_suite_rm = QPushButton(tr("mission.btn_suite_rm"))
        sops.addWidget(self.cmb_add_mission, 1)
        sops.addWidget(self.btn_suite_add)
        sops.addWidget(self.btn_suite_up)
        sops.addWidget(self.btn_suite_down)
        sops.addWidget(self.btn_suite_rm)
        suite_inner.addLayout(sops)
        sv.addWidget(suite_box, 1)
        self.editor_stack.addWidget(suite_w)
        self.editor_stack.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        el.addWidget(self.editor_stack, 1)

        save_row = QHBoxLayout()
        save_row.setSpacing(4)
        self.btn_validate = QPushButton(tr("mission.btn_validate"))
        self.btn_save = QPushButton(tr("mission.btn_save"))
        self.btn_save.setObjectName("primaryBtn")
        self.btn_reload = QPushButton(tr("mission.btn_reload"))
        save_row.addWidget(self.btn_validate)
        save_row.addWidget(self.btn_save)
        save_row.addWidget(self.btn_reload)
        save_row.addStretch(1)
        el.addLayout(save_row)

        self.swim_panel = MissionSwimlanePanel()
        self.lanes_box = _LegendGroupBox(tr("mission.swimlanes"))
        self.lanes_box.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        lanes_inner = QVBoxLayout(self.lanes_box)
        # Flush to box sides so swim scrollbars sit in the gray chart zone
        lanes_inner.setContentsMargins(0, 12, 0, 0)
        lanes_inner.setSpacing(0)
        # Outer vertical scroll only when chart+flow taller than remaining height
        self._lanes_page_scroll = QScrollArea()
        self._lanes_page_scroll.setObjectName("lanesPageScroll")
        self._lanes_page_scroll.setWidgetResizable(True)
        self._lanes_page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._lanes_page_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._lanes_page_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self._lanes_page_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._lanes_page_scroll.setWidget(self.swim_panel)
        lanes_inner.addWidget(self._lanes_page_scroll, 1)
        self.btn_back_edit = QPushButton(tr("mission.btn_back_edit"))
        self.btn_back_edit.setObjectName("ghostBtnCompact")
        self.btn_back_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_back_edit.setFixedHeight(20)
        self.btn_back_edit.setIconSize(QSize(12, 12))
        self.btn_back_edit.setToolTip(tr("mission.btn_back_edit_tip"))
        self.lanes_box.set_corner_widget(self.btn_back_edit)

        self.right_mode = QStackedWidget()
        self.right_mode.addWidget(self._edit_page)  # 0 编辑（含属性）
        self.right_mode.addWidget(self.lanes_box)  # 1 泳道
        rl.addWidget(self.right_mode, 1)
        self._run_ui_active = False

        split.addWidget(right)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 5)
        split.setSizes([250, 710])
        root.addWidget(split, 1)

        # 运行/日程摘要：交给主窗状态栏左侧显示（一行）
        self.status_line = QLabel(tr("mission.status_idle"))
        self.status_line.setObjectName("muted")
        self.status_line.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._run_status_text = tr("mission.status_idle")
        self._next_fire_text = ""

        self._wire()
        self._hook_editor_dirty()
        self.apply_action_icons("dark")
        self._sync_run_controls(False)
        self._sync_view_lanes_btn()
        self._set_dirty(False)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = bool(dirty)
        if hasattr(self, "lbl_dirty"):
            self.lbl_dirty.setVisible(self._dirty)
            if hasattr(self, "meta_box"):
                self.meta_box._reposition_corner()

    def _sync_view_lanes_btn(self) -> None:
        """「查看泳道」仅在流程勾选并行时间轴时显示（运行中也不提供编辑预览入口）。"""
        if not hasattr(self, "btn_view_lanes"):
            return
        timeline_on = bool(
            isinstance(self._editing, MissionDoc)
            and hasattr(self, "chk_timeline")
            and self.chk_timeline.isChecked()
        )
        running = bool(getattr(self, "_run_ui_active", False))
        show = timeline_on and not running
        if not show and getattr(self, "_lane_preview", False):
            self._leave_lane_preview()
        self.btn_view_lanes.setVisible(show)
        self.btn_view_lanes.setEnabled(show)
        if not show:
            self.btn_view_lanes.setText(tr("mission.btn_view_lanes"))
        if hasattr(self, "meta_box"):
            self.meta_box._reposition_corner()

    def _sync_run_controls(self, running: bool) -> None:
        """立即运行：空闲绿底；运行中着色 + spinner。「终止」在运行或倒计时中可点。"""
        from app.ui.widgets.busy_button import polish_object_name

        running = bool(running)
        if running and self._countdown_left is not None:
            self._countdown_timer.stop()
            self._countdown_left = None
            self._apply_timer_btn_idle()
        counting = self._countdown_left is not None
        if hasattr(self, "_run_busy"):
            self._run_busy.set_busy(running)
            polish_object_name(self.btn_run, "primaryBtn")
            self.btn_run.setFixedSize(28, 28)
            self.btn_run.setIconSize(QSize(16, 16))
            self.btn_run.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        if hasattr(self, "btn_abort"):
            self.btn_abort.setEnabled(running or counting)
            self.btn_abort.setFixedSize(28, 28)
            self.btn_abort.setIconSize(QSize(16, 16))
            if counting and not running:
                self.btn_abort.setToolTip(tr("mission.abort_timer_tip"))
            else:
                self.btn_abort.setToolTip(tr("mission.btn_abort_tip"))
        if hasattr(self, "btn_timer"):
            self.btn_timer.setEnabled(not running and not counting)
        if running:
            self._lane_preview = False
        self._sync_view_lanes_btn()
        if hasattr(self, "btn_back_edit"):
            # 真正运行时隐藏「返回编辑」，中止后才可回表单
            self.btn_back_edit.setVisible(not running)
            if hasattr(self, "lanes_box"):
                self.lanes_box._reposition_corner()

    def _on_abort_clicked(self) -> None:
        if self._countdown_left is not None:
            self._cancel_countdown(restore_btn=True)
            if not getattr(self, "_run_ui_active", False):
                return
        if not self.btn_abort.isEnabled():
            return
        if not dialogs.sys_ask(self, tr("mission.abort_confirm")):
            return
        self.abort_requested.emit()

    @staticmethod
    def _fmt_countdown(sec: int) -> str:
        s = max(0, int(sec))
        if s >= 3600:
            h, rem = divmod(s, 3600)
            m, r = divmod(rem, 60)
            return f"{h}:{m:02d}:{r:02d}"
        if s >= 60:
            m, r = divmod(s, 60)
            return f"{m}:{r:02d}"
        return str(s)

    def _apply_timer_btn_idle(self) -> None:
        if not hasattr(self, "btn_timer"):
            return
        self.btn_timer.setText("")
        self.btn_timer.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.btn_timer.setFixedSize(28, 28)
        self.btn_timer.setIconSize(QSize(16, 16))
        running = bool(getattr(self, "_run_ui_active", False))
        self.btn_timer.setEnabled(not running)
        self.btn_timer.setToolTip(tr("mission.btn_timer_tip"))
        theme = getattr(self, "_theme_name", "dark")
        self.btn_timer.setIcon(ic.icon("timer-outline", "fg", theme))

    def _apply_timer_btn_counting(self, sec: int) -> None:
        self.btn_timer.setEnabled(False)
        self.btn_timer.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_timer.setText(self._fmt_countdown(sec))
        self.btn_timer.setMinimumSize(72, 28)
        self.btn_timer.setMaximumSize(16777215, 28)
        self.btn_timer.setToolTip(tr("mission.timer_countdown").format(sec=int(sec)))
        theme = getattr(self, "_theme_name", "dark")
        self.btn_timer.setIcon(ic.icon("timer-outline", "accent", theme))

    def _cancel_countdown(self, *, restore_btn: bool = True) -> None:
        self._countdown_timer.stop()
        self._countdown_left = None
        if restore_btn:
            self._apply_timer_btn_idle()
        if hasattr(self, "btn_abort") and not getattr(self, "_run_ui_active", False):
            self.btn_abort.setEnabled(False)
            self.btn_abort.setToolTip(tr("mission.btn_abort_tip"))

    def _start_countdown(self, seconds: int) -> None:
        sec = max(0, int(seconds))
        if sec <= 0:
            self._emit_run()
            return
        self._countdown_left = sec
        self._apply_timer_btn_counting(sec)
        if hasattr(self, "btn_abort"):
            self.btn_abort.setEnabled(True)
            self.btn_abort.setToolTip(tr("mission.abort_timer_tip"))
        self._countdown_timer.start()

    def _on_countdown_tick(self) -> None:
        left = self._countdown_left
        if left is None:
            self._countdown_timer.stop()
            return
        left -= 1
        if left <= 0:
            self._cancel_countdown(restore_btn=True)
            self._emit_run()
            return
        self._countdown_left = left
        self._apply_timer_btn_counting(left)

    def _on_timer_clicked(self) -> None:
        if self._countdown_left is not None or getattr(self, "_run_ui_active", False):
            return
        if not self._run_target_names():
            dialogs.sys_warn(
                self,
                tr("mission.no_select_run"),
                informative=tr("mission.no_select_sched"),
            )
            return
        seconds = dialogs.countdown_run_dialog(self, default_s=self._countdown_default_s)
        if seconds is None:
            return
        self._countdown_default_s = int(seconds)
        self._start_countdown(int(seconds))

    def _toggle_lane_preview(self) -> None:
        if getattr(self, "_run_ui_active", False):
            return
        if not (
            hasattr(self, "chk_timeline")
            and self.chk_timeline.isChecked()
            and isinstance(self._editing, MissionDoc)
        ):
            return
        if getattr(self, "_lane_preview", False):
            self._leave_lane_preview()
        else:
            self._enter_lane_preview()

    def _enter_lane_preview(self) -> None:
        if not hasattr(self, "right_mode"):
            return
        if not (
            hasattr(self, "chk_timeline")
            and self.chk_timeline.isChecked()
            and isinstance(self._editing, MissionDoc)
        ):
            return
        try:
            if self._stage_i >= 0:
                self._flush_stage_form(self._stage_i)
        except Exception:
            pass
        stages = [s for s in self._editing.stages if not s.skip]
        title = self._pkg_display_name(self._editing)
        from app.missions.timeline import build_timeline_preview

        view = build_timeline_preview(stages, execution="timeline")
        if hasattr(self, "lanes_box"):
            self.lanes_box.setTitle(tr("mission.lanes_title").format(title=title))
            self.lanes_box._reposition_corner()
        self.swim_panel.apply_preview(title, view, execution="timeline")
        self.right_mode.setCurrentIndex(1)
        self._lane_preview = True
        if hasattr(self, "btn_back_edit"):
            self.btn_back_edit.show()

    def _leave_lane_preview(self) -> None:
        if not hasattr(self, "right_mode"):
            return
        if getattr(self, "_run_ui_active", False):
            return
        self.right_mode.setCurrentIndex(0)
        self._lane_preview = False
        if hasattr(self, "btn_view_lanes"):
            self.btn_view_lanes.setText(tr("mission.btn_view_lanes"))
        if hasattr(self, "swim_panel"):
            self.swim_panel.clear()
        if hasattr(self, "meta_box"):
            self.meta_box._reposition_corner()
        if hasattr(self, "lanes_box"):
            self.lanes_box.setTitle(tr("mission.lanes_title_plain"))
            self.lanes_box._reposition_corner()

    def _mark_dirty(self, *_args) -> None:
        if self._loading_ui:
            return
        self._set_dirty(True)

    def _hook_editor_dirty(self) -> None:
        """Track edits in 流程/实验属性 / 节点参数 as unsaved changes."""
        from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QPlainTextEdit, QTextEdit

        def hook(root: QWidget) -> None:
            for w in root.findChildren(QLineEdit):
                w.textChanged.connect(self._mark_dirty)
            for w in root.findChildren(QAbstractSpinBox):
                w.valueChanged.connect(self._mark_dirty)
            for w in root.findChildren(QComboBox):
                w.currentIndexChanged.connect(self._mark_dirty)
            for w in root.findChildren(QCheckBox):
                w.toggled.connect(self._mark_dirty)
            for w in root.findChildren(QTextEdit):
                w.textChanged.connect(self._mark_dirty)
            for w in root.findChildren(QPlainTextEdit):
                w.textChanged.connect(self._mark_dirty)

        hook(self.meta_box)
        hook(self.editor_stack)

    def _wire(self) -> None:
        self.pkg_table.itemSelectionChanged.connect(self._on_pkg_selected)
        self.pkg_table.itemChanged.connect(self._on_pkg_item_changed)
        self.stage_list.currentRowChanged.connect(self._on_stage_selected)
        self._lib_ops_menu.triggered.connect(self._on_lib_ops_menu)
        self._add_stage_menu.triggered.connect(self._on_add_stage_menu)
        self.btn_lib_up.clicked.connect(lambda: self._move_lib_row(-1))
        self.btn_lib_down.clicked.connect(lambda: self._move_lib_row(1))
        self.btn_lib_refresh.clicked.connect(self.reload_requested.emit)
        self.btn_up.clicked.connect(lambda: self._move_stage(-1))
        self.btn_down.clicked.connect(lambda: self._move_stage(1))
        self.btn_skip.clicked.connect(self._toggle_skip)
        self.btn_rm_stage.clicked.connect(self._remove_stage)
        self.btn_suite_add.clicked.connect(self._suite_add)
        self.btn_suite_up.clicked.connect(lambda: self._suite_move(-1))
        self.btn_suite_down.clicked.connect(lambda: self._suite_move(1))
        self.btn_suite_rm.clicked.connect(self._suite_rm)
        self.btn_validate.clicked.connect(self._validate)
        self.btn_save.clicked.connect(self._save)
        self.btn_reload.clicked.connect(self.reload_requested.emit)
        self.btn_run.clicked.connect(self._emit_run)
        self.btn_abort.clicked.connect(self._on_abort_clicked)
        self.btn_timer.clicked.connect(self._on_timer_clicked)
        self.btn_view_lanes.clicked.connect(self._toggle_lane_preview)
        if hasattr(self, "btn_back_edit"):
            self.btn_back_edit.clicked.connect(self._leave_lane_preview)
        self.chk_sched_global.toggled.connect(self.scheduler_toggled.emit)

    def apply_action_icons(self, theme: str) -> None:
        self._theme_name = theme
        self.btn_reload.setIcon(ic.icon("folder-refresh-outline", "fg", theme))
        self.btn_lib_refresh.setIcon(ic.icon("refresh", "fg", theme))
        if hasattr(self, "_run_busy"):
            self._run_busy.set_theme(theme)
            from app.ui.widgets.busy_button import polish_object_name

            polish_object_name(
                self.btn_run, "primaryBtn"
            )
            self.btn_run.setFixedSize(28, 28)
            self.btn_run.setIconSize(QSize(16, 16))
        else:
            self.btn_run.setIcon(ic.icon("play", "primary", theme))
        self.btn_abort.setIcon(ic.icon("stop", "fg", theme))
        self.btn_abort.setFixedSize(28, 28)
        self.btn_abort.setIconSize(QSize(16, 16))
        if hasattr(self, "btn_timer"):
            if self._countdown_left is None:
                self.btn_timer.setIcon(ic.icon("timer-outline", "fg", theme))
            else:
                self.btn_timer.setIcon(ic.icon("timer-outline", "accent", theme))
        self.btn_save.setIcon(ic.icon("content-save-outline", "primary", theme))
        if hasattr(self, "btn_view_lanes"):
            self.btn_view_lanes.setIcon(ic.icon("arrow-right", "fg", theme))
        if hasattr(self, "btn_back_edit"):
            self.btn_back_edit.setIcon(ic.icon("arrow-left", "fg", theme))
        self.btn_lib_ops.setIcon(ic.icon("dots-vertical", "fg", theme))
        self.btn_lib_up.setIcon(ic.icon("arrow-up", "fg", theme))
        self.btn_lib_down.setIcon(ic.icon("arrow-down", "fg", theme))
        self.btn_add_stage.setIcon(ic.icon("plus", "fg", theme))
        self.btn_up.setIcon(ic.icon("arrow-up", "fg", theme))
        self.btn_down.setIcon(ic.icon("arrow-down", "fg", theme))
        self._sync_meta_fold_btn(theme)
        self.btn_skip.setIcon(ic.icon("debug-step-over", "fg", theme))
        self.btn_rm_stage.setIcon(ic.icon("trash-can-outline", "danger", theme))
        lib_icon = {
            "new_mission": "playlist-plus",
            "new_suite": "folder-plus-outline",
            "duplicate": "content-copy",
            "delete": "trash-can-outline",
        }
        for act in self._lib_ops_menu.actions():
            name = lib_icon.get(str(act.data() or ""))
            if name:
                color = "danger" if act.data() == "delete" else "fg"
                act.setIcon(ic.menu_icon(name, theme, color_key=color))
        kind_icon = {
            "analyzer": "flash-outline",
            "motor": "engine-outline",
            "relay": "electric-switch",
            "script": "script-text-outline",
            "timer": "timer-outline",
        }
        for act in self._add_stage_menu.actions():
            kind = str(act.data() or "")
            name = kind_icon.get(kind)
            if name:
                act.setIcon(ic.menu_icon(name, theme))

    def _on_lib_ops_menu(self, action: QAction) -> None:
        key = str(action.data() or "")
        if key == "new_mission":
            self._new_mission()
        elif key == "new_suite":
            self._new_suite()
        elif key == "duplicate":
            self._duplicate()
        elif key == "delete":
            self._delete_pkg()

    def _on_add_stage_menu(self, action: QAction) -> None:
        kind = action.data()
        if kind:
            self._add_stage(str(kind))

    def set_packages(
        self, missions: list[MissionDoc], suites: list[SuiteDoc] | None = None
    ) -> None:
        self.set_missions(missions, suites or [])

    def set_missions(
        self,
        missions: list[MissionDoc],
        suites: list[SuiteDoc] | None = None,
    ) -> None:
        cur = self._prefer_select or self._selected_pkg_name()
        self._prefer_select = None
        self._missions = {m.name: m for m in missions}
        self._suites = {s.name: s for s in (suites or [])}

        # 默认分组顺序（仅用于首次出现的新项）；按名称/样品分组
        groups: dict[str, list[tuple[str, PackageDoc]]] = {}
        for m in missions:
            key = (m.experiment or "").strip() or tr("mission.ungrouped")
            groups.setdefault(key, []).append(("mission", m))
        for s in suites or []:
            key = (s.experiment or "").strip() or tr("mission.suite_group")
            groups.setdefault(key, []).append(("suite", s))
        default_rows: list[tuple[str, PackageDoc]] = []
        for gname in sorted(groups.keys()):
            default_rows.extend(groups[gname])
        by_name = {pkg.name: (kind, pkg) for kind, pkg in default_rows}
        known = set(by_name.keys())
        ordered: list[str] = [n for n in self._lib_order if n in known]
        for n in (pkg.name for _, pkg in default_rows):
            if n not in ordered:
                ordered.append(n)
        self._lib_order = ordered
        self._lib_checked = {n for n in self._lib_checked if n in known}
        self._rebuild_pkg_table(select_name=cur)
        self._refresh_mission_combo()
        self._save_library_ui()
        if self._selected_pkg_meta():
            self._on_pkg_selected()

    def _library_ui_path(self) -> Path:
        return self.missions_dir / _LIBRARY_UI_FILE

    def _load_library_ui(self) -> None:
        path = self._library_ui_path()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            order = data.get("order") or []
            checked = data.get("checked") or []
            if isinstance(order, list):
                self._lib_order = [str(x) for x in order if str(x).strip()]
            if isinstance(checked, list):
                self._lib_checked = {str(x) for x in checked if str(x).strip()}
        except Exception as e:
            log.debug("load library ui: %s", e)

    def _save_library_ui(self) -> None:
        # 以当前表为准同步顺序
        if self.pkg_table.rowCount():
            self._lib_order = [
                name
                for r in range(self.pkg_table.rowCount())
                if (name := self._row_name(r))
            ]
        path = self._library_ui_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "order": list(self._lib_order),
                "checked": sorted(self._lib_checked),
            }
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception as e:
            log.debug("save library ui: %s", e)

    def _rebuild_pkg_table(self, *, select_name: str = "") -> None:
        by_name: dict[str, tuple[str, PackageDoc]] = {}
        for m in self._missions.values():
            by_name[m.name] = ("mission", m)
        for s in self._suites.values():
            by_name[s.name] = ("suite", s)
        rows: list[tuple[str, PackageDoc]] = []
        seen: set[str] = set()
        for name in self._lib_order:
            item = by_name.get(name)
            if item:
                rows.append(item)
                seen.add(name)
        for name, item in by_name.items():
            if name not in seen:
                rows.append(item)

        self.pkg_table.blockSignals(True)
        self.pkg_table.setRowCount(0)
        select_row = -1
        for kind, pkg in rows:
            r = self.pkg_table.rowCount()
            self.pkg_table.insertRow(r)
            chk = QTableWidgetItem()
            chk.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            chk.setCheckState(
                Qt.CheckState.Checked
                if pkg.name in self._lib_checked
                else Qt.CheckState.Unchecked
            )
            chk.setData(_ROLE_NAME, pkg.name)
            chk.setData(_ROLE_KIND, kind)
            display = self._pkg_display_name(pkg)
            name_it = QTableWidgetItem(display)
            name_it.setToolTip(self._pkg_tooltip(kind, pkg))
            name_it.setData(_ROLE_NAME, pkg.name)
            name_it.setData(_ROLE_KIND, kind)
            type_it = QTableWidgetItem(tr("mission.kind_mission") if kind == "mission" else tr("mission.kind_suite"))
            type_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            type_it.setData(_ROLE_NAME, pkg.name)
            type_it.setData(_ROLE_KIND, kind)
            status_it = QTableWidgetItem(self._pkg_status_text(pkg))
            status_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            status_it.setData(_ROLE_NAME, pkg.name)
            status_it.setData(_ROLE_KIND, kind)
            self.pkg_table.setItem(r, _COL_CHECK, chk)
            self.pkg_table.setItem(r, _COL_NAME, name_it)
            self.pkg_table.setItem(r, _COL_TYPE, type_it)
            self.pkg_table.setItem(r, _COL_STATUS, status_it)
            if pkg.name == select_name:
                select_row = r
        if select_row >= 0:
            self.pkg_table.selectRow(select_row)
        elif self.pkg_table.rowCount():
            self.pkg_table.selectRow(0)
        self.pkg_table.blockSignals(False)
        self._lib_order = [self._row_name(r) for r in range(self.pkg_table.rowCount())]

    def _row_meta(self, row: int) -> tuple[str, str] | None:
        it = self.pkg_table.item(row, _COL_CHECK) or self.pkg_table.item(row, _COL_NAME)
        if not it or not it.data(_ROLE_NAME):
            return None
        return str(it.data(_ROLE_NAME)), str(it.data(_ROLE_KIND) or "mission")

    def _row_name(self, row: int) -> str:
        meta = self._row_meta(row)
        return meta[0] if meta else ""

    def _on_pkg_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading_ui or item is None or item.column() != _COL_CHECK:
            return
        name = str(item.data(_ROLE_NAME) or "")
        if not name:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._lib_checked.add(name)
        else:
            self._lib_checked.discard(name)
        self._save_library_ui()

    def _move_lib_row(self, delta: int) -> None:
        row = self.pkg_table.currentRow()
        j = row + delta
        if row < 0 or j < 0 or j >= self.pkg_table.rowCount():
            return
        names = [self._row_name(r) for r in range(self.pkg_table.rowCount())]
        names[row], names[j] = names[j], names[row]
        self._lib_order = names
        moved = names[j]
        self._rebuild_pkg_table(select_name=moved)
        self._save_library_ui()

    def _checked_pkg_names(self) -> list[str]:
        """勾选名称，按当前库表从上到下顺序。"""
        out: list[str] = []
        for r in range(self.pkg_table.rowCount()):
            chk = self.pkg_table.item(r, _COL_CHECK)
            if chk is None or chk.checkState() != Qt.CheckState.Checked:
                continue
            name = self._row_name(r)
            if name:
                out.append(name)
        return out

    @staticmethod
    def _pkg_display_name(pkg: PackageDoc) -> str:
        title = (getattr(pkg, "experiment", "") or "").strip()
        return title or pkg.name

    @staticmethod
    def _pkg_status_text(pkg: PackageDoc) -> str:
        return tr("mission.sched_yes") if pkg.schedule_enabled else tr("mission.sched_no")

    @staticmethod
    def _pkg_tooltip(kind: str, pkg: PackageDoc) -> str:
        times = ",".join(pkg.schedule.times) if pkg.schedule.times else "—"
        title = (pkg.experiment or "").strip() or "—"
        if kind == "mission":
            assert isinstance(pkg, MissionDoc)
            return tr("mission.tooltip_mission").format(id=pkg.name, title=title, stages=len(pkg.stages), times=times)
        assert isinstance(pkg, SuiteDoc)
        n = len([x for x in pkg.sequence if not x.skip])
        return tr("mission.tooltip_suite").format(id=pkg.name, title=title, n=n, times=times)

    def _selected_pkg_name(self) -> str:
        items = self.pkg_table.selectedItems()
        if not items:
            return ""
        return self._row_name(items[0].row())

    def _selected_pkg_meta(self) -> tuple[str, str] | None:
        items = self.pkg_table.selectedItems()
        if not items:
            return None
        return self._row_meta(items[0].row())

    def set_next_fires(self, pairs: list[tuple[str, str]]) -> None:
        if not pairs:
            self._next_fire_text = tr("mission.no_trigger")
        else:
            text = " · ".join(f"{n}@{t}" for n, t in pairs)
            self._next_fire_text = tr("mission.next_fire").format(text=text)
        self._sync_status_line()

    def apply_snapshot(self, snap: RunSnapshot) -> None:
        q = f" · Queue {snap.queue_len}" if snap.queue_len else ""
        state_cn = {
            "idle": tr("mission.state.idle"),
            "queued": tr("mission.state.queued"),
            "running": tr("mission.state.running"),
            "waiting_complete": tr("mission.state.waiting_complete"),
            "waiting_online": tr("mission.state.waiting_online"),
            "finished": tr("mission.state.finished"),
            "failed": tr("mission.state.failed"),
            "aborted": tr("mission.state.aborted"),
            "skipped": tr("mission.state.skipped"),
        }.get(snap.state, snap.state)
        # 任务名称：优先名称/样品，再加唯一标识；实验包触发时带上包名
        title = (snap.mission or "").strip()
        exp = (getattr(snap, "experiment", "") or "").strip()
        if exp and exp != title:
            title = f"{exp}（{title}）" if title else exp
        suite = ""
        trig = (snap.trigger or "")
        if ":suite:" in trig:
            suite = trig.split(":suite:", 1)[-1].strip()
            # suite trigger may be unique id — show 名称/样品 if known
            suite_doc = self._suites.get(suite)
            if suite_doc is not None:
                suite = self._pkg_display_name(suite_doc)
        if suite:
            title = f"{suite} / {title}" if title else suite

        if title:
            self._run_status_text = f"{state_cn}：{title}"
            if snap.stage_index and snap.stage_total:
                sid = snap.stage_id or ""
                self._run_status_text += (
                    tr("mission.stage_progress").format(idx=snap.stage_index, total=snap.stage_total)
                    + (f"（{sid}）" if sid else "")
                )
            if snap.detail:
                self._run_status_text += f"  · {snap.detail}"
            self._run_status_text += q
        else:
            detail = (snap.detail or "").strip()
            if snap.state in ("idle", "") and not snap.queue_len:
                self._run_status_text = tr("mission.status_idle")
            else:
                self._run_status_text = f"{state_cn}{q}" + (
                    f" · {detail}" if detail else ""
                )
        self._sync_status_line()
        self._set_run_ui(self._snap_is_running(snap))
        if self._run_ui_active:
            self.swim_panel.apply_snapshot(snap)
            if hasattr(self, "lanes_box"):
                miss = (getattr(snap, "mission", "") or "").strip() or tr("mission.kind_mission")
                exp = (getattr(snap, "experiment", "") or "").strip()
                cap = exp or miss
                if exp and miss and exp != miss:
                    cap = f"{exp}（{miss}）"
                self.lanes_box.setTitle(tr("mission.lanes_running").format(cap=cap))
                self.lanes_box._reposition_corner()
        if (
            not self._run_ui_active
            and isinstance(self._editing, MissionDoc)
            and snap.mission == self._editing.name
        ):
            active_id = (snap.stage_id or "").strip()
            for i in range(self.stage_list.count()):
                it = self.stage_list.item(i)
                if not it:
                    continue
                sid = ""
                if 0 <= i < len(self._editing.stages):
                    sid = (self._editing.stages[i].id or "").strip()
                active = bool(
                    active_id
                    and sid == active_id
                    and snap.state
                    in ("running", "waiting_complete", "waiting_online")
                )
                it.setSelected(active)

    @staticmethod
    def _snap_is_running(snap: RunSnapshot) -> bool:
        if getattr(snap, "queue_len", 0):
            return True
        if (snap.mission or "").strip() and snap.state not in (
            "idle",
            "finished",
            "failed",
            "aborted",
            "skipped",
            "",
        ):
            return True
        return snap.state in (
            "running",
            "waiting_complete",
            "waiting_online",
            "queued",
        )

    def _set_run_ui(self, running: bool) -> None:
        running = bool(running)
        self._sync_run_controls(running)
        if running == getattr(self, "_run_ui_active", False):
            if running and hasattr(self, "right_mode"):
                self.right_mode.setCurrentIndex(1)
            return
        self._run_ui_active = running
        if not hasattr(self, "right_mode"):
            return
        if running:
            self._lane_preview = False
            if hasattr(self, "btn_view_lanes"):
                self.btn_view_lanes.setText(tr("mission.btn_view_lanes"))
            if hasattr(self, "lanes_box"):
                self.lanes_box.setTitle(tr("mission.lanes_running").format(cap=""))
                self.lanes_box._reposition_corner()
            self.right_mode.setCurrentIndex(1)
        else:
            self._lane_preview = False
            if hasattr(self, "btn_view_lanes"):
                self.btn_view_lanes.setText(tr("mission.btn_view_lanes"))
            if hasattr(self, "lanes_box"):
                self.lanes_box.setTitle(tr("mission.lanes_title_plain"))
                self.lanes_box._reposition_corner()
        if hasattr(self, "meta_box"):
            self.meta_box._reposition_corner()

    def _sync_status_line(self) -> None:
        run = (self._run_status_text or tr("mission.status_idle")).strip()
        nxt = (self._next_fire_text or "").strip()
        self.status_line.setText(f"{run}  |  {nxt}" if nxt else run)
        self.status_line.setToolTip(self.status_line.text())

    def _on_pkg_selected(self, *_args) -> None:
        # 切换库表项时始终回到编辑表单（运行中除外）
        if not getattr(self, "_run_ui_active", False):
            self._leave_lane_preview()
        meta = self._selected_pkg_meta()
        if not meta:
            return
        name, kind = meta
        if self._dirty and self._editing is not None:
            try:
                self._collect_into_editing()
            except Exception:
                pass
        if kind == "suite":
            pkg = self._suites.get(name)
            if not pkg:
                return
            self._editing = copy.deepcopy(pkg)
            self.editor_stack.setCurrentIndex(1)
            self._sync_meta_title()
            self._load_meta(self._editing)
            self._reload_suite_list()
        else:
            pkg = self._missions.get(name)
            if not pkg:
                return
            self._editing = copy.deepcopy(pkg)
            self.editor_stack.setCurrentIndex(0)
            self._sync_meta_title()
            self._load_meta(self._editing)
            self._select_stage_row(0 if self._editing.stages else -1)
        self._set_dirty(False)

    def _toggle_meta_collapsed(self) -> None:
        self._set_meta_collapsed(not getattr(self, "_meta_collapsed", False))

    def _set_meta_collapsed(self, collapsed: bool) -> None:
        """Collapse 流程属性 to id/title only so timeline + stage params gain height."""
        self._meta_collapsed = bool(collapsed)
        if hasattr(self, "_meta_details"):
            self._meta_details.setVisible(not self._meta_collapsed)
        self._sync_meta_fold_btn(getattr(self, "_theme_name", None) or "dark")
        if hasattr(self, "meta_box"):
            self.meta_box.updateGeometry()
            self.meta_box._reposition_corner()
        # Let the editor stack / splitter reclaim vertical space immediately
        page = getattr(self, "_edit_page", None)
        if page is not None:
            page.updateGeometry()
        if hasattr(self, "editor_stack"):
            self.editor_stack.updateGeometry()

    def _sync_meta_fold_btn(self, theme: str | None = None) -> None:
        if not hasattr(self, "btn_meta_fold"):
            return
        th = theme or getattr(self, "_theme_name", None) or "dark"
        collapsed = bool(getattr(self, "_meta_collapsed", False))
        if collapsed:
            self.btn_meta_fold.setIcon(ic.icon("arrow-down", "fg", th))
            self.btn_meta_fold.setToolTip(tr("mission.unfold_tip"))
        else:
            self.btn_meta_fold.setIcon(ic.icon("arrow-up", "fg", th))
            self.btn_meta_fold.setToolTip(tr("mission.fold_tip"))

    def _sync_meta_title(self) -> None:
        if isinstance(self._editing, SuiteDoc):
            self.meta_box.setTitle(tr("mission.meta_suite"))
        else:
            self.meta_box.setTitle(tr("mission.meta_mission"))
        self.meta_box._reposition_corner()

    def _load_meta(self, pkg: PackageDoc) -> None:
        self._loading_ui = True
        self.ed_id.setText(pkg.name)
        self.ed_title.setText(pkg.experiment or "")
        self.ed_times.setText(",".join(pkg.schedule.times))
        self.chk_enabled.setChecked(pkg.enabled)
        self.chk_sched.setChecked(pkg.schedule.enabled)
        idx = self.cmb_on_fail.findData(pkg.on_fail.value)
        self.cmb_on_fail.setCurrentIndex(max(0, idx))
        if isinstance(pkg, MissionDoc):
            oi = self.cmb_on_offline.findData(pkg.on_offline.value)
            self.cmb_on_offline.setCurrentIndex(max(0, oi))
            self.sp_reconnect_iv.setValue(float(pkg.reconnect_interval_s or 3))
            self.sp_reconnect_max.setValue(float(pkg.reconnect_max_wait_s or 0))
            self.cmb_on_offline.setEnabled(True)
            self.sp_reconnect_iv.setEnabled(True)
            self.sp_reconnect_max.setEnabled(True)
            self.chk_timeline.setVisible(True)
            # Trust mission.execution only — do not force-on from leftover start_at_s
            self.chk_timeline.setChecked(
                (pkg.execution or "serial").lower() == "timeline"
            )
        else:
            self.cmb_on_offline.setEnabled(False)
            self.sp_reconnect_iv.setEnabled(False)
            self.sp_reconnect_max.setEnabled(False)
            self.chk_timeline.setVisible(False)
            self.chk_timeline.setChecked(False)
        self.ed_desc.setText(pkg.description)
        # 仅同步「启动时刻」控件使能，勿在加载时标脏 / 重刷列表
        if hasattr(self, "st_start_at"):
            self.st_start_at.setEnabled(self.chk_timeline.isChecked())
        self._sync_view_lanes_btn()
        self._loading_ui = False

    def _on_timeline_toggled(self, on: bool) -> None:
        on = bool(on)
        if hasattr(self, "st_start_at"):
            self.st_start_at.setEnabled(on)
        if self._loading_ui:
            self._sync_view_lanes_btn()
            return
        if isinstance(self._editing, MissionDoc):
            self._editing.execution = "timeline" if on else "serial"
            # Keep start_at_s in memory while unchecked so accidental toggle
            # can be reversed; offsets are cleared on save when serial.
        self._sync_view_lanes_btn()
        self._mark_dirty()
        if isinstance(self._editing, MissionDoc):
            # refresh list labels (@t0)
            row = self.stage_list.currentRow()
            self._reload_stage_list()
            if row >= 0:
                self.stage_list.blockSignals(True)
                try:
                    self.stage_list.setCurrentRow(row)
                finally:
                    self.stage_list.blockSignals(False)

    def _reload_stage_list(self) -> None:
        # blockSignals：clear 会触发 currentRowChanged(-1)，若此时回写表单会写错节点
        self.stage_list.blockSignals(True)
        try:
            self.stage_list.clear()
            if not isinstance(self._editing, MissionDoc):
                return
            for st in self._editing.stages:
                self.stage_list.addItem(self._stage_item_text(st))
        finally:
            self.stage_list.blockSignals(False)

    def _stage_item_text(self, st: Stage) -> str:
        skip = tr("mission.skip_mark") if st.skip else ""
        t0 = ""
        if self.chk_timeline.isChecked():
            if st.start_at_s is not None:
                t0 = f" @{st.start_at_s:.0f}s"
            else:
                t0 = " @0s"
        if st.is_inline:
            return f"● {st.display_label}  · {st.device}{t0}{skip}"
        return f"○ {st.display_label}  · ref:{st.script}{t0}{skip}"

    def _select_stage_row(self, row: int) -> None:
        """Programmatic selection after list rebuild — avoid flush-on-stale-index."""
        self._loading_ui = True
        try:
            self._reload_stage_list()
            if (
                row < 0
                or not isinstance(self._editing, MissionDoc)
                or not self._editing.stages
            ):
                self._stage_i = -1
                self.stage_list.blockSignals(True)
                try:
                    self.stage_list.setCurrentRow(-1)
                finally:
                    self.stage_list.blockSignals(False)
                self.stage_form.setCurrentIndex(7)
                self._sync_stage_params_chrome(None)
                return
            row = max(0, min(row, len(self._editing.stages) - 1))
            self._stage_i = row
            self.stage_list.blockSignals(True)
            try:
                self.stage_list.setCurrentRow(row)
            finally:
                self.stage_list.blockSignals(False)
        finally:
            self._loading_ui = False
        if isinstance(self._editing, MissionDoc) and 0 <= row < len(self._editing.stages):
            self._load_stage_form(self._editing.stages[row])

    def _sync_stage_params_chrome(self, st: Stage | None) -> None:
        """Empty state: hide 节点通用; selected: show it and title 任务参数（名称）."""
        has = st is not None
        if hasattr(self, "_stage_common_wrap"):
            self._stage_common_wrap.setVisible(has)
        if hasattr(self, "stage_params_box"):
            if has:
                name = (st.display_label or st.label or st.id or tr("mission.stage_params_empty")).strip()
                self.stage_params_box.setTitle(tr("mission.stage_params").format(name=name))
            else:
                self.stage_params_box.setTitle(tr("mission.stage_params_empty"))
            try:
                self.stage_params_box._reposition_corner()
            except Exception:
                pass

    def _reload_suite_list(self) -> None:
        self.suite_list.blockSignals(True)
        try:
            self.suite_list.clear()
            if not isinstance(self._editing, SuiteDoc):
                return
            for it in self._editing.sequence:
                sk = tr("mission.skip_mark") if it.skip else ""
                lab = f" — {it.label}" if it.label else ""
                m = self._missions.get(it.mission)
                shown = self._pkg_display_name(m) if m is not None else it.mission
                if shown != it.mission:
                    shown = f"{shown}（{it.mission}）"
                self.suite_list.addItem(f"{shown}{lab}{sk}")
        finally:
            self.suite_list.blockSignals(False)

    def _refresh_mission_combo(self) -> None:
        self.cmb_add_mission.clear()
        for name in sorted(self._missions.keys()):
            m = self._missions[name]
            shown = self._pkg_display_name(m)
            label = f"{shown}（{name}）" if shown != name else name
            self.cmb_add_mission.addItem(label, name)

    def _on_stage_selected(self, row: int) -> None:
        if self._loading_ui:
            return
        if self._stage_i >= 0 and isinstance(self._editing, MissionDoc):
            try:
                self._flush_stage_form(self._stage_i)
            except Exception:
                pass
        self._stage_i = row
        if row < 0 or not isinstance(self._editing, MissionDoc):
            self.stage_form.setCurrentIndex(7)
            self._sync_stage_params_chrome(None)
            return
        if row >= len(self._editing.stages):
            self.stage_form.setCurrentIndex(7)
            self._sync_stage_params_chrome(None)
            return
        self._load_stage_form(self._editing.stages[row])

    def _load_stage_form(self, st: Stage) -> None:
        self._loading_ui = True
        self._sync_stage_params_chrome(st)
        self.st_label.setText(st.label or st.id)
        self.st_id.setText(st.id)
        self.st_tags.setText(",".join(st.tags))
        self.st_delay_after.setValue(float(st.delay_after_s or 0))
        self.st_max_dur.setValue(float(st.max_duration_s or 0))
        lane = (st.lane or "").strip() or (st.device or "")
        i_lane = self.st_lane.findText(lane)
        if i_lane >= 0:
            self.st_lane.setCurrentIndex(i_lane)
        else:
            self.st_lane.setEditText(lane)
        self.st_start_at.setValue(
            float(st.start_at_s) if st.start_at_s is not None else 0.0
        )
        cw = st.complete_when
        types = {c.type for c in (cw.conditions if cw else [])}
        self.chk_exp_end.setChecked("exp_end" in types)
        self.chk_data_stall.setChecked("data_stall" in types)
        self.chk_script_done.setChecked("script_done" in types)
        if st.is_inline and st.device == "analyzer":
            self.stage_form.setCurrentIndex(0)
            self.form_an.load_steps(st.steps)
        elif st.is_inline and st.device == "motor":
            self.stage_form.setCurrentIndex(1)
            self.form_mo.load_steps(st.steps)
        elif st.is_inline and st.device == "relay":
            self.stage_form.setCurrentIndex(2)
            self.form_re.load_steps(st.steps)
        elif st.is_inline and st.device == "timer":
            self.stage_form.setCurrentIndex(3)
            self.form_delay.load_steps(st.steps)
            # Hide completion options noise for timer — leave values as-is
            self.chk_exp_end.setChecked(False)
            self.chk_data_stall.setChecked(False)
            self.chk_script_done.setChecked(False)
        elif st.is_inline and st.device == "ctd":
            self.stage_form.setCurrentIndex(5)
            self.form_ctd.load_steps(st.steps)
        elif st.script:
            self.stage_form.setCurrentIndex(4)
            self.form_sc.path.setText(st.script)
        else:
            self.stage_form.setCurrentIndex(5)
        self._loading_ui = False

    def _collect_meta(self) -> dict:
        uid = self.ed_id.text().strip()
        if not uid:
            raise ValueError(tr("mission.id_empty_err"))
        if not _ID_RE.match(uid).hasMatch():
            raise ValueError(tr("mission.id_invalid_err"))
        raw = self.ed_times.text().strip()
        if raw and not self.ed_times.hasAcceptableInput():
            raise ValueError(tr("mission.times_format_err"))
        times: list[str] = []
        for t in raw.split(","):
            slot = t.strip()
            if not slot:
                continue
            if not _ONE_TIME_RE.match(slot).hasMatch():
                raise ValueError(f"无效时刻「{slot}」，须为 HH:MM（00–23:00–59）")
            times.append(slot)
        on_fail = OnFail(str(self.cmb_on_fail.currentData() or "abort"))
        try:
            on_offline = OnOffline(str(self.cmb_on_offline.currentData() or "wait_reconnect"))
        except ValueError:
            on_offline = OnOffline.WAIT_RECONNECT
        # 归类 / 标签已从界面移除，保留包内既有值以免保存时冲掉
        category = ""
        tags: list[str] = []
        if self._editing is not None:
            category = str(getattr(self._editing, "category", "") or "")
            tags = list(getattr(self._editing, "tags", []) or [])
        return {
            "name": uid,
            "category": category,
            "experiment": self.ed_title.text().strip(),
            "tags": tags,
            "description": self.ed_desc.text().strip(),
            "enabled": self.chk_enabled.isChecked(),
            "schedule": Schedule(times=times, enabled=self.chk_sched.isChecked()),
            "on_fail": on_fail,
            "on_offline": on_offline,
            "reconnect_interval_s": float(self.sp_reconnect_iv.value()),
            "reconnect_max_wait_s": float(self.sp_reconnect_max.value()),
            "concurrency": (
                getattr(self._editing, "concurrency", None) or Concurrency()
            ),
            "execution": "timeline" if self.chk_timeline.isChecked() else "serial",
        }

    def _flush_stage_form(self, index: int) -> None:
        if not isinstance(self._editing, MissionDoc):
            return
        if index < 0 or index >= len(self._editing.stages):
            return
        st = self._editing.stages[index]
        st.label = self.st_label.text().strip() or st.id
        st.id = self.st_id.text().strip() or st.id
        st.tags = [t.strip() for t in self.st_tags.text().split(",") if t.strip()]
        st.lane = self.st_lane.currentText().strip()
        if self.chk_timeline.isChecked():
            st.start_at_s = float(self.st_start_at.value())
        # serial: keep in-memory offsets until save clears them
        st.delay_after_s = float(self.st_delay_after.value())
        md = float(self.st_max_dur.value())
        st.max_duration_s = md if md > 0 else None
        conds: list[Condition] = []
        if self.chk_exp_end.isChecked():
            conds.append(Condition(type="exp_end"))
        if self.chk_data_stall.isChecked():
            conds.append(Condition(type="data_stall", window_s=20, min_stable=6))
        if self.chk_script_done.isChecked():
            conds.append(Condition(type="script_done"))
        st.complete_when = (
            CompleteWhen(mode=CompleteMode.ANY, conditions=conds) if conds else None
        )
        page = self.stage_form.currentIndex()
        if page == 0:
            st.device, st.script, st.steps = "analyzer", "", self.form_an.build_steps()
        elif page == 1:
            st.device, st.script, st.steps = "motor", "", self.form_mo.build_steps()
        elif page == 2:
            st.device, st.script, st.steps = "relay", "", self.form_re.build_steps()
        elif page == 3:
            secs = self.form_delay.seconds()
            st.device, st.script, st.steps = "timer", "", self.form_delay.build_steps()
            st.complete_when = None
            st.max_duration_s = max(secs + 5.0, 60.0)
            if not self.st_label.text().strip() or st.label.startswith("Delay") or st.label.startswith("timer"):
                st.label = self.form_delay.suggest_label()
                self.st_label.setText(st.label)
        elif page == 4:
            st.device, st.steps, st.script = "", [], self.form_sc.path.text().strip()
        elif page == 5:
            st.device, st.script, st.steps = "ctd", "", self.form_ctd.build_steps()
        elif page == 6:
            # Legacy removed-device page: keep existing device/steps unchanged
            pass
        item = self.stage_list.item(index)
        if item is not None:
            item.setText(self._stage_item_text(st))
        # Keep 任务参数（名称） in sync when display name / id changes
        if self._stage_i == index:
            self._sync_stage_params_chrome(st)

    def _collect_into_editing(self) -> PackageDoc:
        meta = self._collect_meta()
        if isinstance(self._editing, MissionDoc):
            if self._stage_i >= 0:
                self._flush_stage_form(self._stage_i)
            m = self._editing
            m.name = meta["name"]
            m.category = meta["category"]
            m.experiment = meta["experiment"]
            m.tags = meta["tags"]
            m.description = meta["description"]
            m.enabled = meta["enabled"]
            m.schedule = meta["schedule"]
            m.on_fail = meta["on_fail"]
            m.on_offline = meta["on_offline"]
            m.reconnect_interval_s = meta["reconnect_interval_s"]
            m.reconnect_max_wait_s = meta["reconnect_max_wait_s"]
            m.concurrency = meta["concurrency"]
            m.execution = meta.get("execution") or "serial"
            if (m.execution or "").lower() != "timeline":
                for st in m.stages:
                    st.start_at_s = None
            if not m.stages:
                raise ValueError(tr("mission.need_stage"))
            return m
        if isinstance(self._editing, SuiteDoc):
            s = self._editing
            s.name = meta["name"]
            s.category = meta["category"]
            s.experiment = meta["experiment"]
            s.tags = meta["tags"]
            s.description = meta["description"]
            s.enabled = meta["enabled"]
            s.schedule = meta["schedule"]
            s.on_fail = meta["on_fail"]
            s.concurrency = meta["concurrency"]
            if not s.sequence:
                raise ValueError(tr("mission.need_suite_item"))
            return s
        raise ValueError(tr("mission.no_edit_target"))

    def _new_mission(self) -> None:
        n = 1
        name = f"mission{n}"
        while name in self._missions or name in self._suites:
            n += 1
            name = f"mission{n}"
        stages = [
            make_stage(
                stage_id="sample_a",
                device="analyzer",
                label="Electrochemistry · Sample A",
                method="ocp",
                tags=["sample"],
            ),
            make_stage(
                stage_id="motor", device="motor", label="Stepper Motor", tags=["posture"]
            ),
            make_stage(
                stage_id="relay", device="relay", label="Relay", tags=["valve"]
            ),
            make_stage(
                stage_id="sample_b",
                device="analyzer",
                label="Electrochemistry · Sample B",
                method="eis",
                tags=["sample"],
            ),
        ]
        # Stagger same-lane (analyzer) starts so the template is not all @0
        stages[0].start_at_s = 0.0
        stages[1].start_at_s = 0.0
        stages[2].start_at_s = 0.0
        stages[3].start_at_s = 90.0
        doc = MissionDoc(
            name=name,
            category="",
            experiment="New Integrated Mission",
            tags=["visualization"],
            description="Timeline parallel example: stages arranged by lane and start time",
            execution="timeline",
            stages=stages,
        )
        self._editing = doc
        self.editor_stack.setCurrentIndex(0)
        self._sync_meta_title()
        self._load_meta(doc)
        self._select_stage_row(0 if stages else -1)
        self._set_dirty(True)
        QMessageBox.information(
            self, tr("mission.kind_mission"), tr("mission.new_created").format(name=doc.experiment, id=name)
        )

    def _new_suite(self) -> None:
        n = 1
        name = f"suite{n}"
        while name in self._missions or name in self._suites:
            n += 1
            name = f"suite{n}"
        seq = [SuiteItem(mission=m) for m in list(self._missions.keys())[:3]]
        if not seq:
            QMessageBox.warning(self, tr("mission.kind_suite"), tr("mission.new_suite_empty"))
            return
        doc = SuiteDoc(
            name=name,
            category="",
            experiment="New Suite",
            description="Sequential multi-mission execution",
            sequence=seq,
        )
        self._editing = doc
        self.editor_stack.setCurrentIndex(1)
        self._sync_meta_title()
        self._load_meta(doc)
        self._reload_suite_list()
        self._set_dirty(True)

    def _duplicate(self) -> None:
        if self._editing is None:
            return
        try:
            pkg = self._collect_into_editing()
        except Exception as e:
            QMessageBox.warning(self, tr("mission.dup_failed"), str(e))
            return
        pkg.name = f"{pkg.name}_copy"
        pkg.path = ""
        self._editing = pkg
        self._sync_meta_title()
        self._load_meta(pkg)
        self._set_dirty(True)
        if isinstance(pkg, MissionDoc):
            self.editor_stack.setCurrentIndex(0)
            self._select_stage_row(0 if pkg.stages else -1)
        else:
            self.editor_stack.setCurrentIndex(1)
            self._reload_suite_list()

    def _delete_pkg(self) -> None:
        meta = self._selected_pkg_meta()
        if not meta:
            return
        name, kind = meta
        path = None
        if kind == "suite" and name in self._suites:
            path = self._suites[name].path
        elif name in self._missions:
            path = self._missions[name].path
        if not path:
            QMessageBox.information(self, tr("mission.del_title"), tr("mission.del_draft_ok"))
            return
        if (
            QMessageBox.question(self, tr("mission.del_title"), tr("mission.del_confirm").format(path=path))
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as e:
            QMessageBox.warning(self, tr("mission.del_failed"), str(e))
            return
        self.reload_requested.emit()

    def _add_stage(self, kind: str) -> None:
        if not isinstance(self._editing, MissionDoc):
            QMessageBox.information(self, tr("mission.kind_mission"), tr("mission.on_mission_node"))
            return
        if self._stage_i >= 0:
            try:
                self._flush_stage_form(self._stage_i)
            except Exception:
                pass
        n = len(self._editing.stages) + 1
        if kind == "script":
            st = Stage(
                id=f"ref_{n}",
                label=f"Script ref {n}",
                script="analyzer/ocp_short.json",
            )
        elif kind == "timer":
            st = make_delay_stage(stage_id=f"delay_{n}", seconds=30.0)
        else:
            st = make_stage(
                stage_id=f"{kind}_{n}",
                device=kind,
                label=f"{kind}_{n}",
                method="ocp",
            )
        self._editing.stages.append(st)
        self._select_stage_row(len(self._editing.stages) - 1)
        self._set_dirty(True)

    def _move_stage(self, delta: int) -> None:
        if not isinstance(self._editing, MissionDoc):
            return
        i = self.stage_list.currentRow()
        j = i + delta
        if i < 0 or j < 0 or j >= len(self._editing.stages):
            return
        try:
            self._flush_stage_form(i)
        except Exception:
            pass
        stages = self._editing.stages
        stages[i], stages[j] = stages[j], stages[i]
        self._select_stage_row(j)
        self._set_dirty(True)

    def _toggle_skip(self) -> None:
        if not isinstance(self._editing, MissionDoc):
            return
        i = self.stage_list.currentRow()
        if i < 0:
            return
        try:
            self._flush_stage_form(i)
        except Exception:
            pass
        self._editing.stages[i].skip = not self._editing.stages[i].skip
        self._select_stage_row(i)
        self._set_dirty(True)

    def _remove_stage(self) -> None:
        if not isinstance(self._editing, MissionDoc):
            return
        i = self.stage_list.currentRow()
        if i < 0:
            return
        del self._editing.stages[i]
        if self._editing.stages:
            self._select_stage_row(min(i, len(self._editing.stages) - 1))
        else:
            self._select_stage_row(-1)
        self._set_dirty(True)

    def _suite_add(self) -> None:
        if not isinstance(self._editing, SuiteDoc):
            return
        name = str(self.cmb_add_mission.currentData() or "")
        if not name:
            return
        self._editing.sequence.append(SuiteItem(mission=name))
        self._reload_suite_list()
        self.suite_list.setCurrentRow(len(self._editing.sequence) - 1)
        self._set_dirty(True)

    def _suite_move(self, delta: int) -> None:
        if not isinstance(self._editing, SuiteDoc):
            return
        i = self.suite_list.currentRow()
        j = i + delta
        seq = self._editing.sequence
        if i < 0 or j < 0 or j >= len(seq):
            return
        seq[i], seq[j] = seq[j], seq[i]
        self._reload_suite_list()
        self.suite_list.blockSignals(True)
        try:
            self.suite_list.setCurrentRow(j)
        finally:
            self.suite_list.blockSignals(False)
        self._set_dirty(True)

    def _suite_rm(self) -> None:
        if not isinstance(self._editing, SuiteDoc):
            return
        i = self.suite_list.currentRow()
        if i < 0:
            return
        del self._editing.sequence[i]
        self._reload_suite_list()
        if self.suite_list.count():
            self.suite_list.setCurrentRow(min(i, self.suite_list.count() - 1))
        self._set_dirty(True)

    def _validate(self) -> None:
        try:
            pkg = self._collect_into_editing()
            if isinstance(pkg, MissionDoc):
                validate_mission_dict(mission_to_dict(pkg))
                kind = tr("mission.kind_mission")
            else:
                validate_suite_dict(suite_to_dict(pkg))
                missing = [
                    it.mission
                    for it in pkg.sequence
                    if not it.skip and it.mission not in self._missions
                ]
                if missing:
                    raise ValueError("Referenced missing missions: " + ", ".join(missing))
                kind = tr("mission.kind_suite")
            dialogs.sys_info(
                self,
                tr("mission.validate_ok"),
                informative=tr("mission.validate_ok_info").format(name=pkg.name, kind=kind),
            )
        except Exception as e:
            dialogs.sys_warn(self, tr("mission.validate_failed"), informative=str(e))

    def _retarget_suite_refs(self, old_name: str, new_name: str) -> None:
        """When a mission unique id changes, rewrite suite sequence references."""
        if not old_name or not new_name or old_name == new_name:
            return
        for suite in self._suites.values():
            if suite is self._editing:
                continue
            changed = False
            for it in suite.sequence:
                if it.mission == old_name:
                    it.mission = new_name
                    changed = True
            if not changed or not suite.path:
                continue
            try:
                save_package(Path(suite.path), suite)
            except Exception as e:
                log.warning("retarget suite %s refs failed: %s", suite.name, e)

    def _save(self) -> None:
        try:
            # 记住原路径 / 原唯一标识：已有文件更新原文件；改标识则改文件名并修正实验包引用
            old_path = (
                Path(self._editing.path)
                if self._editing is not None and self._editing.path
                else None
            )
            prev_name = self._editing.name if self._editing is not None else ""
            pkg = self._collect_into_editing()

            def _same_file(other_path: str) -> bool:
                if not old_path or not other_path:
                    return False
                try:
                    return Path(other_path).resolve() == old_path.resolve()
                except OSError:
                    return False

            # 唯一标识已被其它编排占用
            for other in list(self._missions.values()) + list(self._suites.values()):
                if other.name != pkg.name:
                    continue
                if _same_file(other.path):
                    continue
                raise ValueError(
                    tr("mission.id_conflict").format(name=pkg.name)
                )

            if old_path and old_path.is_file():
                suffix = old_path.suffix or ".json"
                target = self.missions_dir / (safe_filename(pkg.name) + suffix)
                if (
                    target.resolve() != old_path.resolve()
                    and target.exists()
                ):
                    raise ValueError(
                        tr("mission.file_exists").format(name=target.name)
                    )
                save_package(target, pkg)
                pkg.path = str(target)
                if target.resolve() != old_path.resolve():
                    try:
                        old_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                path = target
            else:
                path = self.missions_dir / (safe_filename(pkg.name) + ".json")
                if path.exists():
                    # 新建草稿却撞上已有文件名
                    raise ValueError(
                        tr("mission.file_exists2").format(name=path.name)
                    )
                save_package(path, pkg)
                pkg.path = str(path)

            if isinstance(pkg, MissionDoc):
                self._retarget_suite_refs(prev_name, pkg.name)

            self._set_dirty(False)
            self._prefer_select = pkg.name
            dialogs.sys_info(self, tr("mission.save_ok"), informative=tr("mission.save_ok_info").format(path=path))
            self.reload_requested.emit()
        except Exception as e:
            dialogs.sys_warn(self, tr("mission.save_failed"), informative=str(e))

    def _run_target_names(self) -> list[str]:
        names = self._checked_pkg_names()
        if not names:
            sel = self._selected_pkg_name()
            if sel:
                names = [sel]
        return names

    def _emit_run(self) -> None:
        names = self._run_target_names()
        if not names:
            dialogs.sys_warn(
                self,
                tr("mission.no_select_run"),
                informative=tr("mission.no_select_run_info"),
            )
            return
        if getattr(self, "_dirty", False):
            editing = getattr(self, "_editing", None)
            edit_name = getattr(editing, "name", "") if editing is not None else ""
            if edit_name and edit_name in names:
                dialogs.sys_warn(
                    self,
                    tr("mission.unsaved_warn"),
                    informative=(
                        tr("mission.unsaved_info").format(name=edit_name)

                    ),
                )
                return
        self.run_requested.emit(names)
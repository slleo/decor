from __future__ import annotations
from app.i18n import tr

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.ui import icons as ic

_DIALOG_MIN_WIDTH = 360
_ICON_PX = 20


# 模态 exec，避免 Windows 标题栏追加「- 应用显示名」
def run_modal(dialog: QDialog | QMessageBox) -> int:
    old_display = QGuiApplication.applicationDisplayName()
    old_name = QGuiApplication.applicationName()
    QGuiApplication.setApplicationDisplayName("")
    # 保留短进程名供任务管理器；清空 display 可去掉标题后缀
    try:
        return int(dialog.exec())
    finally:
        QGuiApplication.setApplicationDisplayName(old_display)
        QGuiApplication.setApplicationName(old_name)


def _theme_of(parent: QWidget | None) -> str:
    app = QGuiApplication.instance()
    if app is not None:
        t = app.property("marineTheme")
        if t:
            return str(t)
    if parent is not None:
        t = parent.property("_theme")
        if t:
            return str(t)
    return "dark"


# 紧凑系统对话框：约 20px 图标，短标题也有合适宽度
def _compact_dialog(
    parent: QWidget | None,
    *,
    title: str,
    text: str,
    informative: str = "",
    icon_name: str,
    icon_color: str,
    buttons: QDialogButtonBox.StandardButton,
    default: QDialogButtonBox.StandardButton | None = None,
) -> int:
    theme = _theme_of(parent)
    dlg = QDialog(parent)
    dlg.setObjectName("exitConfirmDialog")
    dlg.setWindowTitle(tr("dlg.sys_title"))
    dlg.setModal(True)
    dlg.setMinimumWidth(_DIALOG_MIN_WIDTH)
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 18, 20, 16)
    root.setSpacing(14)

    head = QHBoxLayout()
    head.setSpacing(12)
    icon_lbl = QLabel()
    icon_lbl.setObjectName("exitDialogIcon")
    icon_lbl.setFixedSize(28, 28)
    icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon_lbl.setPixmap(ic.icon(icon_name, icon_color, theme).pixmap(_ICON_PX, _ICON_PX))

    texts = QVBoxLayout()
    texts.setSpacing(4)
    title_lbl = QLabel(title)
    title_lbl.setObjectName("exitDialogTitle")
    title_lbl.setWordWrap(True)
    texts.addWidget(title_lbl)
    body = (text or "").strip()
    info = (informative or "").strip()
    # 标题作主标题；text 作副标题（除非它是唯一内容）
    if body and body != title:
        sub = QLabel(body)
        sub.setObjectName("exitDialogSubtitle")
        sub.setWordWrap(True)
        sub.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(sub)
    if info:
        info_lbl = QLabel(info)
        info_lbl.setObjectName("exitDialogSubtitle")
        info_lbl.setWordWrap(True)
        info_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(info_lbl)
    head.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
    head.addLayout(texts, 1)
    root.addLayout(head)

    box = QDialogButtonBox(buttons)
    # 本地化 Yes/No / OK 按钮
    mapping = {
        QDialogButtonBox.StandardButton.Ok: tr("dlg.ok"),
        QDialogButtonBox.StandardButton.Yes: tr("dlg.yes"),
        QDialogButtonBox.StandardButton.No: tr("dlg.no"),
        QDialogButtonBox.StandardButton.Cancel: tr("dlg.cancel"),
    }
    for std, label in mapping.items():
        btn = box.button(std)
        if btn is not None:
            btn.setText(label)
            btn.setMinimumWidth(78)
            btn.setMinimumHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if default is not None:
        def_btn = box.button(default)
        if def_btn is not None:
            def_btn.setDefault(True)
            def_btn.setFocus()
    yes = box.button(QDialogButtonBox.StandardButton.Yes)
    if yes is not None:
        yes.setObjectName("primaryBtn")
    ok = box.button(QDialogButtonBox.StandardButton.Ok)
    if ok is not None:
        ok.setObjectName("primaryBtn")

    root.addWidget(box)
    box.accepted.connect(dlg.accept)
    box.rejected.connect(dlg.reject)

    return run_modal(dlg)


def sys_info(parent: QWidget | None, text: str, *, informative: str = "") -> None:
    _compact_dialog(
        parent,
        title=text or tr("dlg.hint"),
        text="",
        informative=informative,
        icon_name="information-outline",
        icon_color="info",
        buttons=QDialogButtonBox.StandardButton.Ok,
        default=QDialogButtonBox.StandardButton.Ok,
    )


def sys_warn(parent: QWidget | None, text: str, *, informative: str = "") -> None:
    _compact_dialog(
        parent,
        title=text or tr("dlg.warning"),
        text="",
        informative=informative,
        icon_name="alert-circle-outline",
        icon_color="warn",
        buttons=QDialogButtonBox.StandardButton.Ok,
        default=QDialogButtonBox.StandardButton.Ok,
    )


def sys_ask(parent: QWidget | None, text: str) -> bool:
    code = _compact_dialog(
        parent,
        title=text or tr("dlg.confirm"),
        text="",
        informative="",
        icon_name="help-circle-outline",
        icon_color="info",
        buttons=QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No,
        default=QDialogButtonBox.StandardButton.No,
    )
    return code == QDialog.DialogCode.Accepted


def smart_match_dialog(
    parent: QWidget | None,
    *,
    lines: list[str],
    theme: str = "dark",
    can_auto_connect: bool = True,
) -> str:
    """Show auto-match results. Returns 'auto' or 'cancel'."""
    dlg = QDialog(parent)
    dlg.setObjectName("exitConfirmDialog")
    dlg.setWindowTitle(tr("dlg.sys_title"))
    dlg.setModal(True)
    dlg.setMinimumWidth(420)
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 18, 20, 16)
    root.setSpacing(14)

    head = QHBoxLayout()
    head.setSpacing(12)
    icon_lbl = QLabel()
    icon_lbl.setObjectName("exitDialogIcon")
    icon_lbl.setFixedSize(28, 28)
    icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon_name = "auto-fix" if lines else "alert-circle-outline"
    icon_lbl.setPixmap(ic.icon(icon_name, "accent" if lines else "warn", theme).pixmap(20, 20))

    texts = QVBoxLayout()
    texts.setSpacing(4)
    title = QLabel(tr("dlg.smart_match_done") if lines else tr("dlg.smart_match_none"))
    title.setObjectName("exitDialogTitle")
    if lines:
        sub = QLabel(tr("dlg.smart_match_sub"))
    else:
        sub = QLabel(tr("dlg.smart_match_fail_sub"))
    sub.setObjectName("exitDialogSubtitle")
    sub.setWordWrap(True)
    texts.addWidget(title)
    texts.addWidget(sub)
    head.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
    head.addLayout(texts, 1)
    root.addLayout(head)

    if lines:
        body = QLabel("\n".join(lines))
        body.setObjectName("smartMatchBody")
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(body)

    row = QHBoxLayout()
    row.setSpacing(8)
    row.addStretch(1)
    btn_cancel = QPushButton(tr("dlg.cancel"))
    btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_cancel.setMinimumWidth(78)
    btn_cancel.setMinimumHeight(32)
    row.addWidget(btn_cancel)

    btn_auto: QPushButton | None = None
    if lines and can_auto_connect:
        btn_auto = QPushButton(tr("dlg.auto_connect"))
        btn_auto.setObjectName("primaryBtn")
        btn_auto.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_auto.setMinimumWidth(96)
        btn_auto.setMinimumHeight(32)
        row.addWidget(btn_auto)
    root.addLayout(row)

    result = {"action": "cancel"}

    def _done(action: str) -> None:
        result["action"] = action
        dlg.accept()

    btn_cancel.clicked.connect(lambda: _done("cancel"))
    if btn_auto is not None:
        btn_auto.clicked.connect(lambda: _done("auto"))
    dlg.rejected.connect(lambda: result.update(action="cancel"))
    # 默认焦点：取消
    btn_cancel.setDefault(True)
    btn_cancel.setFocus()

    run_modal(dlg)
    return result["action"]


def countdown_run_dialog(
    parent: QWidget | None,
    *,
    default_s: int = 60,
) -> int | None:
    """Timed run dialog. Returns countdown seconds, or ``None`` if cancelled."""
    theme = _theme_of(parent)
    dlg = QDialog(parent)
    dlg.setObjectName("exitConfirmDialog")
    dlg.setWindowTitle(tr("dlg.sys_title"))
    dlg.setModal(True)
    dlg.setMinimumWidth(_DIALOG_MIN_WIDTH)
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

    root = QVBoxLayout(dlg)
    root.setContentsMargins(20, 18, 20, 16)
    root.setSpacing(14)

    head = QHBoxLayout()
    head.setSpacing(12)
    icon_lbl = QLabel()
    icon_lbl.setObjectName("exitDialogIcon")
    icon_lbl.setFixedSize(28, 28)
    icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon_lbl.setPixmap(ic.icon("timer-outline", "accent", theme).pixmap(_ICON_PX, _ICON_PX))

    texts = QVBoxLayout()
    texts.setSpacing(4)
    title = QLabel(tr("dlg.timer_title"))
    title.setObjectName("exitDialogTitle")
    sub = QLabel(tr("dlg.timer_sub"))
    sub.setObjectName("exitDialogSubtitle")
    sub.setWordWrap(True)
    texts.addWidget(title)
    texts.addWidget(sub)
    head.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
    head.addLayout(texts, 1)
    root.addLayout(head)

    spin_row = QHBoxLayout()
    spin_row.setSpacing(8)
    spin_lab = QLabel(tr("dlg.timer_label"))
    spin_lab.setObjectName("exitDialogSubtitle")
    spin = QSpinBox()
    spin.setRange(0, 9_999_999)
    spin.setValue(max(0, min(9_999_999, int(default_s))))
    spin.setSuffix(" s")
    spin.setMinimumWidth(140)
    spin.setMinimumHeight(28)
    spin_row.addWidget(spin_lab)
    spin_row.addWidget(spin, 1)
    root.addLayout(spin_row)

    box = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    ok = box.button(QDialogButtonBox.StandardButton.Ok)
    cancel = box.button(QDialogButtonBox.StandardButton.Cancel)
    if ok is not None:
        ok.setText(tr("dlg.timer_ok"))
        ok.setObjectName("primaryBtn")
        ok.setMinimumWidth(78)
        ok.setMinimumHeight(32)
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setDefault(True)
    if cancel is not None:
        cancel.setText(tr("dlg.cancel"))
        cancel.setMinimumWidth(78)
        cancel.setMinimumHeight(32)
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    root.addWidget(box)
    box.accepted.connect(dlg.accept)
    box.rejected.connect(dlg.reject)
    spin.setFocus()

    if run_modal(dlg) != int(QDialog.DialogCode.Accepted):
        return None
    return int(spin.value())
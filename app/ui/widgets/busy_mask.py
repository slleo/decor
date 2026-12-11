"""全窗半透明忙碌遮罩，带可关闭信息卡片。"""

from __future__ import annotations
from app.i18n import tr

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.ui import icons as ic

try:
    import qtawesome as qta
except ImportError:  # pragma: no cover
    qta = None  # type: ignore


class BusyMask(QWidget):
    """半透明遮罩+消息卡片；点 X 可取消等待。"""

    cancel_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("busyMask")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

        self._theme = "dark"
        self._spin = None
        self._closable = True

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.addStretch(1)

        self._card = QFrame()
        self._card.setObjectName("busyMaskCard")
        self._card.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        card_lay = QHBoxLayout(self._card)
        # 右侧留白给浮动 X（不额外占标题行）
        card_lay.setContentsMargins(18, 16, 8, 16)
        card_lay.setSpacing(14)

        self._icon = QToolButton()
        self._icon.setObjectName("busyMaskSpinner")
        self._icon.setEnabled(False)
        self._icon.setAutoRaise(True)
        self._icon.setFixedSize(36, 36)
        self._icon.setIconSize(self._icon.size() * 0.85)
        self._icon.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._icon.setStyleSheet(
            "QToolButton#busyMaskSpinner { border: none; background: transparent; }"
        )
        card_lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)

        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.setContentsMargins(0, 0, 22, 0)  # 标题避开右上角 X
        self._title = QLabel(tr("mask.initializing"))
        self._title.setObjectName("busyMaskTitle")
        self._detail = QLabel(tr("mask.please_wait"))
        self._detail.setObjectName("busyMaskDetail")
        self._detail.setWordWrap(True)
        self._detail.setMinimumWidth(280)
        self._detail.setMaximumWidth(420)
        texts.addWidget(self._title)
        texts.addWidget(self._detail)
        card_lay.addLayout(texts, 1)

        # 浮动关闭钮：挂在卡片上，右上角定位（不占布局行高）
        self._btn_close = QToolButton(self._card)
        self._btn_close.setObjectName("busyMaskClose")
        self._btn_close.setAutoRaise(True)
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setIconSize(self._btn_close.size() * 0.78)
        self._btn_close.setToolTip(tr("mask.cancel_tip"))
        self._btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_close.clicked.connect(self._emit_cancel)
        self._card.installEventFilter(self)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._card, 0, Qt.AlignmentFlag.AlignCenter)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)

        self.apply_theme(self._theme)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent

        if obj is self._card and event.type() == QEvent.Type.Resize:
            self._place_close_button()
        return super().eventFilter(obj, event)

    def _emit_cancel(self) -> None:
        # 延迟触发，避免在点击处理中重入 hide/cancel
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, self.cancel_requested.emit)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_close_button()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._place_close_button()

    # 将 X 钉在卡片右上角，不占用布局高度
    def _place_close_button(self) -> None:
        if not self._closable:
            self._btn_close.hide()
            return
        self._btn_close.show()
        margin = 4
        self._btn_close.move(
            max(0, self._card.width() - self._btn_close.width() - margin),
            margin,
        )
        self._btn_close.raise_()

    def apply_theme(self, theme: str) -> None:
        self._theme = theme or "dark"
        colors = ic.theme_colors(self._theme)
        if self._theme == "light":
            overlay = "rgba(36, 56, 73, 120)"
            card_bg = "#ffffff"
            border = "#c5d3e0"
            close_hover = "#eef3f7"
        else:
            overlay = "rgba(8, 14, 22, 170)"
            card_bg = "#1a2733"
            border = "#2c3e50"
            close_hover = "#243849"
        self.setStyleSheet(
            f"""
            QWidget#busyMask {{
                background-color: {overlay};
            }}
            QFrame#busyMaskCard {{
                background-color: {card_bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
            QLabel#busyMaskTitle {{
                color: {colors["fg"]};
                font-size: 15px;
                font-weight: 600;
            }}
            QLabel#busyMaskDetail {{
                color: {colors["muted"]};
                font-size: 12px;
            }}
            QToolButton#busyMaskClose {{
                border: none;
                border-radius: 6px;
                background: transparent;
                padding: 0px;
            }}
            QToolButton#busyMaskClose:hover {{
                background-color: {close_hover};
            }}
            """
        )
        self._btn_close.setIcon(ic.icon("close", "muted", self._theme))
        self._refresh_icon()

    def set_closable(self, closable: bool) -> None:
        """When False, hide the X button (e.g. application exit)."""
        self._closable = bool(closable)
        self._btn_close.setVisible(self._closable)

    def set_message(self, title: str, detail: str = "") -> None:
        self._title.setText(title or tr("mask.initializing"))
        self._detail.setText(detail or tr("mask.please_wait"))
        self._detail.setVisible(bool(detail))
        self._place_close_button()

    def show_busy(
        self, title: str, detail: str = "", *, closable: bool = True
    ) -> None:
        self.set_closable(closable)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.set_message(title, detail)
        if self.parent() is not None:
            self.setGeometry(self.parent().rect())
        self.show()
        self.raise_()
        self._place_close_button()
        self._refresh_icon()

    def hide_busy(self) -> None:
        self._stop_spin()
        self.set_closable(True)
        self.hide()

    def _refresh_icon(self) -> None:
        self._stop_spin()
        if qta is None:
            self._icon.setIcon(ic.icon("sync", "accent", self._theme))
            return
        try:
            spin = qta.Spin(self._icon, interval=80, step=12)
            self._spin = spin
            color = QColor(ic.theme_colors(self._theme)["accent"])
            self._icon.setIcon(
                qta.icon(
                    "mdi.loading",
                    options=[{"color": color, "animation": spin}],
                )
            )
        except Exception:
            self._icon.setIcon(ic.icon("sync", "accent", self._theme))

    def _stop_spin(self) -> None:
        spin = self._spin
        self._spin = None
        if spin is not None and hasattr(spin, "stop"):
            try:
                spin.stop()
            except Exception:
                pass

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._theme == "light":
            fill = QColor(36, 56, 73, 100)
        else:
            fill = QColor(8, 14, 22, 160)
        p = QPainter(self)
        p.fillRect(self.rect(), fill)
        super().paintEvent(event)

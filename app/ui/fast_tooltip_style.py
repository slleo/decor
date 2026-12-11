from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPolygonF
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QProxyStyle,
    QStyle,
    QStyleOption,
    QStyleOptionComplex,
    QWidget,
)

# ComboBox 箭头列目标宽度（QSS alone 在 Fusion 下常被忽略）
_COMBO_ARROW_W = 16
# Target tip content width (px); text is hard-wrapped to fit
_TOOLTIP_MAX_W = 350

# Keep a process-wide ref so the filter is not GC'd
_flat_tooltip_filter: QObject | None = None


def _is_tip_label(obj: QWidget) -> bool:
    """True only for real Qt tooltips — never match normal windows.

    ``flags & ToolTip`` is WRONG: Qt.ToolTip includes the Window bit, so it
    matches QMainWindow / QSplashScreen and would setMaximumWidth on them.
    """
    if obj.inherits("QTipLabel"):
        return True
    try:
        wtype = obj.windowFlags() & Qt.WindowType.WindowType_Mask
        return wtype == Qt.WindowType.ToolTip
    except Exception:
        return False


def _plain_tip_text(raw: str) -> str:
    """Strip prior HTML wrap back to plain text."""
    text = raw or ""
    if text.lstrip().startswith("<") or "class=\"marineTip\"" in text:
        try:
            from PySide6.QtGui import QTextDocument

            doc = QTextDocument()
            doc.setHtml(text)
            text = doc.toPlainText()
        except Exception:
            pass
    return text.replace("\r\n", "\n")


def _wrap_tip_to_width(text: str, *, max_px: int, fm: QFontMetrics) -> str:
    """Hard-wrap plain text so each line fits ``max_px`` (CJK + ASCII).

    QTipLabel sizeHint ignores max-width when WordWrap is on, leaving a wide
    empty background. Pre-wrapping with real newlines makes sizeHint match text.
    """
    text = (text or "").strip()
    if not text:
        return text
    out_lines: list[str] = []
    for para in text.split("\n"):
        if not para:
            out_lines.append("")
            continue
        buf = ""
        for ch in para:
            trial = buf + ch
            if fm.horizontalAdvance(trial) <= max_px:
                buf = trial
                continue
            if buf:
                out_lines.append(buf)
                buf = ch
            else:
                out_lines.append(ch)
                buf = ""
        if buf:
            out_lines.append(buf)
    while out_lines and not out_lines[-1]:
        out_lines.pop()
    return "\n".join(out_lines)


def _fit_tip_window(tip: QWidget) -> None:
    """Shrink the tip window to the text sizeHint (no leftover wide background)."""
    try:
        tip.setMaximumWidth(16777215)
        tip.setMinimumWidth(0)
        tip.setMaximumHeight(16777215)
        tip.setWordWrap(False)  # type: ignore[attr-defined]
        tip.adjustSize()
        hint = tip.sizeHint()
        w = min(_TOOLTIP_MAX_W + 12, max(40, int(hint.width())))
        h = max(int(hint.height()), tip.fontMetrics().height() + 4)
        tip.setFixedSize(w, h)
    except Exception:
        pass


def _apply_tooltip_wrap(tip: QWidget) -> None:
    """Hard-wrap tip text to ~500px and size the window to the wrapped content."""
    if not _is_tip_label(tip):
        return

    try:
        raw = _plain_tip_text(str(tip.text() or ""))  # type: ignore[attr-defined]
    except Exception:
        return
    if not raw.strip():
        return

    try:
        fm = tip.fontMetrics()
        content_w = max(120, _TOOLTIP_MAX_W - 16)
        wrapped = _wrap_tip_to_width(raw, max_px=content_w, fm=fm)
        tip.setTextFormat(Qt.TextFormat.PlainText)  # type: ignore[attr-defined]
        tip.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )  # type: ignore[attr-defined]
        tip.setContentsMargins(4, 2, 4, 2)
        tip.setText(wrapped)  # type: ignore[attr-defined]
        _fit_tip_window(tip)
    except Exception:
        return

    tip_ref = tip

    def _refit() -> None:
        # Tip may be destroyed before the deferred timer fires (quick mouse leave).
        # Accessing a deleted QTipLabel raises and was aborting the app via excepthook.
        try:
            from shiboken6 import isValid

            if not isValid(tip_ref):
                return
        except Exception:
            pass
        try:
            if not tip_ref.isVisible():
                return
            _fit_tip_window(tip_ref)
        except RuntimeError:
            return
        except Exception:
            return

    # Qt may re-layout after Show; re-fit so background matches text
    QTimer.singleShot(0, _refit)
    QTimer.singleShot(16, _refit)


def _win_clear_class_drop_shadow(widget: QWidget) -> None:
    """Clear CS_DROPSHADOW on the native window class (Windows only)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        gcl_style = -26  # GCL_STYLE
        get_long = getattr(user32, "GetClassLongPtrW", None) or user32.GetClassLongW
        set_long = getattr(user32, "SetClassLongPtrW", None) or user32.SetClassLongW
        cs_dropshadow = 0x00020000
        style = int(get_long(hwnd, gcl_style))
        if style & cs_dropshadow:
            set_long(hwnd, gcl_style, style & ~cs_dropshadow)
            # SWP_NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED|NOACTIVATE
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0017 | 0x0020)
    except Exception:
        pass


class _FlatToolTipFilter(QObject):
    """Flat tooltips: no OS shadow; hard-wrap + tight window size."""

    def eventFilter(self, obj, event):  # noqa: N802
        et = event.type()
        if et not in (QEvent.Type.Polish, QEvent.Type.Show):
            return False
        if not isinstance(obj, QWidget):
            return False
        if not _is_tip_label(obj):
            return False
        if et == QEvent.Type.Polish:
            if not (obj.windowFlags() & Qt.WindowType.NoDropShadowWindowHint):
                obj.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
            try:
                if hasattr(obj, "setMargin"):
                    obj.setMargin(0)  # type: ignore[attr-defined]
            except Exception:
                pass
            _apply_tooltip_wrap(obj)
            return False
        _apply_tooltip_wrap(obj)
        _win_clear_class_drop_shadow(obj)
        return False


def install_flat_tooltips(app: QApplication) -> None:
    """Disable OS drop-shadow; hard-wrap long tips at ~500px."""
    global _flat_tooltip_filter
    if _flat_tooltip_filter is not None:
        return
    _flat_tooltip_filter = _FlatToolTipFilter(app)
    app.installEventFilter(_flat_tooltip_filter)


class FastToolTipStyle(QProxyStyle):
    """更短工具提示延迟；Fusion/QSS 下可靠的 ComboBox/SpinBox 绘制。"""

    def styleHint(
        self,
        hint: QStyle.StyleHint,
        option: QStyleOption | None = None,
        widget: QWidget | None = None,
        returnData=None,
    ) -> int:
        if hint == QStyle.StyleHint.SH_ToolTip_WakeUpDelay:
            return 180  # 默认约 700ms
        if hint == QStyle.StyleHint.SH_ToolTip_FallAsleepDelay:
            return 300
        return super().styleHint(hint, option, widget, returnData)

    def pixelMetric(
        self,
        metric: QStyle.PixelMetric,
        option: QStyleOption | None = None,
        widget: QWidget | None = None,
    ) -> int:
        # Fusion default tooltip frame padding is generous; keep it tight
        if metric == QStyle.PixelMetric.PM_ToolTipLabelFrameWidth:
            return 1
        if metric == QStyle.PixelMetric.PM_MenuButtonIndicator and isinstance(
            widget, QComboBox
        ):
            return _COMBO_ARROW_W
        return super().pixelMetric(metric, option, widget)

    def subControlRect(
        self,
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex | None,
        subControl: QStyle.SubControl,
        widget: QWidget | None = None,
    ) -> QRect:
        # ComboBox：强制收窄箭头区，并让文字区贴到箭头旁
        if (
            control == QStyle.ComplexControl.CC_ComboBox
            and option is not None
            and isinstance(widget, QComboBox)
        ):
            frame = super().subControlRect(
                control, option, QStyle.SubControl.SC_ComboBoxFrame, widget
            )
            if frame.isValid():
                arrow = QRect(
                    frame.right() - _COMBO_ARROW_W + 1,
                    frame.y(),
                    _COMBO_ARROW_W,
                    frame.height(),
                )
                if subControl == QStyle.SubControl.SC_ComboBoxArrow:
                    return arrow
                if subControl == QStyle.SubControl.SC_ComboBoxEditField:
                    edit = super().subControlRect(
                        control,
                        option,
                        QStyle.SubControl.SC_ComboBoxEditField,
                        widget,
                    )
                    if edit.isValid():
                        return QRect(
                            edit.x(),
                            edit.y(),
                            max(12, arrow.x() - edit.x() - 1),
                            edit.height(),
                        )

        # SpinBox：上下钮无缝 + 输入区贴到按钮列
        if (
            control == QStyle.ComplexControl.CC_SpinBox
            and option is not None
            and isinstance(widget, QAbstractSpinBox)
        ):
            frame = super().subControlRect(
                control, option, QStyle.SubControl.SC_SpinBoxFrame, widget
            )
            up0 = super().subControlRect(
                control, option, QStyle.SubControl.SC_SpinBoxUp, widget
            )
            if frame.isValid() and up0.isValid():
                btn_w = max(16, up0.width())
                col = QRect(
                    frame.right() - btn_w - 1,
                    frame.y() + 1,
                    btn_w,
                    max(2, frame.height() - 2),
                )
                mid = col.y() + col.height() // 2
                if subControl == QStyle.SubControl.SC_SpinBoxUp:
                    return QRect(col.x(), col.y(), col.width(), mid - col.y())
                if subControl == QStyle.SubControl.SC_SpinBoxDown:
                    return QRect(col.x(), mid, col.width(), col.bottom() - mid + 1)
                if subControl == QStyle.SubControl.SC_SpinBoxEditField:
                    edit = super().subControlRect(
                        control, option, QStyle.SubControl.SC_SpinBoxEditField, widget
                    )
                    if edit.isValid():
                        right = col.x() - 2
                        return QRect(
                            edit.x(),
                            edit.y(),
                            max(12, right - edit.x() + 1),
                            edit.height(),
                        )
        return super().subControlRect(control, option, subControl, widget)

    def drawPrimitive(
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption | None,
        painter: QPainter | None,
        widget: QWidget | None = None,
    ) -> None:
        if option is not None and painter is not None:
            if element in (
                QStyle.PrimitiveElement.PE_IndicatorSpinDown,
                QStyle.PrimitiveElement.PE_IndicatorArrowDown,
            ):
                self._draw_chevron(option, painter, up=False)
                return
            if element in (
                QStyle.PrimitiveElement.PE_IndicatorSpinUp,
                QStyle.PrimitiveElement.PE_IndicatorArrowUp,
            ):
                self._draw_chevron(option, painter, up=True)
                return
        super().drawPrimitive(element, option, painter, widget)

    @staticmethod
    def _draw_chevron(option: QStyleOption, painter: QPainter, *, up: bool) -> None:
        app = QApplication.instance()
        theme = str(app.property("marineTheme") or "dark") if app else "dark"
        color = QColor("#9bb0c4" if theme == "dark" else "#6a8093")
        if not (option.state & QStyle.StateFlag.State_Enabled):
            color = QColor("#5a6a78" if theme == "dark" else "#a0aebc")
        r = option.rect
        cx = r.center().x()
        cy = r.center().y() + 0.5
        half_w, half_h = 4.0, 2.5
        if up:
            poly = QPolygonF(
                [
                    QPointF(cx - half_w, cy + half_h),
                    QPointF(cx + half_w, cy + half_h),
                    QPointF(cx, cy - half_h),
                ]
            )
        else:
            poly = QPolygonF(
                [
                    QPointF(cx - half_w, cy - half_h),
                    QPointF(cx + half_w, cy + half_h),
                    QPointF(cx, cy + half_h),
                ]
            )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(poly)
        painter.restore()

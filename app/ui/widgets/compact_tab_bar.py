from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionTab, QTabBar


class CompactTabBar(QTabBar):
    """图标与文字垂直居中、间距紧凑的标签栏。"""

    ICON = 16
    GAP = 4
    PAD_X = 10
    PAD_Y = 5

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setIconSize(QSize(self.ICON, self.ICON))
        self.setExpanding(False)
        self.setDrawBase(False)

    def tabSizeHint(self, index: int) -> QSize:
        icon = self.tabIcon(index)
        text = self.tabText(index)
        fm = self.fontMetrics()
        tw = fm.horizontalAdvance(text) if text else 0
        th = fm.height()
        iw = self.ICON if not icon.isNull() else 0
        w = self.PAD_X * 2 + iw + (self.GAP if iw and tw else 0) + tw
        h = max(th, self.ICON) + self.PAD_Y * 2
        return QSize(max(w, 52), max(h, 28))

    def _text_color(self, selected: bool) -> QColor:
        app = QApplication.instance()
        theme = str(app.property("marineTheme") or "dark") if app else "dark"
        if theme == "light":
            return QColor("#123041" if selected else "#5a6f82")
        return QColor("#e8f4ff" if selected else "#9bb0c4")

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        for i in range(self.count()):
            opt = QStyleOptionTab()
            self.initStyleOption(opt, i)
            self.style().drawControl(QStyle.ControlElement.CE_TabBarTabShape, opt, painter, self)

            rect = self.tabRect(i)
            icon = self.tabIcon(i)
            text = self.tabText(i)
            fm = self.fontMetrics()
            selected = bool(opt.state & QStyle.StateFlag.State_Selected)

            iw = self.ICON if not icon.isNull() else 0
            tw = fm.horizontalAdvance(text) if text else 0
            total = iw + (self.GAP if iw and tw else 0) + tw
            x = rect.x() + max(self.PAD_X // 2, (rect.width() - total) // 2)
            cy = rect.center().y()

            if iw:
                # 图标略下移，与文字基线视觉对齐
                ir = QRect(x, cy - self.ICON // 2 + 1, self.ICON, self.ICON)
                mode = (
                    QIcon.Mode.Normal
                    if opt.state & QStyle.StateFlag.State_Enabled
                    else QIcon.Mode.Disabled
                )
                state = QIcon.State.On if selected else QIcon.State.Off
                icon.paint(painter, ir, Qt.AlignmentFlag.AlignCenter, mode, state)
                x += self.ICON + self.GAP

            if text:
                tr = QRect(x, rect.y(), tw + 4, rect.height())
                painter.setPen(self._text_color(selected))
                if selected:
                    font = painter.font()
                    font.setBold(True)
                    painter.setFont(font)
                painter.drawText(tr, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
                if selected:
                    font = painter.font()
                    font.setBold(False)
                    painter.setFont(font)

        painter.end()

from __future__ import annotations

from typing import Optional

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout

from app.ui import icons as ic

# 页标题图标（各标签下），比工具栏略大
_HEADER_ICON_PX = 40


# 构建带强调条与可选 MDI 图标的页标题块
def make_page_header(
    title: str,
    subtitle: str = "",
    icon_name: str = "",
    theme: Optional[str] = None,
) -> QFrame:
    wrap = QFrame()
    wrap.setObjectName("pageHeader")
    wrap.setProperty("iconName", icon_name)
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 0, 0, 2)
    row.setSpacing(12)

    rail = QFrame()
    rail.setObjectName("accentRail")
    rail.setFixedWidth(4)
    rail.setMinimumHeight(44)
    row.addWidget(rail)

    if icon_name:
        icon_lbl = QLabel()
        icon_lbl.setObjectName("pageHeaderIcon")
        icon_lbl.setFixedSize(_HEADER_ICON_PX, _HEADER_ICON_PX)
        pix = ic.icon(icon_name, "accent", theme).pixmap(_HEADER_ICON_PX, _HEADER_ICON_PX)
        icon_lbl.setPixmap(pix)
        row.addWidget(icon_lbl)
        wrap._icon_label = icon_lbl  # type: ignore[attr-defined]
        wrap._icon_name = icon_name  # type: ignore[attr-defined]

    col = QVBoxLayout()
    col.setSpacing(2)
    col.setContentsMargins(0, 0, 0, 0)
    t = QLabel(title)
    t.setObjectName("heroTitle")
    col.addWidget(t)
    wrap._title_label = t  # type: ignore[attr-defined]
    wrap._subtitle_label = None  # type: ignore[attr-defined]
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("sectionSub")
        s.setWordWrap(True)
        col.addWidget(s)
        wrap._subtitle_label = s  # type: ignore[attr-defined]
    row.addLayout(col, 1)
    wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return wrap


def update_page_header(header: QFrame, title: str, subtitle: str = "") -> None:
    """Update the title/subtitle labels of a page header created by make_page_header."""
    t = getattr(header, "_title_label", None)
    if t is not None:
        t.setText(title)
    s = getattr(header, "_subtitle_label", None)
    if s is not None and subtitle:
        s.setText(subtitle)


# 主题切换后刷新页头图标
def refresh_page_header_icon(header: QFrame, theme: str) -> None:
    name = getattr(header, "_icon_name", "") or ""
    lbl = getattr(header, "_icon_label", None)
    if not name or lbl is None:
        return
    lbl.setPixmap(ic.icon(name, "accent", theme).pixmap(_HEADER_ICON_PX, _HEADER_ICON_PX))
    lbl.setFixedSize(_HEADER_ICON_PX, _HEADER_ICON_PX)

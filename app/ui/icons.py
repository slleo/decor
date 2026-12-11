from __future__ import annotations

from typing import Optional

from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QApplication

try:
    import qtawesome as qta
except ImportError:  # pragma: no cover
    qta = None  # type: ignore


# Material Design Icons（与 Iconify "mdi:*" 同族；qtawesome 离线，无需网络）


def theme_colors(theme: Optional[str] = None) -> dict[str, str]:
    if theme is None:
        app = QApplication.instance()
        theme = str(app.property("marineTheme") or "dark") if app else "dark"
    if theme == "light":
        return {
            "fg": "#243849",
            "muted": "#6a8093",
            "accent": "#1f8a7c",
            "danger": "#c94b57",
            "primary": "#ffffff",
            "info": "#2b6cb0",
            "warn": "#c07918",
        }
    return {
        "fg": "#d5e4f2",
        "muted": "#9bb0c4",
        "accent": "#5ec4b6",
        "danger": "#f07178",
        "primary": "#ffffff",
        "info": "#4ea8de",
        "warn": "#e09f3e",
    }


# 从 MDI 返回 QIcon；例：icon('view-dashboard-outline'), icon('usb', 'accent')
def icon(name: str, color_key: str = "fg", theme: Optional[str] = None, scale: float = 1.0) -> QIcon:
    if qta is None:
        return QIcon()
    colors = theme_colors(theme)
    color = colors.get(color_key, colors["fg"])
    options: list[dict] = [{"color": QColor(color), "scale_factor": scale}]
    try:
        return qta.icon(f"mdi.{name}", options=options)
    except Exception:
        try:
            return qta.icon(f"mdi6.{name}", options=options)
        except Exception:
            return QIcon()


# 菜单/下拉图标：常态 fg，悬停/选中为浅色
def menu_icon(
    name: str,
    theme: Optional[str] = None,
    *,
    color_key: str = "fg",
    scale: float = 0.92,
) -> QIcon:
    if qta is None:
        return QIcon()
    colors = theme_colors(theme)
    normal = colors.get(color_key, colors["fg"])
    light = "#ffffff"
    try:
        return qta.icon(
            f"mdi.{name}",
            color=normal,
            color_active=light,
            color_selected=light,
            scale_factor=scale,
        )
    except Exception:
        try:
            return qta.icon(
                f"mdi6.{name}",
                color=normal,
                color_active=light,
                color_selected=light,
                scale_factor=scale,
            )
        except Exception:
            return icon(name, color_key, theme, scale)


def fa_icon(fa_name: str, color_key: str = "fg", theme: Optional[str] = None, scale: float = 1.0) -> QIcon:
    """Return a QIcon from a fully-qualified qtawesome name, e.g. 'fa5b.wpexplorer'."""
    if qta is None:
        return QIcon()
    colors = theme_colors(theme)
    color = colors.get(color_key, colors["fg"])
    options: list[dict] = [{"color": QColor(color), "scale_factor": scale}]
    try:
        return qta.icon(fa_name, options=options)
    except Exception:
        return QIcon()


def set_button_icon(btn, name: str, color_key: str = "fg", theme: Optional[str] = None) -> None:
    btn.setIcon(icon(name, color_key, theme))


TAB_ICONS = {
    "overview": "view-dashboard-outline",
    "analyzer": "flash-outline",
    "motor": "engine-outline",
    "relay": "electric-switch",
    "ctd": "waves",
    "mission": "timeline-clock-outline",
    "script": "script-text-outline",
    "data": "database-outline",
    "log": "text-box-outline",
}

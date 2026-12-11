from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication


def _build_palette(theme: str) -> QPalette:
    """System dialogs / tooltips / combo popups follow this palette under Fusion."""
    pal = QPalette()
    if theme == "light":
        window = QColor("#f7fafc")
        base = QColor("#ffffff")
        alt = QColor("#eef3f7")
        text = QColor("#1a2b3a")
        muted = QColor("#5a6f82")
        button = QColor("#e8f0f6")
        highlight = QColor("#1f8a7c")
        bright = QColor("#ffffff")
        tip_bg = QColor("#ffffff")
        tip_fg = QColor("#1a2b3a")
    else:
        window = QColor("#0e1a27")
        base = QColor("#0a1520")
        alt = QColor("#132433")
        text = QColor("#e6eef6")
        muted = QColor("#9bb0c4")
        button = QColor("#1a3a4d")
        highlight = QColor("#2a9d8f")
        bright = QColor("#ffffff")
        tip_bg = QColor("#1a2f42")
        tip_fg = QColor("#e6eef6")

    pal.setColor(QPalette.ColorRole.Window, window)
    pal.setColor(QPalette.ColorRole.WindowText, text)
    pal.setColor(QPalette.ColorRole.Base, base)
    pal.setColor(QPalette.ColorRole.AlternateBase, alt)
    pal.setColor(QPalette.ColorRole.Text, text)
    pal.setColor(QPalette.ColorRole.Button, button)
    pal.setColor(QPalette.ColorRole.ButtonText, text)
    pal.setColor(QPalette.ColorRole.BrightText, bright)
    pal.setColor(QPalette.ColorRole.ToolTipBase, tip_bg)
    pal.setColor(QPalette.ColorRole.ToolTipText, tip_fg)
    pal.setColor(QPalette.ColorRole.PlaceholderText, muted)
    pal.setColor(QPalette.ColorRole.Highlight, highlight)
    pal.setColor(QPalette.ColorRole.HighlightedText, bright)
    pal.setColor(QPalette.ColorRole.Link, highlight)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, muted)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, muted)
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, muted)
    return pal


def _write_triangle_png(
    out: Path,
    color: QColor,
    *,
    points: list[tuple[float, float]],
    size: int = 12,
) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
    painter.end()
    if not pix.save(str(out), "PNG"):
        raise OSError(f"save failed: {out}")
    return out


def _asset_dirs(base_dir: Path) -> list[Path]:
    return [
        base_dir / "app" / "ui" / "assets",
        Path.home() / ".decor" / "ui_assets",
        Path.home() / ".casmarine" / "ui_assets",  # legacy location, still honoured
    ]


def _theme_fg(theme: str) -> QColor:
    return QColor("#9bb0c4" if theme == "dark" else "#6a8093")


def _combo_chevron_png(base_dir: Path, theme: str) -> Path:
    """Raster chevron for QSS (SVG/url often fails for QComboBox::down-arrow on Windows)."""
    color = _theme_fg(theme)
    name = f"combo_chevron_{theme}.png"
    last_err: Exception | None = None
    for assets in _asset_dirs(base_dir):
        try:
            return _write_triangle_png(
                assets / name,
                color,
                points=[(2.0, 4.0), (10.0, 4.0), (6.0, 9.0)],
            )
        except Exception as e:
            last_err = e
            continue
    raise OSError(f"无法写入下拉箭头 PNG: {last_err}")


def _spin_arrow_pngs(base_dir: Path, theme: str) -> tuple[Path, Path]:
    """Larger up/down triangles for QSpinBox / QDoubleSpinBox."""
    color = _theme_fg(theme)
    last_err: Exception | None = None
    for assets in _asset_dirs(base_dir):
        try:
            up = _write_triangle_png(
                assets / f"spin_up_{theme}.png",
                color,
                points=[(2.0, 9.0), (10.0, 9.0), (6.0, 3.0)],
                size=12,
            )
            down = _write_triangle_png(
                assets / f"spin_down_{theme}.png",
                color,
                points=[(2.0, 3.0), (10.0, 3.0), (6.0, 9.0)],
                size=12,
            )
            return up, down
        except Exception as e:
            last_err = e
            continue
    raise OSError(f"无法写入数字框箭头 PNG: {last_err}")


class ThemeManager(QObject):
    theme_changed = Signal(str)  # "dark" | "light"

    def __init__(self, base_dir: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.base_dir = base_dir
        self._settings = QSettings("SLLeo", "DeepSeaRamanECSystem")
        stored = str(self._settings.value("ui/theme", "dark"))
        self._theme = "light" if stored == "light" else "dark"

    @property
    def theme(self) -> str:
        return self._theme

    @property
    def is_dark(self) -> bool:
        return self._theme == "dark"

    def toggle(self) -> str:
        return self.apply("light" if self._theme == "dark" else "dark")

    def apply(self, theme: str) -> str:
        self._theme = "light" if theme == "light" else "dark"
        self._settings.setValue("ui/theme", self._theme)
        qss = self.load_qss(self._theme)
        app = QApplication.instance()
        if app is not None:
            app.setPalette(_build_palette(self._theme))
            app.setStyleSheet(qss)
            app.setProperty("marineTheme", self._theme)
        self.theme_changed.emit(self._theme)
        return self._theme

    def load_qss(self, theme: str | None = None) -> str:
        name = theme or self._theme
        path = self.base_dir / "app" / "ui" / f"theme_{name}.qss"
        if path.exists():
            text = path.read_text(encoding="utf-8")
        else:
            legacy = self.base_dir / "app" / "ui" / "theme.qss"
            text = legacy.read_text(encoding="utf-8") if legacy.exists() else ""
        try:
            replacements = {
                "url(combo_chevron.png)": _combo_chevron_png(self.base_dir, name),
            }
            up, down = _spin_arrow_pngs(self.base_dir, name)
            replacements["url(spin_up.png)"] = up
            replacements["url(spin_down.png)"] = down
            for placeholder, png in replacements.items():
                url = str(png.resolve()).replace("\\", "/")
                text = text.replace(placeholder, f'url("{url}")')
        except Exception:
            pass
        return text

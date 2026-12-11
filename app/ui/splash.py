"""Startup splash: logo + product name on a soft ocean gradient."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QSplashScreen

from app.i18n import tr

_TOP = QColor("#3d8f9e")
_MID = QColor("#52a8b4")
_BOTTOM = QColor("#2f8a9a")
_TITLE = QColor("#ffffff")
_SUB = QColor("#e8f7f9")
_ACCENT = QColor(255, 255, 255, 90)
_CORNER_RADIUS = 16

MIN_SHOW_MS = 2500
MAX_SHOW_MS = 4500


def build_splash_pixmap(
    logo_path: Path | None,
    *,
    width: int = 560,
    height: int = 300,# 340
    radius: int = _CORNER_RADIUS,
) -> QPixmap:
    """Build splash screen pixmap with localized text."""
    pix = QPixmap(width, height)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    rect = QRectF(0.5, 0.5, width - 1.0, height - 1.0)
    path = QPainterPath()
    path.addRoundedRect(rect, float(radius), float(radius))

    grad = QLinearGradient(0, 0, width * 0.3, height)
    grad.setColorAt(0.0, _TOP)
    grad.setColorAt(0.5, _MID)
    grad.setColorAt(1.0, _BOTTOM)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawPath(path)

    p.setClipPath(path)

    wash = QLinearGradient(0, 0, width, height * 0.85)
    wash.setColorAt(0.0, QColor(255, 255, 255, 38))
    wash.setColorAt(0.4, QColor(180, 230, 235, 18))
    wash.setColorAt(1.0, QColor(10, 60, 70, 35))
    p.fillRect(0, 0, width, height, wash)

    p.setPen(QPen(_ACCENT, 1.5))
    p.drawLine(48, height - 28, width - 48, height - 28)

    logo_bottom = height * 0.22
    if logo_path is not None and logo_path.is_file():
        logo = QPixmap(str(logo_path))
        if not logo.isNull():
            target = 128
            scaled = logo.scaled(
                target,
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (width - scaled.width()) // 2
            y = int(height * 0.14)
            p.drawPixmap(x, y, scaled)
            logo_bottom = y + scaled.height()

    app_title = tr("app.full_name")

    title_font = QFont("Segoe UI", 15)
    title_font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC"])
    title_font.setWeight(QFont.Weight.DemiBold)
    p.setFont(title_font)
    p.setPen(_TITLE)
    title_y = int(logo_bottom + 36)
    title_rect = QRectF(24, title_y - 22, width - 48, 72)
    p.drawText(
        title_rect,
        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
        app_title,
    )

    p.end()
    return pix


def create_splash(logo_path: Path | None, app_icon=None) -> QSplashScreen:
    """Create and return a splash screen widget."""
    splash = QSplashScreen(
        build_splash_pixmap(logo_path),
        Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.FramelessWindowHint,
    )
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    splash.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    splash.setMaximumWidth(16777215)
    splash.setMaximumHeight(16777215)
    if app_icon is not None and not app_icon.isNull():
        splash.setWindowIcon(app_icon)
    return splash


def finish_splash_after(
    splash: QSplashScreen,
    main_window,
    *,
    started_monotonic: float,
    min_ms: int = MIN_SHOW_MS,
    max_ms: int = MAX_SHOW_MS,
    on_done=None,
) -> None:
    """Schedule splash screen to close after minimum display time."""
    app = QApplication.instance()
    elapsed_ms = int((time.monotonic() - started_monotonic) * 1000)
    remaining = max(0, min_ms - elapsed_ms)
    if elapsed_ms + remaining > max_ms:
        remaining = max(0, max_ms - elapsed_ms)

    def _close() -> None:
        if on_done is not None:
            on_done()
            return
        try:
            splash.finish(main_window)
        except RuntimeError:
            pass

    if remaining <= 0:
        if app is not None:
            app.processEvents()
        _close()
        return

    QTimer.singleShot(remaining, _close)

from __future__ import annotations

from typing import Optional

from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QAbstractButton

try:
    import qtawesome as qta
except ImportError:  # pragma: no cover
    qta = None  # type: ignore


def polish_object_name(widget, object_name: str) -> None:
    """Set objectName and force QSS re-apply (e.g. primaryBtn on/off)."""
    widget.setObjectName(object_name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


class BusyButton:
    """
    Toggle a push/tool button between idle (icon + label) and busy (spinning loader + 「稍候…」).
    Uses qtawesome Spin animation when available.
    """

    def __init__(
        self,
        button: QAbstractButton,
        *,
        idle_text: str,
        idle_icon: str,
        idle_color: str = "fg",
        busy_text: str = "稍候…",
        busy_icon: str = "loading",
        busy_color: str = "accent",
    ) -> None:
        self.button = button
        self.idle_text = idle_text
        self.idle_icon = idle_icon
        self.idle_color = idle_color
        self.busy_text = busy_text
        self.busy_icon = busy_icon
        self.busy_color = busy_color
        self._theme = "dark"
        self._busy = False
        self._spin: Optional[object] = None
        self._apply_idle()

    @property
    def busy(self) -> bool:
        return self._busy

    def set_theme(self, theme: str) -> None:
        self._theme = theme or "dark"
        if self._busy:
            self._apply_busy()
        else:
            self._apply_idle()

    def set_idle_style(
        self,
        *,
        icon: str | None = None,
        color: str | None = None,
        text: str | None = None,
    ) -> None:
        """Update idle icon/color/text (e.g. after connection success tint)."""
        if icon is not None:
            self.idle_icon = icon
        if color is not None:
            self.idle_color = color
        if text is not None:
            self.idle_text = text
        if not self._busy:
            self._apply_idle()

    def set_busy(self, busy: bool, *, keep_enabled: bool = False) -> None:
        if bool(busy) == self._busy:
            if busy and not keep_enabled:
                # Keep disabled while busy
                self.button.setEnabled(False)
            return
        self._busy = bool(busy)
        if self._busy:
            self._apply_busy()
            self.button.setEnabled(True if keep_enabled else False)
        else:
            self._stop_spin()
            self._apply_idle()
            self.button.setEnabled(True)

    def _color(self, key: str) -> str:
        from app.ui import icons as ic

        return ic.theme_colors(self._theme).get(key, "#5ec4b6")

    def _apply_idle(self) -> None:
        from app.ui import icons as ic

        # Icon-only tool buttons keep empty caption
        if self.idle_text or self.button.text() or not self.busy_text:
            self.button.setText(self.idle_text)
        self.button.setIcon(ic.icon(self.idle_icon, self.idle_color, self._theme))

    def _apply_busy(self) -> None:
        if self.busy_text:
            self.button.setText(self.busy_text)
        if qta is None:
            self.button.setIcon(QIcon())
            return
        try:
            self._stop_spin()
            spin = qta.Spin(self.button, interval=80, step=12)
            self._spin = spin
            color = QColor(self._color(self.busy_color))
            self.button.setIcon(
                qta.icon(
                    f"mdi.{self.busy_icon}",
                    options=[{"color": color, "animation": spin, "scale": 0.72}],
                )
            )
        except Exception:
            try:
                spin = qta.Spin(self.button, interval=80, step=12)
                self._spin = spin
                color = QColor(self._color(self.busy_color))
                self.button.setIcon(
                    qta.icon(
                        "fa5s.spinner",
                        options=[{"color": color, "animation": spin, "scale": 0.72}],
                    )
                )
            except Exception:
                from app.ui import icons as ic

                self.button.setIcon(ic.icon("sync", self.busy_color, self._theme))

    def _stop_spin(self) -> None:
        spin = self._spin
        self._spin = None
        if spin is not None and hasattr(spin, "stop"):
            try:
                spin.stop()
            except Exception:
                pass

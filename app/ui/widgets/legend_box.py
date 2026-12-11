"""GroupBox with optional title-row widgets (mission-page legend style)."""

from __future__ import annotations

from PySide6.QtWidgets import QGroupBox, QWidget


class LegendGroupBox(QGroupBox):
    """GroupBox with compact controls on the title row (left and/or right)."""

    def __init__(self, title: str = "", parent=None) -> None:
        super().__init__(title, parent)
        self._title_widget: QWidget | None = None
        self._corner: QWidget | None = None

    def set_title_widget(self, widget: QWidget) -> None:
        """Place a control on the left of the title row (e.g. file combo)."""
        self._title_widget = widget
        widget.setParent(self)
        widget.raise_()
        self._reposition_chrome()

    def set_corner_widget(self, widget: QWidget) -> None:
        """Place a control on the right of the title row."""
        self._corner = widget
        widget.setParent(self)
        widget.raise_()
        self._reposition_chrome()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._reposition_chrome()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._reposition_chrome()

    def _reposition_chrome(self) -> None:
        margin = 8
        top = 2
        if self._title_widget is not None:
            self._title_widget.adjustSize()
            left = 12
            tw = self._title_widget
            max_w = self.width() - margin * 2
            if self._corner is not None:
                self._corner.adjustSize()
                max_w = self.width() - self._corner.width() - margin * 3
            tw.setFixedWidth(max(120, max_w))
            tw.move(left, top)
            tw.raise_()
        if self._corner is not None:
            self._corner.adjustSize()
            x = self.width() - self._corner.width() - margin
            self._corner.move(max(margin, x), top)
            self._corner.raise_()

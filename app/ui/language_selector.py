"""Language selector button for toolbar."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QWidget

from app.i18n import Translator, tr
from app.i18n.language import Language

if TYPE_CHECKING:
    from PySide6.QtGui import QActionGroup


class LanguageSelector(QAction):
    """Action for switching UI language with a dropdown menu."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.translator = Translator.instance()
        self.setText(self._get_button_text())
        self.setToolTip(tr("tooltip.language"))
        
        menu = QMenu(parent)
        self._lang_group: QActionGroup = menu.addActionGroup("Languages")
        self._lang_group.setExclusive(True)
        
        for lang in Language:
            action = self._lang_group.addAction(lang.english_name)
            action.setCheckable(True)
            action.setData(lang.code)
            if lang.code == self.translator.current_language:
                action.setChecked(True)
            action.triggered.connect(lambda checked=False, code=lang.code: self._on_language_selected(code))
        
        self.setMenu(menu)
        self.translator.language_changed.connect(self._on_language_changed)
    
    def _get_button_text(self) -> str:
        """Get button display text based on current language."""
        if self.translator.current_language == "en_US":
            return "中文"
        return "English"
    
    def _on_language_selected(self, code: str) -> None:
        """Handle language selection."""
        self.translator.set_language(code)
    
    def _on_language_changed(self, code: str) -> None:
        """Update button text when language changes."""
        self.setText(self._get_button_text())
        self.setToolTip(tr("tooltip.language"))

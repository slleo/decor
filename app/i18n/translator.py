"""Translation engine with dynamic language switching."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QObject, Signal

from app.i18n.language import Language

log = logging.getLogger("decor.i18n")


class Translator(QObject):
    """Global translation manager with signal-based UI updates."""

    language_changed = Signal(str)

    _instance: Optional["Translator"] = None

    def __init__(self) -> None:
        super().__init__()
        self._current = Language.ENGLISH
        self._translations: dict[str, dict[str, str]] = {}
        self._fallback: dict[str, str] = {}

    @classmethod
    def instance(cls) -> "Translator":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def load_resources(self, resources_dir: Path) -> None:
        """Load all translation JSON files from directory."""
        for lang in Language:
            json_path = resources_dir / f"{lang.code}.json"
            if not json_path.exists():
                log.warning("Translation file not found: %s", json_path)
                continue
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._translations[lang.code] = data
                log.info("Loaded %d strings for %s", len(data), lang.code)
            except Exception as e:
                log.error("Failed to load %s: %s", json_path, e)

        if Language.ENGLISH.code in self._translations:
            self._fallback = self._translations[Language.ENGLISH.code]

    @property
    def current_language(self) -> str:
        return self._current.code

    @property
    def current_language_enum(self) -> Language:
        return self._current

    def set_language(self, code: str) -> None:
        """Switch UI language and emit signal for widgets to update."""
        lang = Language.from_code(code)
        if lang == self._current:
            return
        self._current = lang
        log.info("Language switched to: %s", code)
        self.language_changed.emit(code)

    def get_text(self, key: str, **kwargs: Any) -> str:
        """Retrieve translated text with optional placeholder substitution."""
        lang_dict = self._translations.get(self._current.code, {})
        text = lang_dict.get(key)
        if text is None:
            text = self._fallback.get(key, key)
        if kwargs:
            try:
                text = text.format(**kwargs)
            except (KeyError, ValueError) as e:
                log.warning("Placeholder error in '%s': %s", key, e)
        return text


def tr(key: str, **kwargs: Any) -> str:
    """Shorthand for Translator.instance().get_text()."""
    return Translator.instance().get_text(key, **kwargs)

"""Language definitions and utilities."""

from __future__ import annotations

from enum import Enum


class Language(Enum):
    """Supported UI languages."""

    ENGLISH = ("en_US", "English", "English")
    CHINESE = ("zh_CN", "中文", "Chinese")

    def __init__(self, code: str, native_name: str, english_name: str) -> None:
        self.code = code
        self.native_name = native_name
        self.english_name = english_name

    @classmethod
    def from_code(cls, code: str) -> Language:
        for lang in cls:
            if lang.code == code:
                return lang
        return cls.ENGLISH

    @classmethod
    def all_codes(cls) -> list[str]:
        return [lang.code for lang in cls]

    def toggle(self) -> Language:
        """Return the opposite language (for quick switching)."""
        if self == Language.ENGLISH:
            return Language.CHINESE
        return Language.ENGLISH

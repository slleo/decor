"""Windows 11 title-bar / caption tint (solid; OS does not support gradients)."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QWidget

# DWM window attributes (Windows 11+)
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36

# Left-edge colors of the in-app statusStrip ocean gradient (RGB → COLORREF BGR)
_CAPTION = {
    "dark": (0x16, 0x38, 0x48),  # #163848
    "light": (0x3D, 0x8F, 0x9E),  # #3d8f9e — deeper than statusStrip
}
_TEXT = {
    "dark": (0xE8, 0xF7, 0xF9),
    "light": (0xFF, 0xFF, 0xFF),
}


def _colorref(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    return int(r) | (int(g) << 8) | (int(b) << 16)


def apply_caption_chrome(widget: QWidget, theme: str) -> None:
    """Tint the native caption bar to match the status-strip brand colors."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        if not hwnd:
            return
        dwmapi = ctypes.windll.dwmapi
        key = "light" if theme == "light" else "dark"
        dark = ctypes.c_int(0 if key == "light" else 1)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark),
            ctypes.sizeof(dark),
        )
        caption = ctypes.c_uint(_colorref(_CAPTION[key]))
        text = ctypes.c_uint(_colorref(_TEXT[key]))
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_CAPTION_COLOR,
            ctypes.byref(caption),
            ctypes.sizeof(caption),
        )
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_TEXT_COLOR,
            ctypes.byref(text),
            ctypes.sizeof(text),
        )
    except Exception:
        pass

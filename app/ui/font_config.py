"""Font size and DPI scaling configuration for DECOR."""

from PySide6.QtGui import QFont
from PySide6.QtCore import Qt

# Ordered font family list: Western first (Segoe UI), then CJK fallback,
# then generic. Qt resolves left-to-right per glyph.
UI_FONT_FAMILIES = ["Segoe UI", "Microsoft YaHei", "PingFang SC", "sans-serif"]

# Font size standards (in points)
# Following C/S software design guidelines

FONT_SIZES = {
    # Regular body text / controls
    "body": 11,           # 12px equivalent - buttons, inputs, labels, tables
    "body_large": 12,     # 14px equivalent - main content
    
    # Secondary / auxiliary text
    "secondary": 10,      # 11px equivalent - status bar, hints, timestamps
    "secondary_small": 9, # subtle text
    
    # Group titles / section headers
    "group": 12,          # 14px equivalent - panel titles, tab labels
    "group_large": 13,    # 16px equivalent - card titles (usually bold)
    
    # Main titles / dialogs
    "title": 14,          # 16px equivalent - dialog titles
    "title_large": 16,    # 18px equivalent - main page titles
}

class FontManager:
    """Centralized font management with DPI scaling support."""
    
    @staticmethod
    def get_font(size_key: str, bold: bool = False, italic: bool = False) -> QFont:
        """Get a QFont with appropriate size and styling.
        
        Args:
            size_key: Key from FONT_SIZES dict
            bold: Whether to make the font bold
            italic: Whether to make the font italic
            
        Returns:
            QFont configured with the appropriate size and style
        """
        size = FONT_SIZES.get(size_key, FONT_SIZES["body"])
        
        font = QFont(UI_FONT_FAMILIES[0])
        font.setFamilies(UI_FONT_FAMILIES)
        font.setPointSize(size)
        
        if bold:
            font.setWeight(QFont.Weight.Bold)
        if italic:
            font.setItalic(True)
            
        return font
    
    @staticmethod
    def apply_font_to_widget(widget, size_key: str, bold: bool = False):
        """Apply a font to a widget based on size key.
        
        Args:
            widget: QWidget to apply font to
            size_key: Key from FONT_SIZES dict
            bold: Whether to make the font bold
        """
        widget.setFont(FontManager.get_font(size_key, bold=bold))


# CSS-based font size definitions for stylesheets
STYLESHEET_FONTS = """
/* Regular text - 11pt */
QLabel, QPushButton, QLineEdit, QComboBox, QTableWidget {
    font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 11pt;
}

/* Secondary text - 10pt */
QStatusBar, QStatusBar QLabel {
    font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 10pt;
}

/* Group box / panel titles - 12pt bold */
QGroupBox, QGroupBox::title {
    font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 12pt;
    font-weight: bold;
}

/* Tab bar - 12pt */
QTabBar::tab {
    font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 12pt;
    padding: 4px 8px;
}

/* Dialog titles - 14pt bold */
QDialog QLabel#titleLabel {
    font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 14pt;
    font-weight: bold;
}

/* Main page titles - 16pt bold */
QMainWindow QLabel#mainTitleLabel {
    font-family: "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
    font-size: 16pt;
    font-weight: bold;
}
"""

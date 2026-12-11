from __future__ import annotations
from app.i18n import tr

from collections import deque
from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.data_recorder import data_root
from app.core.logging_setup import log_dir
from app.ui import icons as ic
from app.ui.widgets.page_header import make_page_header

# 界面默认只渲染最近 N 条；内存里再多留一点供「加载更多 / 全部」
_DEFAULT_DISPLAY = 20
_BUFFER_MAX = 5000
_DISPLAY_CHOICES: list[tuple[str, int | None]] = [
    (tr("log.latest_20"), 20),
    (tr("log.latest_100"), 100),
    (tr("log.latest_500"), 500),
    (tr("log.buffer_all"), None),  # 最多 _BUFFER_MAX
]


class LogPage(QWidget):
    """Live ops/comms log: newest-first, capped display + bounded memory buffer."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._buffer: deque[tuple[str, str, str, str]] = deque(maxlen=_BUFFER_MAX)
        self._display_limit: int | None = _DEFAULT_DISPLAY
        self._follow = True  # 新日志到来时滚到最新（顶部）

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)
        self.page_header = make_page_header(
            tr("log.title"),
            tr("log.subtitle"),
            icon_name="text-box-outline",
        )
        root.addWidget(self.page_header)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel(tr("log.show")))
        self.cmb_limit = QComboBox()
        self.cmb_limit.setMinimumWidth(120)
        for label, _lim in _DISPLAY_CHOICES:
            self.cmb_limit.addItem(label)
        self.cmb_limit.setCurrentIndex(0)
        self.cmb_limit.setToolTip(
            tr("log.render_tip")
            + " " + tr("log.buffer_tip").format(max=_BUFFER_MAX)
        )
        self.lbl_info = QLabel("")
        self.lbl_info.setObjectName("muted")
        bar.addWidget(self.cmb_limit)
        bar.addWidget(self.lbl_info, 1)
        root.addLayout(bar)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([tr("data.time"), tr("data.device"), tr("log.direction"), tr("data.summary")])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        root.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.btn_clear = QPushButton(tr("button.clear"))
        self.btn_open_dir = QPushButton(tr("log.open_log_dir"))
        self.btn_open_data = QPushButton(tr("log.open_data_dir"))
        row.addWidget(self.btn_clear)
        row.addWidget(self.btn_open_dir)
        row.addWidget(self.btn_open_data)
        row.addStretch(1)
        root.addLayout(row)

        self.cmb_limit.currentIndexChanged.connect(self._on_limit_changed)
        self.btn_clear.clicked.connect(self._clear)
        self.btn_open_dir.clicked.connect(self._open_log_dir)
        self.btn_open_data.clicked.connect(self._open_data_dir)
        self.apply_action_icons("dark")
        self._update_info()

    def apply_action_icons(self, theme: str) -> None:
        self.btn_clear.setIcon(ic.icon("trash-can-outline", "fg", theme))
        self.btn_open_dir.setIcon(ic.icon("folder-open-outline", "fg", theme))
        self.btn_open_data.setIcon(ic.icon("database-outline", "fg", theme))

    def _open_log_dir(self) -> None:
        path = Path(log_dir())
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _open_data_dir(self) -> None:
        path = Path(data_root())
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _on_limit_changed(self, index: int) -> None:
        if 0 <= index < len(_DISPLAY_CHOICES):
            self._display_limit = _DISPLAY_CHOICES[index][1]
        else:
            self._display_limit = _DEFAULT_DISPLAY
        self._rebuild_table()

    def _clear(self) -> None:
        self._buffer.clear()
        self.table.setRowCount(0)
        self._update_info()

    def _visible_cap(self) -> int:
        if self._display_limit is None:
            return _BUFFER_MAX
        return max(1, int(self._display_limit))

    def _update_info(self) -> None:
        buf_n = len(self._buffer)
        show_n = self.table.rowCount()
        if self._display_limit is None:
            mode = tr("log.buf_all_mode").format(max=_BUFFER_MAX)
        else:
            mode = tr("log.buf_latest_mode").format(n=self._display_limit)
        self.lbl_info.setText(tr("log.buf_status").format(buf=buf_n, show=show_n, mode=mode))

    def _fill_row(self, row: int, entry: tuple[str, str, str, str]) -> None:
        for c, val in enumerate(entry):
            item = QTableWidgetItem(val)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, c, item)

    def _rebuild_table(self) -> None:
        """Rebuild visible rows from buffer (newest already at left of deque)."""
        cap = self._visible_cap()
        rows = list(self._buffer)[:cap]
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(0)
            self.table.setRowCount(len(rows))
            for i, entry in enumerate(rows):
                self._fill_row(i, entry)
        finally:
            self.table.setUpdatesEnabled(True)
        if rows and self._follow:
            self.table.scrollToTop()
        self._update_info()

    def append(self, t: str, device: str, direction: str, summary: str) -> None:
        entry = (t, device, direction, summary)
        self._buffer.appendleft(entry)

        cap = self._visible_cap()
        # 增量插入顶部，避免每次整表重建（高频 TX/RX 时更稳）
        self.table.insertRow(0)
        self._fill_row(0, entry)
        while self.table.rowCount() > cap:
            self.table.removeRow(self.table.rowCount() - 1)

        if self._follow:
            self.table.scrollToTop()
        self._update_info()

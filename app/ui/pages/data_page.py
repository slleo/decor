"""Browse and live-preview CSV recordings under ROOT/data/."""

from __future__ import annotations
from app.i18n import tr

import csv
import logging
import re
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QSize, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.logging_setup import log_dir
from app.ui import icons as ic
from app.ui.widgets.busy_button import polish_object_name
from app.ui.widgets.legend_box import LegendGroupBox
from app.ui.widgets.page_header import make_page_header

log = logging.getLogger("decor.data_page")

_MAX_ROWS = 2500
_DEVICE_LABELS = {
    "analyzer": tr("data.analyzer"),
    "ctd": "CTD",
    "motor": tr("data.motor_label"),
    "relay": tr("data.relay_label"),
    "logs": tr("data.run_log"),
}
_DEVICE_KINDS = ("analyzer", "ctd", "motor", "relay")

_ROLE_KEY = Qt.ItemDataRole.UserRole
_ROLE_KIND = Qt.ItemDataRole.UserRole + 1  # bucket | device | logs | device_api

_API_HEADERS = (tr("data.time"), tr("data.device"), tr("data.interface"), tr("data.col_param"), tr("data.col_duration"), tr("data.col_status"), tr("data.summary"))
_DEVICE_API_STEM = "device-api.log"

# CTD table view: date/time first, then site sensor columns
_CTD_DISPLAY_COLS = (
    "date",
    "time",
    "Vbat",
    "Cond",
    "TempCT",
    "DO",
    "TempDO",
    "Pressure",
    "AMT_V",
    "AMP_PH",
    "Salinity",
    "Density",
    "Depth",
)

# Map display column → possible CSV keys (new + legacy)
_CTD_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("date", "Date", "_date"),
    "time": ("time", "Time", "_time"),
    "Vbat": ("Vbat", "battery", "Battery", "bat"),
    "Cond": ("Cond", "conductivity", "Conductivity"),
    "TempCT": ("TempCT", "temperature", "Temperature", "temp"),
    "DO": ("DO", "dissolved_oxygen", "DissolvedOxygen", "do"),
    "TempDO": ("TempDO",),
    "Pressure": ("Pressure", "pressure", "pres"),
    "AMT_V": ("AMT_V", "amtv"),
    "AMP_PH": ("AMP_PH", "ph", "pH"),
    "Salinity": ("Salinity", "salinity", "sal"),
    "Density": ("Density", "density", "den"),
    "Depth": ("Depth", "depth", "dep"),
}


def _ctd_cell(row: dict[str, str], col: str) -> str:
    for key in _CTD_FIELD_ALIASES.get(col, (col,)):
        if key in row and row[key] not in (None, ""):
            return str(row[key])
    # case-insensitive fallback
    lower = {str(k).lower(): v for k, v in row.items()}
    for key in _CTD_FIELD_ALIASES.get(col, (col,)):
        v = lower.get(key.lower())
        if v not in (None, ""):
            return str(v)
    return str(row.get(col, "") or "")


def _project_ctd_rows(
    rows: list[dict[str, str]],
) -> tuple[list[dict[str, str]], list[str]]:
    headers = list(_CTD_DISPLAY_COLS)
    projected = [
        {col: _ctd_cell(row, col) for col in headers}
        for row in rows
    ]
    return projected, headers


def _is_ctd_source(kind: object, path: Path | None = None) -> bool:
    key = str(kind or "").lower()
    if key == "ctd" or key.endswith("/ctd"):
        return True
    if path is not None and path.parent.name.lower() == "ctd":
        return True
    return False


_TIME_COL_RE = re.compile(r"(^|_)(wall_?time|time|timestamp|datetime)($|_)", re.I)


def _is_time_column(name: str) -> bool:
    key = (name or "").strip()
    if not key:
        return False
    if key == _API_HEADERS[0]:
        return True
    low = key.lower()
    if low in ("wall_time", "walltime", "time", "timestamp", "datetime"):
        return True
    if "wall_time" in low or low.endswith("_time") or low.startswith("time_"):
        return True
    return bool(_TIME_COL_RE.search(low))


def _format_cell(header: str, value: str) -> str:
    text = str(value if value is not None else "")
    if not text or not _is_time_column(header):
        return text
    # ISO 8601 中的 T 改为空格，便于阅读
    if "T" in text and len(text) >= 19:
        text = text.replace("T", " ", 1)
    return text


def _csv_count(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    try:
        return sum(1 for _ in folder.glob("*.csv"))
    except OSError:
        return 0


def _device_api_paths() -> list[Path]:
    """Active + rotated device-api.log files under app log dir."""
    root = Path(log_dir())
    if not root.is_dir():
        return []
    files: list[Path] = []
    primary = root / _DEVICE_API_STEM
    if primary.is_file():
        files.append(primary)
    try:
        for p in root.glob(f"{_DEVICE_API_STEM}.*"):
            if p.is_file() and p not in files:
                files.append(p)
    except OSError:
        pass
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def _parse_device_api_line(line: str) -> dict[str, str]:
    """Parse ``asctime | device | api | params | latency | status | detail``."""
    text = (line or "").rstrip("\n\r")
    hdrs = _API_HEADERS
    row = {h: "" for h in hdrs}
    if not text.strip():
        return row
    parts = [pp.strip() for pp in text.split(" | ")]
    if len(parts) == 1:
        row[hdrs[6]] = parts[0]
        return row
    row[hdrs[0]] = parts[0]
    if len(parts) >= 2:
        row[hdrs[1]] = parts[1]
    if len(parts) >= 3:
        row[hdrs[2]] = parts[2]
    if len(parts) >= 4:
        row[hdrs[3]] = parts[3]
    if len(parts) >= 5:
        row[hdrs[4]] = parts[4]
    if len(parts) >= 6:
        row[hdrs[5]] = parts[5]
    if len(parts) >= 7:
        row[hdrs[6]] = " | ".join(parts[6:])
    elif len(parts) == 2:
        row[hdrs[6]] = parts[1]
        row[hdrs[1]] = ""
    return row


def _read_device_api_tail(
    path: Path, *, max_rows: int
) -> tuple[list[dict[str, str]], list[str]]:
    try:
        raw = path.read_bytes()
    except OSError:
        return [], list(_API_HEADERS)
    text = raw.decode("utf-8-sig", errors="replace")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > max_rows:
        lines = lines[-max_rows:]
    rows = [_parse_device_api_line(ln) for ln in lines]
    return rows, list(_API_HEADERS)


def _mk_corner_text_btn(text: str, tooltip: str) -> QToolButton:
    b = QToolButton()
    b.setObjectName("cornerTextBtn")
    b.setAutoRaise(False)
    b.setText(text)
    b.setIconSize(QSize(12, 12))
    b.setFixedHeight(20)
    b.setToolTip(tooltip)
    b.setToolTipDuration(4000)
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


class DataPage(QWidget):
    """Browse CSV under data/<run_id>/<device> and data/logs/."""

    def __init__(self, data_root: Path, parent=None) -> None:
        super().__init__(parent)
        self._root = Path(data_root)
        self._current: Optional[Path] = None
        self._file_size = 0
        self._mtime = 0.0
        self._headers: list[str] = []
        self._csv_headers: list[str] = []  # raw file columns (for live append)
        self._source_key: str = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)
        self.page_header = make_page_header(
            tr("data.subtitle"),
            tr("data.subtitle_desc"),
            icon_name="database-outline",
        )
        root.addWidget(self.page_header)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)


        self.src_box = LegendGroupBox(tr("data.source_box"))
        src_l = QVBoxLayout(self.src_box)
        src_l.setContentsMargins(6, 10, 6, 6)
        src_l.setSpacing(4)

        self.btn_refresh = _mk_corner_text_btn(tr("data.btn_refresh"), tr("data.btn_refresh_tip"))
        self.src_box.set_corner_widget(self.btn_refresh)

        self.source_tree = QTreeWidget()
        self.source_tree.setHeaderHidden(True)
        self.source_tree.setUniformRowHeights(True)
        self.source_tree.setAnimated(True)
        self.source_tree.setExpandsOnDoubleClick(True)
        self.source_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.source_tree.setMinimumWidth(140)
        self.source_tree.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
        )
        src_l.addWidget(self.source_tree, 1)
        self.src_box.setMinimumWidth(180)
        self.src_box.setMaximumWidth(300)
        split.addWidget(self.src_box)


        self.view_box = LegendGroupBox("")
        view_l = QVBoxLayout(self.view_box)
        view_l.setContentsMargins(6, 14, 6, 6)
        view_l.setSpacing(6)

        self.file = QComboBox()
        self.file.setObjectName("legendTitleCombo")
        self.file.setMinimumWidth(160)
        self.file.setEditable(False)
        self.file.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.file.setToolTip(tr("data.file_tip"))
        self.view_box.set_title_widget(self.file)

        corner = QWidget()
        corner_lay = QHBoxLayout(corner)
        corner_lay.setContentsMargins(0, 0, 0, 0)
        corner_lay.setSpacing(4)
        self.chk_live = _mk_corner_text_btn(tr("data.btn_live"), tr("data.btn_live_tip"))
        self.chk_live.setCheckable(True)
        self.chk_live.setChecked(False)
        self.btn_reload = _mk_corner_text_btn(tr("data.btn_reload"), tr("data.btn_reload_tip"))
        self.btn_open = _mk_corner_text_btn(tr("data.btn_open_dir"), tr("data.btn_open_dir_tip"))
        corner_lay.addWidget(self.chk_live)
        corner_lay.addWidget(self.btn_reload)
        corner_lay.addWidget(self.btn_open)
        self.view_box.set_corner_widget(corner)
        self._view_corner = corner

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        filter_row.addWidget(QLabel(tr("data.filter_label")))
        self.filter_col = QComboBox()
        self.filter_col.setMinimumWidth(120)
        self.filter_col.setMaximumWidth(180)
        self.filter_col.setToolTip(tr("data.filter_col_tip"))
        self.filter_text = QLineEdit()
        self.filter_text.setPlaceholderText(tr("data.filter_placeholder"))
        self.filter_text.setClearButtonEnabled(True)
        self.filter_text.setToolTip(tr("data.filter_tip"))
        filter_row.addWidget(self.filter_col)
        filter_row.addWidget(self.filter_text, 1)
        view_l.addLayout(filter_row)

        self.table = QTableWidget(0, 0)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setDefaultSectionSize(120)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        view_l.addWidget(self.table, 1)

        self.lbl_info = QLabel("")
        self.lbl_info.setObjectName("muted")
        view_l.addWidget(self.lbl_info)

        split.addWidget(self.view_box)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([200, 800])
        root.addWidget(split, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self._live_tick)

        self.source_tree.currentItemChanged.connect(self._on_source_changed)
        self.file.currentIndexChanged.connect(self._on_file_changed)
        self.btn_refresh.clicked.connect(self.refresh_sources)
        self.btn_reload.clicked.connect(self._reload_current)
        self.chk_live.toggled.connect(self._on_live_toggled)
        self.btn_open.clicked.connect(self._open_data_dir)
        self.filter_col.currentIndexChanged.connect(self._apply_row_filter)
        self.filter_text.textChanged.connect(self._apply_row_filter)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_filter_col)

        self.refresh_sources()
        self.apply_action_icons("dark")

    def apply_action_icons(self, theme: str) -> None:
        self._theme = theme
        self.btn_refresh.setIcon(ic.icon("refresh", "fg", theme))
        self.btn_reload.setIcon(ic.icon("file-refresh-outline", "fg", theme))
        self.btn_open.setIcon(ic.icon("folder-open-outline", "fg", theme))
        self._sync_live_btn_style()
        if hasattr(self, "src_box"):
            self.src_box._reposition_chrome()
        if hasattr(self, "view_box"):
            self.view_box._reposition_chrome()

    def _sync_live_btn_style(self) -> None:
        theme = getattr(self, "_theme", "dark")
        on = self.chk_live.isChecked()
        polish_object_name(self.chk_live, "cornerTextBtn")
        self.chk_live.setStyleSheet("")  # rely on QSS :checked
        self.chk_live.setIcon(
            ic.icon("broadcast", "primary" if on else "fg", theme)
        )
        if hasattr(self, "view_box"):
            self.view_box._reposition_chrome()

    def set_active(self, active: bool) -> None:
        """Start/stop live polling when the tab is shown/hidden."""
        if active:
            self.refresh_sources(keep_selection=True)
            if self.chk_live.isChecked():
                self._timer.start()
        else:
            self._timer.stop()

    def _current_source_key(self) -> str:
        item = self.source_tree.currentItem()
        if item is None:
            return self._source_key
        key = item.data(0, _ROLE_KEY)
        return str(key) if key else self._source_key

    def refresh_sources(self, *, keep_selection: bool = False) -> None:
        prev_key = self._current_source_key() if keep_selection else ""
        prev_file = self.file.currentData() if keep_selection else None
        self._root.mkdir(parents=True, exist_ok=True)
        (self._root / "logs").mkdir(parents=True, exist_ok=True)
        for kind in _DEVICE_KINDS:
            (self._root / "default" / kind).mkdir(parents=True, exist_ok=True)

        tree = self._discover_tree()
        self.source_tree.blockSignals(True)
        self.source_tree.clear()

        select_item: QTreeWidgetItem | None = None
        for bucket_name, children in tree:
            parent = QTreeWidgetItem([bucket_name])
            parent.setData(0, _ROLE_KEY, bucket_name)
            parent.setData(0, _ROLE_KIND, "bucket")
            parent.setFlags(
                parent.flags()
                & ~Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsEnabled
            )
            parent.setToolTip(0, str(self._root / bucket_name))
            for kind, label, n in children:
                key = f"{bucket_name}/{kind}"
                child = QTreeWidgetItem([f"{label}（{n}）"])
                child.setData(0, _ROLE_KEY, key)
                child.setData(0, _ROLE_KIND, "device")
                child.setToolTip(0, str(self._root / key))
                parent.addChild(child)
                if prev_key == key:
                    select_item = child
            self.source_tree.addTopLevelItem(parent)
            parent.setExpanded(False)

        # 运行日志：采集 CSV + 通讯日志（device-api.log）
        logs_parent = QTreeWidgetItem([tr("data.run_logs")])
        logs_parent.setData(0, _ROLE_KEY, "logs")
        logs_parent.setData(0, _ROLE_KIND, "bucket")
        logs_parent.setFlags(
            logs_parent.flags()
            & ~Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEnabled
        )
        logs_parent.setToolTip(0, tr("data.run_logs_tip"))

        csv_n = _csv_count(self._root / "logs")
        csv_leaf = QTreeWidgetItem([tr("data.csv_leaf").format(n=csv_n)])
        csv_leaf.setData(0, _ROLE_KEY, "logs")
        csv_leaf.setData(0, _ROLE_KIND, "logs")
        csv_leaf.setToolTip(0, str(self._root / "logs"))
        logs_parent.addChild(csv_leaf)
        if prev_key == "logs":
            select_item = csv_leaf

        api_files = _device_api_paths()
        api_leaf = QTreeWidgetItem([tr("data.api_leaf").format(n=len(api_files))])
        api_leaf.setData(0, _ROLE_KEY, "device-api")
        api_leaf.setData(0, _ROLE_KIND, "device_api")
        api_leaf.setToolTip(0, str(Path(log_dir()) / _DEVICE_API_STEM))
        logs_parent.addChild(api_leaf)
        if prev_key == "device-api":
            select_item = api_leaf

        self.source_tree.addTopLevelItem(logs_parent)
        logs_parent.setExpanded(False)

        self.source_tree.blockSignals(False)

        if select_item is not None:
            # 仅展开恢复选中项的祖先，其余保持收起
            parent = select_item.parent()
            while parent is not None:
                parent.setExpanded(True)
                parent = parent.parent()
            self.source_tree.setCurrentItem(select_item)
        else:
            self.source_tree.clearSelection()
            self.source_tree.setCurrentItem(None)
        self._populate_files(preferred=str(prev_file or ""))

    def _discover_tree(self) -> list[tuple[str, list[tuple[str, str, int]]]]:
        """Return [(bucket, [(kind, label, csv_count), ...]), ...] (no logs group)."""
        out: list[tuple[str, list[tuple[str, str, int]]]] = []

        def devices_for(bucket: str) -> list[tuple[str, str, int]]:
            rows: list[tuple[str, str, int]] = []
            for kind in _DEVICE_KINDS:
                folder = self._root / bucket / kind
                if bucket != "default" and not folder.is_dir():
                    continue
                rows.append(
                    (kind, _DEVICE_LABELS.get(kind, kind), _csv_count(folder))
                )
            return rows

        out.append(("default", devices_for("default")))

        try:
            children = sorted(
                (p for p in self._root.iterdir() if p.is_dir()),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            children = []
        for child in children:
            name = child.name
            if name in ("default", "logs") or name.startswith("."):
                continue
            if name in _DEVICE_KINDS:
                continue
            rows = devices_for(name)
            if rows:
                out.append((name, rows))
        return out

    def _source_folder(self, key: str | None) -> Path | None:
        if not key:
            return None
        if key == "logs":
            return self._root / "logs"
        if key == "device-api":
            return Path(log_dir())
        return self._root / key

    def _is_device_api_source(self) -> bool:
        return self._source_key == "device-api"

    def _populate_files(self, preferred: str = "") -> None:
        key = self._current_source_key()
        item = self.source_tree.currentItem()
        node_kind = item.data(0, _ROLE_KIND) if item else None
        self.file.blockSignals(True)
        self.file.clear()
        if node_kind == "bucket" or not key:
            self.file.addItem(tr("data.no_data"), None)
            self.file.setEnabled(False)
            self.file.blockSignals(False)
            self._clear_table()
            self.lbl_info.setText(tr("data.select_node"))
            self.view_box._reposition_chrome()
            return
        self._source_key = key

        if key == "device-api":
            files = _device_api_paths()
            empty_msg = f"{Path(log_dir()) / _DEVICE_API_STEM}: not found"
        else:
            folder = self._source_folder(key)
            if folder is None:
                self.file.addItem(tr("data.no_data"), None)
                self.file.setEnabled(False)
                self.file.blockSignals(False)
                self.view_box._reposition_chrome()
                return
            folder.mkdir(parents=True, exist_ok=True)
            files = sorted(
                folder.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True
            )
            empty_msg = f"No CSV in {folder}"

        if not files:
            self.file.addItem(tr("data.no_data"), None)
            self.file.setEnabled(False)
            self.file.blockSignals(False)
            self._clear_table()
            self.lbl_info.setText(empty_msg)
            self.view_box._reposition_chrome()
            return

        self.file.setEnabled(True)
        for p in files:
            try:
                size_kb = p.stat().st_size / 1024.0
            except OSError:
                size_kb = 0.0
            self.file.addItem(f"{p.name}  ·  {size_kb:.1f} KB", str(p))
        self.file.blockSignals(False)
        if preferred:
            idx = self.file.findData(preferred)
            if idx >= 0:
                self.file.setCurrentIndex(idx)
                self._load_path(Path(preferred), force=False)
                self.view_box._reposition_chrome()
                return
        self.file.setCurrentIndex(0)
        data = self.file.currentData()
        if data:
            self._load_path(Path(str(data)), force=True)
        self.view_box._reposition_chrome()

    def _on_source_changed(
        self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None
    ) -> None:
        if current is None:
            return
        self._populate_files()

    def _on_file_changed(self, _idx: int) -> None:
        data = self.file.currentData()
        if data:
            self._load_path(Path(str(data)), force=True)
        else:
            self._clear_table()
            if self.file.count() and self.file.currentText() == tr("data.no_data"):
                self.lbl_info.setText(tr("data.no_data"))

    def _reload_current(self) -> None:
        if self._current and self._current.is_file():
            self._load_path(self._current, force=True)

    def _on_live_toggled(self, on: bool) -> None:
        self._sync_live_btn_style()
        if on and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()

    def _live_tick(self) -> None:
        if not self._current or not self._current.is_file():
            return
        try:
            st = self._current.stat()
        except OSError:
            return
        if st.st_size < self._file_size:
            self._load_path(self._current, force=True)
            return
        if st.st_size == self._file_size and st.st_mtime == self._mtime:
            return
        if st.st_size > self._file_size and self._headers:
            self._append_new_bytes(self._current, self._file_size)
        else:
            self._load_path(self._current, force=True)

    def _clear_table(self) -> None:
        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self._headers = []
        self._csv_headers = []
        self._current = None
        self._file_size = 0
        self._mtime = 0.0
        self._sync_filter_columns()

    def _sync_filter_columns(self) -> None:
        """Refresh filter column list; keep previous column name when possible."""
        prev_name = ""
        if self.filter_col.count():
            # skip tr("data.all_cols_label")
            cur = self.filter_col.currentData()
            if cur is not None and int(cur) >= 0:
                prev_name = self.filter_col.currentText()
        self.filter_col.blockSignals(True)
        self.filter_col.clear()
        self.filter_col.addItem(tr("data.all_cols"), -1)
        restore = 0
        for i, h in enumerate(self._headers):
            self.filter_col.addItem(h, i)
            if prev_name and h == prev_name:
                restore = i + 1
        self.filter_col.setCurrentIndex(restore)
        self.filter_col.blockSignals(False)
        has_cols = bool(self._headers)
        self.filter_col.setEnabled(has_cols)
        self.filter_text.setEnabled(has_cols)

    def _on_header_filter_col(self, section: int) -> None:
        """Click table header → use that column for filter."""
        if section < 0 or section >= self.filter_col.count() - 1:
            return
        # index 0 is 全部列; header section maps to combo index section+1
        idx = section + 1
        if idx < self.filter_col.count():
            self.filter_col.setCurrentIndex(idx)
            self.filter_text.setFocus()

    def _apply_row_filter(self, *_args) -> None:
        needle = self.filter_text.text().strip().lower()
        col_data = self.filter_col.currentData()
        col = int(col_data) if col_data is not None else -1
        n = self.table.rowCount()
        cols = self.table.columnCount()
        visible = 0
        for r in range(n):
            if not needle:
                self.table.setRowHidden(r, False)
                visible += 1
                continue
            if col < 0:
                match = False
                for c in range(cols):
                    it = self.table.item(r, c)
                    if it and needle in it.text().lower():
                        match = True
                        break
            else:
                it = self.table.item(r, col)
                match = bool(it and needle in it.text().lower())
            self.table.setRowHidden(r, not match)
            if match:
                visible += 1
        self._update_filter_status(visible, n, needle, col)

    def _update_filter_status(
        self, visible: int, total: int, needle: str, col: int
    ) -> None:
        text = self.lbl_info.text() or ""
        base = text.split(" · Filter", 1)[0].rstrip()
        if not needle or total <= 0:
            if text != base:
                self.lbl_info.setText(base)
            return
        col_name = (
            tr("data.all_cols_label")
            if col < 0
            else (self.filter_col.currentText() if self.filter_col.count() else "?")
        )
        self.lbl_info.setText(
            f"{base} · Filter [{col_name}] contains [{needle}] → {visible}/{total} rows"
        )

    def _source_label(self) -> str:
        item = self.source_tree.currentItem()
        if item is None:
            return self._source_key or "—"
        parent = item.parent()
        leaf = item.text(0).split("（", 1)[0].strip()
        if parent is not None:
            return f"{parent.text(0)} · {leaf}"
        return leaf

    def _load_path(self, path: Path, *, force: bool) -> None:
        if not path.is_file():
            self._clear_table()
            self.lbl_info.setText(tr("data.file_missing").format(path=path))
            return
        try:
            st = path.stat()
        except OSError as e:
            self.lbl_info.setText(str(e))
            return
        if (
            not force
            and self._current == path
            and st.st_size == self._file_size
            and st.st_mtime == self._mtime
        ):
            return

        if self._is_device_api_source() or path.name.startswith(_DEVICE_API_STEM):
            rows, headers = _read_device_api_tail(path, max_rows=_MAX_ROWS)
            self._csv_headers = list(headers)
        else:
            rows, headers = self._read_csv_tail(path, max_rows=_MAX_ROWS)
            kind = self._source_key
            self._csv_headers = list(headers)
            if _is_ctd_source(kind, path):
                rows, headers = _project_ctd_rows(rows)
        self._headers = headers
        self._current = path
        self._file_size = st.st_size
        self._mtime = st.st_mtime

        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, key in enumerate(headers):
                val = _format_cell(key, str(row.get(key, "")))
                self.table.setItem(r, c, QTableWidgetItem(val))
        self._fit_columns(headers)
        self._sync_filter_columns()
        if rows and not self.filter_text.text().strip():
            self.table.scrollToBottom()

        label = self._source_label()
        note = (
            tr("data.rows_recent").format(n=len(rows))
            if st.st_size > 200_000
            else tr("data.rows_shown").format(n=len(rows))
        )
        self.lbl_info.setText(
            f"{label} · {path.name} · {st.st_size / 1024:.1f} KB · {note}"
        )
        self._apply_row_filter()

    def _append_new_bytes(self, path: Path, from_offset: int) -> None:
        try:
            with path.open("rb") as f:
                f.seek(from_offset)
                raw = f.read()
                new_size = f.tell()
            st = path.stat()
        except OSError as e:
            log.debug("append read: %s", e)
            return
        chunk = raw.decode("utf-8-sig", errors="replace")
        if not chunk.strip():
            self._file_size = new_size
            self._mtime = st.st_mtime
            return
        # Only drop a partial first line when we sought mid-record
        if from_offset > 0:
            try:
                with path.open("rb") as f:
                    f.seek(from_offset - 1)
                    prev = f.read(1)
            except OSError:
                prev = b"\n"
            if prev not in (b"\n", b"\r") and "\n" in chunk:
                chunk = chunk.split("\n", 1)[1]
        lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if not lines or not self._headers:
            self._file_size = new_size
            self._mtime = st.st_mtime
            return

        added = 0
        headers = self._headers
        if self._is_device_api_source() or path.name.startswith(_DEVICE_API_STEM):
            for ln in lines:
                row = _parse_device_api_line(ln)
                r = self.table.rowCount()
                self.table.insertRow(r)
                for c, key in enumerate(headers):
                    val = _format_cell(key, str(row.get(key, "")))
                    self.table.setItem(r, c, QTableWidgetItem(val))
                added += 1
        else:
            reader = csv.reader(lines)
            kind = self._source_key
            is_ctd = _is_ctd_source(kind, path)
            raw_headers = self._csv_headers or self._headers
            for parts in reader:
                if len(parts) == 1 and parts[0].startswith("#"):
                    continue
                while len(parts) < len(raw_headers):
                    parts.append("")
                parts = parts[: len(raw_headers)]
                raw_row = {
                    raw_headers[i]: parts[i] for i in range(len(raw_headers))
                }
                if is_ctd:
                    disp_rows, _ = _project_ctd_rows([raw_row])
                    row = disp_rows[0]
                else:
                    row = raw_row
                r = self.table.rowCount()
                self.table.insertRow(r)
                for c, key in enumerate(headers):
                    val = _format_cell(key, str(row.get(key, "")))
                    self.table.setItem(r, c, QTableWidgetItem(val))
                added += 1
        while self.table.rowCount() > _MAX_ROWS:
            self.table.removeRow(0)
        self._file_size = new_size
        self._mtime = st.st_mtime
        label = self._source_label()
        self.lbl_info.setText(
            f"{label} · {path.name} · {st.st_size / 1024:.1f} KB · "
            + tr("data.live_added").format(added=added, total=self.table.rowCount())
        )
        self._apply_row_filter()
        if added and not self.filter_text.text().strip():
            self.table.scrollToBottom()

    def _fit_columns(self, headers: list[str]) -> None:
        hdr = self.table.horizontalHeader()
        for c, name in enumerate(headers):
            key = (name or "").strip().lower()
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            if key in ("experiment_name", "experiment"):
                self.table.setColumnWidth(c, 100)
            elif key in ("wall_time", "walltime") or name == _API_HEADERS[0]:
                self.table.setColumnWidth(c, 150)
            elif _is_time_column(name):
                self.table.resizeColumnToContents(c)
                self.table.setColumnWidth(
                    c, min(max(self.table.columnWidth(c), 120), 168)
                )
            else:
                if self.table.columnWidth(c) < 72:
                    self.table.resizeColumnToContents(c)
        if headers:
            hdr.setStretchLastSection(True)

    @staticmethod
    def _read_csv_tail(
        path: Path, *, max_rows: int
    ) -> tuple[list[dict[str, str]], list[str]]:
        try:
            raw = path.read_bytes()
        except OSError:
            return [], []
        text = raw.decode("utf-8-sig", errors="replace")
        lines = text.splitlines()
        data_lines = [
            ln for ln in lines if ln.strip() and not ln.strip().startswith("#")
        ]
        if not data_lines:
            return [], []
        header_line = data_lines[0]
        body = data_lines[1:]
        if len(body) > max_rows:
            body = body[-max_rows:]
        reader = csv.DictReader([header_line, *body])
        headers = list(reader.fieldnames or [])
        rows = [dict(row) for row in reader]
        return rows, headers

    def _open_data_dir(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        target = self._root
        key = self._current_source_key()
        if key == "device-api":
            target = Path(log_dir())
            target.mkdir(parents=True, exist_ok=True)
        elif key:
            sub = self._source_folder(key)
            if sub is not None and sub.is_dir():
                target = sub
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))
from __future__ import annotations
from app.i18n import Translator, tr

import json
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.scripts.engine import ScriptEngine
from app.scripts.jsonc import loads_jsonc
from app.ui import dialogs
from app.ui import icons as ic
from app.ui.widgets.page_header import make_page_header, update_page_header


class ScriptPage(QWidget):
    run_doc = Signal(object)
    abort = Signal()
    reload_list = Signal()

    def __init__(self, script_root: Path, parent=None) -> None:
        super().__init__(parent)
        self.script_root = script_root
        self._docs: dict[str, dict] = {}
        self._raw: dict[str, str] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(8)
        self.page_header = make_page_header(
            tr("script.subtitle_short"),
            tr("script.subtitle_full").format(root=script_root),
            icon_name="script-text-outline",
        )
        root.addWidget(self.page_header)

        row = QHBoxLayout()
        self.list = QListWidget()
        self.list.setSpacing(1)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        row.addWidget(self.list, 1)
        row.addWidget(self.preview, 2)
        root.addLayout(row, 1)

        btns = QHBoxLayout()
        self.btn_import = QPushButton(tr("button.import"))
        self.btn_reload = QPushButton(tr("button.refresh_dir"))
        self.btn_validate = QPushButton(tr("button.validate"))
        self.btn_run = QPushButton(tr("button.execute"))
        self.btn_run.setObjectName("primaryBtn")
        self.btn_abort = QPushButton(tr("button.abort"))
        self.btn_abort.setObjectName("dangerBtn")
        for b in (self.btn_import, self.btn_reload, self.btn_validate, self.btn_run, self.btn_abort):
            btns.addWidget(b)
        btns.addStretch(1)
        root.addLayout(btns)

        self.progress = QLabel("")
        self.progress.setObjectName("muted")
        root.addWidget(self.progress)

        self.list.currentTextChanged.connect(self._show_preview)
        self.btn_import.clicked.connect(self._import)
        self.btn_reload.clicked.connect(self.reload_list.emit)
        self.btn_validate.clicked.connect(self._validate)
        self.btn_run.clicked.connect(self._run)
        self.btn_abort.clicked.connect(self.abort.emit)
        self.apply_action_icons("dark")


    def apply_action_icons(self, theme: str) -> None:
        self.btn_import.setIcon(ic.icon("file-import-outline", "fg", theme))
        self.btn_reload.setIcon(ic.icon("folder-refresh-outline", "fg", theme))
        self.btn_validate.setIcon(ic.icon("check-decagram-outline", "fg", theme))
        self.btn_run.setIcon(ic.icon("play", "primary", theme))
        self.btn_abort.setIcon(ic.icon("stop", "primary", theme))


    def set_files(self, files: list[Path]) -> None:
        self.list.clear()
        self._docs.clear()
        self._raw.clear()
        for f in files:
            key = f"{f.parent.name}/{f.name}"
            try:
                text = f.read_text(encoding="utf-8")
                doc = loads_jsonc(text)
                self._docs[key] = doc
                self._raw[key] = text
                self.list.addItem(key)
            except Exception as e:
                self.list.addItem(f"{key} ({tr("script.read_failed")} {e})")

    def _show_preview(self, key: str) -> None:
        raw = self._raw.get(key)
        if raw is not None:
            self.preview.setPlainText(raw)
            return
        doc = self._docs.get(key)
        if doc:
            self.preview.setPlainText(json.dumps(doc, ensure_ascii=False, indent=2))

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("script.import_title"),
            str(self.script_root),
            tr("script.filter"),
        )
        if not path:
            return
        p = Path(path)
        try:
            text = p.read_text(encoding="utf-8")
            doc = loads_jsonc(text)
            ScriptEngine.validate(doc)
            key = p.name
            self._docs[key] = doc
            self._raw[key] = text
            self.list.addItem(key)
            self.list.setCurrentRow(self.list.count() - 1)
            self.preview.setPlainText(text)
        except Exception as e:
            dialogs.sys_warn(self, tr("script.import_failed"), informative=str(e))

    def _current_doc(self) -> dict | None:
        item = self.list.currentItem()
        if not item:
            return None
        return self._docs.get(item.text())

    def _validate(self) -> None:
        doc = self._current_doc()
        if not doc:
            dialogs.sys_info(self, tr("script.no_script"))
            return
        try:
            ScriptEngine.validate(doc)
            dialogs.sys_info(self, tr("script.validate_ok"))
        except Exception as e:
            dialogs.sys_warn(self, tr("script.validate_failed"), informative=str(e))


    def _run(self) -> None:
        doc = self._current_doc()
        if not doc:
            dialogs.sys_info(self, tr("script.select_first"))
            return
        self.run_doc.emit(doc)


    def set_progress(self, name: str, step: int, total: int, op: str) -> None:
        self.progress.setText(f"{name}: {step}/{total} · {op}")
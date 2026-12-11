from __future__ import annotations

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
)

from app.core.models import DeviceStatus
from app.i18n import Translator, tr
from app.ui import icons as ic
from app.ui.widgets.busy_button import BusyButton
from app.ui.widgets.status_pill import StatusPill


class PortStatusBar(QFrame):
    theme_toggle = Signal()
    smart_match = Signal()
    save_settings = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("statusStrip")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._theme = "dark"
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)
        self._busy_smart: BusyButton | None = None
        self._busy_refresh: BusyButton | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(6)

        self.brand_icon = QLabel()
        self.brand_icon.setFixedSize(16, 16)
        self.lbl = QLabel("DECOR")
        self.lbl.setObjectName("brandLabel")
        self.lbl.setToolTip(tr("app.full_name"))
        self.lbl.setVisible(False)
        row.addWidget(self.brand_icon)
        row.addWidget(self.lbl)

        self.pills = {
            "analyzer": StatusPill("device.analyzer"),
            "ctd":      StatusPill("device.ctd"),
            "motor":    StatusPill("device.motor"),
            "relay":    StatusPill("device.relay"),
        }
        for key in ("analyzer", "ctd", "motor", "relay"):
            row.addWidget(self.pills[key])

        row.addStretch(1)

        self.flash = QLabel("")
        self.flash.setObjectName("stripFlash")
        self.flash.setVisible(False)
        self.flash.setMaximumWidth(420)
        row.addWidget(self.flash)

        self.chk_sim = QToolButton()
        self.chk_sim.setObjectName("iconBtn")
        self.chk_sim.setCheckable(True)
        self.chk_sim.setAutoRaise(True)

        self.btn_theme = QToolButton()
        self.btn_theme.setObjectName("iconBtn")
        self.btn_theme.setAutoRaise(True)

        self.btn_refresh = QToolButton()
        self.btn_refresh.setObjectName("iconBtn")
        self.btn_refresh.setAutoRaise(True)

        self.btn_smart = QToolButton()
        self.btn_smart.setObjectName("iconBtn")
        self.btn_smart.setAutoRaise(True)

        self.btn_disconnect = QToolButton()
        self.btn_disconnect.setObjectName("iconBtnDanger")
        self.btn_disconnect.setAutoRaise(True)

        self.btn_save = QToolButton()
        self.btn_save.setObjectName("iconBtn")
        self.btn_save.setAutoRaise(True)

        self.btn_language = QToolButton()
        self.btn_language.setObjectName("iconBtn")
        self.btn_language.setAutoRaise(True)
        self.btn_language.clicked.connect(self._on_language_clicked)

        for b in (
            self.chk_sim,
            self.btn_theme,
            self.btn_refresh,
            self.btn_smart,
            self.btn_disconnect,
            self.btn_save,
            self.btn_language,
        ):
            b.setFixedSize(24, 24)
            if b != self.btn_language:
                b.setIconSize(b.iconSize())
            row.addWidget(b)

        self._busy_refresh = BusyButton(
            self.btn_refresh,
            idle_text="",
            idle_icon="refresh",
            idle_color="fg",
            busy_text="",
            busy_icon="loading",
        )
        self._busy_smart = BusyButton(
            self.btn_smart,
            idle_text="",
            idle_icon="auto-fix",
            idle_color="accent",
            busy_text="",
            busy_icon="loading",
            busy_color="accent",
        )

        self.btn_theme.clicked.connect(self.theme_toggle.emit)
        self.btn_smart.clicked.connect(self.smart_match.emit)
        self.btn_save.clicked.connect(self.save_settings.emit)
        self.chk_sim.toggled.connect(lambda _: self.apply_icons(self._theme))

        Translator.instance().language_changed.connect(self._on_language_changed)

        self._update_all_tooltips()
        self.apply_icons("dark")

    def _update_all_tooltips(self) -> None:
        self.chk_sim.setToolTip(tr("tooltip.sim"))
        self.btn_theme.setToolTip(
            tr("tooltip.theme.to_light") if self._theme == "dark"
            else tr("tooltip.theme.to_dark")
        )
        self.btn_refresh.setToolTip(tr("tooltip.refresh"))
        self.btn_smart.setToolTip(tr("tooltip.smart"))
        self.btn_disconnect.setToolTip(tr("tooltip.disconnect"))
        self.btn_save.setToolTip(tr("tooltip.save"))
        self.btn_language.setToolTip(tr("tooltip.language"))
        self.lbl.setToolTip(tr("app.full_name"))

    def _on_language_changed(self, _code: str) -> None:
        self._update_all_tooltips()

    def update_status(self, device_id: str, st: DeviceStatus) -> None:
        pill = self.pills.get(device_id)
        if pill:
            pill.apply(
                st.conn,
                st.work,
                st.message,
                st.latency_ms,
                device_id=device_id,
                detail=dict(st.detail or {}),
            )

    def set_theme_button(self, theme: str) -> None:
        self._theme = theme
        self.btn_theme.setToolTip(
            tr("tooltip.theme.to_light") if theme == "dark"
            else tr("tooltip.theme.to_dark")
        )
        self.apply_icons(theme)

    def set_smart_busy(self, busy: bool) -> None:
        if self._busy_smart:
            self._busy_smart.set_busy(busy)
        if self._busy_refresh and not self._busy_refresh.busy:
            self.btn_refresh.setEnabled(not busy)
        if busy:
            self.show_flash(tr("flash.smart_busy"), ms=0)
            self.btn_smart.setToolTip(tr("tooltip.smart.busy"))
        else:
            self.btn_smart.setToolTip(tr("tooltip.smart"))

    def set_refresh_busy(self, busy: bool) -> None:
        if self._busy_refresh:
            self._busy_refresh.set_busy(busy)
        if self._busy_smart and not self._busy_smart.busy:
            self.btn_smart.setEnabled(not busy)
        self.btn_refresh.setToolTip(
            tr("tooltip.refresh.busy") if busy else tr("tooltip.refresh")
        )

    def show_flash(self, text: str, ms: int = 5000) -> None:
        self._flash_timer.stop()
        if not text:
            self._clear_flash()
            return
        self.flash.setText(text)
        self.flash.setVisible(True)
        if ms > 0:
            self._flash_timer.start(ms)

    def _clear_flash(self) -> None:
        self.flash.clear()
        self.flash.setVisible(False)

    def apply_icons(self, theme: str) -> None:
        self._theme = theme
        from PySide6.QtCore import QSize

        sz = QSize(18, 18)
        for b in (
            self.chk_sim,
            self.btn_theme,
            self.btn_refresh,
            self.btn_smart,
            self.btn_disconnect,
            self.btn_save,
        ):
            b.setIconSize(sz)

        anchor_key = "primary" if theme == "dark" else "accent"
        self.brand_icon.setPixmap(ic.icon("anchor", anchor_key, theme).pixmap(16, 16))

        sim_color = "primary" if self.chk_sim.isChecked() else "muted"
        self.chk_sim.setIcon(ic.fa_icon("fa5b.wpexplorer", sim_color, theme))

        if theme == "dark":
            self.btn_theme.setIcon(ic.icon("white-balance-sunny", "warn", theme))
        else:
            self.btn_theme.setIcon(ic.icon("weather-night", "info", theme))

        if self._busy_refresh:
            self._busy_refresh.set_theme(theme)
        if self._busy_smart:
            self._busy_smart.set_theme(theme)

        self.btn_disconnect.setIcon(ic.icon("lan-disconnect", "danger", theme))
        self.btn_save.setIcon(ic.icon("content-save-outline", "accent", theme))
        self.btn_language.setIcon(ic.icon("web", "accent", theme))

    def _on_language_clicked(self) -> None:
        translator = Translator.instance()
        current = translator.current_language_enum
        new_lang = current.toggle()
        translator.set_language(new_lang.code)
        self.btn_language.setToolTip(tr("tooltip.language"))

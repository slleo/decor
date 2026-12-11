from __future__ import annotations

import logging
import math
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QEventLoop, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QIcon, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.bus import bus
from app.core.connection_settings import (
    SETTINGS_FILENAME,
    ConnectionProfile,
    DeviceConnectCfg,
    load_connection_profile,
    save_connection_profile,
    settings_path,
)
from app.core.data_recorder import DataRecorder
from app.missions.recording import MissionRecorder
from app.core.device_io import (
    PRIORITY_CONNECT,
    PRIORITY_CONTROL,
    PRIORITY_ESTOP,
    PRIORITY_POLL,
    DeviceIoService,
)
from app.core.device_log import log_bus_line
from app.core.heartbeat import Heartbeat
from app.core.hub import DeviceHub
from app.core.models import AppSettings, ConnState, DeviceId, WorkState
from app.core.port_match import PortMatcher, combo_selected_port
from app.i18n import Translator, tr
from app.missions.loader import load_packages_dir
from app.missions.models import Concurrency, ConcurrencyMode, MissionDoc, SuiteDoc
from app.missions.runner import MissionRunner
from app.missions.scheduler import MissionScheduler
from app.drivers.analyzer import AnalyzerDriver
from app.drivers.csstudio_reg import (
    format_manual_command,
    probe as probe_csstudio,
    register_dll as register_csstudio_dll,
)
from app.drivers.ctd import CtdDriver
from app.drivers.motor import MotorDriver
from app.drivers.relay import RelayDriver
from app.drivers.serial_port import list_port_infos
from app.scripts.engine import ScriptEngine
from app.ui import dialogs
from app.ui import icons as ic
from app.ui.pages.analyzer_page import AnalyzerPage
from app.ui.pages.ctd_page import CtdPage
from app.ui.pages.data_page import DataPage
from app.ui.pages.log_page import LogPage
from app.ui.pages.mission_page import MissionPage
from app.ui.pages.motor_page import MotorPage
from app.ui.pages.overview_page import OverviewPage
from app.ui.pages.relay_page import RelayPage
from app.ui.pages.script_page import ScriptPage
from app.ui.theme_manager import ThemeManager
from app.ui.win_chrome import apply_caption_chrome
from app.ui.widgets.busy_mask import BusyMask
from app.ui.widgets.compact_tab_bar import CompactTabBar
from app.ui.widgets.page_header import refresh_page_header_icon
from app.ui.widgets.port_bar import PortStatusBar

log = logging.getLogger("marine.ui")

_TAB_KEYS = (
    ("overview", "tab.overview", "view-dashboard-outline"),
    ("analyzer", "tab.analyzer", "flash-outline"),
    ("ctd", "tab.ctd", "waves"),
    ("motor", "tab.motor", "engine-outline"),
    ("relay", "tab.relay", "electric-switch"),
    ("mission", "tab.mission", "timeline-clock-outline"),
    ("script", "tab.script", "script-text-outline"),
    ("data", "tab.data", "database-outline"),
    ("log", "tab.log", "text-box-outline"),
)

_ANALYZER_START_OPS = frozenset({"ocp", "pot", "gal", "lsv", "cv", "eis", "dpv", "impe"})

_INSTITUTE = "中国科学院宁波材料技术与工程研究所"


class MainWindow(QMainWindow):
    def __init__(
        self,
        settings: AppSettings,
        base_dir: Path,
        theme: ThemeManager | None = None,
        app_icon: QIcon | None = None,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.base_dir = base_dir
        # 打包后资源目录（_MEIPASS）；源码运行时与 base_dir 相同
        if getattr(sys, "frozen", False):
            self.bundle_dir = Path(getattr(sys, "_MEIPASS", str(base_dir)))
        else:
            self.bundle_dir = base_dir
        self.theme = theme or ThemeManager(base_dir)
        self._app_icon = app_icon or QIcon()
        self._force_quit = False
        self.translator = Translator.instance()
        self.setWindowTitle(tr("app.title"))
        if not self._app_icon.isNull():
            self.setWindowIcon(self._app_icon)
        self.setMinimumSize(720, 480)
        self._apply_default_geometry()

        self.device_io = DeviceIoService(self)
        # Set simulate mode BEFORE creating hub so drivers initialize correctly
        if getattr(settings, "simulate", False):
            settings.simulate = True
        self.hub = DeviceHub(settings, self, io=self.device_io)
        self.scripts = ScriptEngine(self.hub.get, self, io=self.device_io)
        self.port_matcher = PortMatcher()
        self.data_recorder = DataRecorder(base_dir / settings.data_dir)
        self._analyzer_method = ""
        self._ensure_inflight: set[str] = set()
        self._silent_chain_busy = False
        self._ctd_poll_busy = False
        self._analyzer_poll_busy = False
        self._analyzer_last_t = None
        self._analyzer_last_eis_key = None
        self._motor_poll_busy = False

        root = QWidget()
        root.setObjectName("centralRoot")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.status_bar_widget = PortStatusBar()
        layout.addWidget(self.status_bar_widget)

        self.tabs = QTabWidget()
        self.tabs.setTabBar(CompactTabBar(self.tabs))
        self.overview = OverviewPage()
        self.analyzer_page = AnalyzerPage()
        self.motor_page = MotorPage()
        self.relay_page = RelayPage()
        self.ctd_page = CtdPage()
        script_root = base_dir / settings.script_root
        script_root.mkdir(parents=True, exist_ok=True)
        missions_dir = script_root / "missions"
        missions_dir.mkdir(parents=True, exist_ok=True)
        self.script_page = ScriptPage(script_root)
        self.mission_page = MissionPage(missions_dir)
        self.data_page = DataPage(self.data_recorder.root)
        self.log_page = LogPage()
        self.mission_runner = MissionRunner(self.hub.get, script_root, self)
        self.mission_runner.set_ensure_online(self._mission_ensure_device_online)
        self.mission_runner.set_readiness(lambda kinds: self.hub.readiness(kinds))
        self.mission_runner.set_device_io(self.device_io)
        self.mission_recorder = MissionRecorder(
            self.mission_runner,
            self.data_recorder,
            self.hub.get,
            simulate=lambda: bool(self.settings.simulate),
            parent=self,
        )
        self.mission_recorder.on_analyzer_state = self._on_mission_analyzer_state
        self.mission_recorder.on_analyzer_sample = self._on_mission_analyzer_sample
        self.device_io.worker_isolated.connect(self._on_io_worker_isolated)
        sched_state = base_dir / settings.log_dir / "mission_schedule_state.json"
        self.mission_scheduler = MissionScheduler(
            self, state_path=sched_state, catch_up_hours=6.0
        )
        self.heartbeat = Heartbeat(
            base_dir / settings.log_dir / "decor.heartbeat.json",
            self,
            io_age_provider=self.device_io.last_ok_age_s,
        )

        self._tab_pages = (
            self.overview,
            self.analyzer_page,
            self.ctd_page,
            self.motor_page,
            self.relay_page,
            self.mission_page,
            self.script_page,
            self.data_page,
            self.log_page,
        )
        for page, (_key, tr_key, _iname) in zip(self._tab_pages, _TAB_KEYS):
            self.tabs.addTab(page, tr(tr_key))
        layout.addWidget(self.tabs, 1)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.setStatusBar(QStatusBar())
        self.statusBar().addWidget(self.mission_page.status_line, 1)
        self.statusBar().showMessage(tr("status.ready"), 4000)
        self._institute_label = QLabel("CAS NIMTE")
        self._institute_label.setObjectName("muted")
        self._institute_label.setStyleSheet("padding-right: 8px;")
        self.statusBar().addPermanentWidget(self._institute_label)

        self._tray: QSystemTrayIcon | None = None
        # Avoid: start /MIN → window opens minimized → immediate hide-to-tray
        self._tray_minimize_enabled = False
        self._setup_tray()

        self._settings_ini = settings_path(base_dir)
        self._boot_profile: ConnectionProfile | None = None
        self._silent_reconnect = False
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setInterval(3000)
        self._reconnect_timer.timeout.connect(self._silent_reconnect_tick)

        self._busy_mask = BusyMask(self)
        self._busy_mask_depth = 0
        self._busy_mask.cancel_requested.connect(self._on_busy_mask_cancel)
        self._mission_tab_spin = None
        self._mission_tab_busy = False

        self._wire()
        # Directly apply simulate mode WITHOUT relying on signal/slot
        self.hub.set_simulate(settings.simulate)
        # Update UI to reflect the state
        self.status_bar_widget.chk_sim.blockSignals(True)  
        self.status_bar_widget.chk_sim.setChecked(settings.simulate)
        self.status_bar_widget.chk_sim.blockSignals(False)
        self.status_bar_widget.apply_icons(self.theme.theme)
        # Log for debugging
        print(f"[INIT] simulate={settings.simulate}, chk_sim.isChecked()={self.status_bar_widget.chk_sim.isChecked()}, analyzer.simulate={self.hub.get(DeviceId.ANALYZER).simulate}")
        self.hub.start_polling()


        self._reload_scripts()
        self._reload_missions()
        self.heartbeat.start()
        # Defer catch-up until after boot connect policy settles (avoids ensure_online
        # racing with silent reconnect / looking like “opened and connecting”).
        self.mission_scheduler.start(catch_up=False)
        self._on_theme_changed(self.theme.theme)

        self._analyzer_conn_inflight = False
        self._analyzer_connect_gen = 0

        # setting.ini → silent connect only when enabled *and* port/name set
        # Skip in simulate mode to avoid hardware connection attempts

        # In simulate mode, initialize all devices to simulate state
        if settings.simulate:
            log.info("boot: simulate mode active — initializing all devices to simulate state")
            # Connect all devices in simulate mode (they won't access hardware)
            for did in [DeviceId.ANALYZER, DeviceId.MOTOR, DeviceId.RELAY, DeviceId.CTD]:
                drv = self.hub.get(did)
                try:
                    if did == DeviceId.ANALYZER:
                        drv.connect(name="", prefer_com=True)
                    elif did == DeviceId.MOTOR:
                        drv.connect(port="COM1", baud=9600, slave=1)
                    elif did == DeviceId.RELAY:
                        drv.connect(port="COM1", baud=9600, slave=2)
                    elif did == DeviceId.CTD:
                        drv.connect(port="COM1", baud=115200)
                    bus.status_changed.emit(did.value, drv.status)
                except Exception as e:
                    log.debug(f"simulate connect {did.value}: {e}")
            boot = None
            connectable = []
        else:
            boot = load_connection_profile(self._settings_ini)
            connectable = boot.connectable_kinds() if boot is not None else []

        if boot is not None and connectable:
            self._boot_profile = boot
            interval_ms = int(max(1.0, boot.retry_interval_s) * 1000)
            self._reconnect_timer.setInterval(interval_ms)
            log.info(
                "boot: silent autoconnect from %s · connectable=%s (enabled=%s)",
                self._settings_ini,
                connectable,
                boot.enabled_kinds(),
            )
            QTimer.singleShot(400, self._start_silent_autoconnect)
        else:
            if boot is None:
                log.info(
                    "boot: no %s at %s — port scan only, will NOT auto-connect",
                    SETTINGS_FILENAME,
                    self._settings_ini,
                )
            elif boot.enabled_kinds() and not connectable:
                log.info(
                    "boot: %s has enabled=%s but no port/name — will NOT auto-connect",
                    self._settings_ini,
                    boot.enabled_kinds(),
                )
            else:
                log.info(
                    "boot: %s present but no enabled devices — port scan only",
                    self._settings_ini,
                )
            QTimer.singleShot(200, self._startup_port_scan)
        # Arm tray-minimize + deferred mission catch-up after startup settle
        QTimer.singleShot(2000, self._enable_tray_minimize)
        QTimer.singleShot(5000, self._deferred_mission_catch_up)

        self._analyzer_timer = QTimer(self)
        self._analyzer_timer.setInterval(1000)
        self._analyzer_timer.timeout.connect(self._poll_analyzer_data)

        self._ctd_timer = QTimer(self)
        self._ctd_timer.setInterval(1000)
        self._ctd_timer.timeout.connect(self._poll_ctd_stream)

        self._motor_timer = QTimer(self)
        self._motor_timer.setInterval(2000)
        self._motor_timer.timeout.connect(self._poll_motor_status)
        
        self.translator.language_changed.connect(self._on_language_changed)
        self.translator.language_changed.connect(self._save_language_preference)

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.info("system tray not available")
            return
        icon = self._app_icon if not self._app_icon.isNull() else self.windowIcon()
        if icon.isNull():
            return
        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip(tr("app.full_name"))
        menu = QMenu(self)
        act_show = QAction(tr("menu.show_window"), self)
        act_show.triggered.connect(self.restore_from_tray)
        act_quit = QAction(tr("menu.exit"), self)
        act_quit.triggered.connect(self.quit_from_tray)
        menu.addAction(act_show)
        menu.addSeparator()
        menu.addAction(act_quit)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_from_tray()

    def restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_from_tray(self) -> None:
        self._force_quit = True
        self.close()

    def _enable_tray_minimize(self) -> None:
        self._tray_minimize_enabled = True

    def ensure_visible_on_startup(self) -> None:
        """Undo inherited SW_SHOWMINIMIZED from `start /MIN` console launches."""
        self.setWindowState(Qt.WindowState.WindowNoState)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def settle_to_tray_for_autostart(self) -> None:
        """Watchdog / 开机自启：进入托盘后台继续调度，不挡屏幕。"""
        self._tray_minimize_enabled = True
        if self._tray is not None and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
            if self._tray is not None:
                self._tray.show()
        else:
            self.showMinimized()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and self._tray_minimize_enabled
            and self._tray is not None
            and self._tray.isVisible()
        ):
            # Defer hide so minimize animation finishes cleanly
            QTimer.singleShot(0, self._hide_to_tray)
            event.accept()
            return
        super().changeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        # Esc dismisses sticky busy overlay (same as card close button)
        if event.key() == Qt.Key.Key_Escape and (
            self._busy_mask_depth > 0
            or (getattr(self, "_busy_mask", None) is not None and self._busy_mask.isVisible())
        ):
            self._on_busy_mask_cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def _hide_to_tray(self) -> None:
        if not self._tray_minimize_enabled or not self.isMinimized():
            return
        self.hide()
        if self._tray is not None:
            self._tray.showMessage(
                tr("app.full_name"),
                tr("mw.tray_minimized"),
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    def _apply_default_geometry(self) -> None:
        """Tablet-friendly defaults: ~85% of available screen, capped for pens/pads."""
        # Undo accidental max-width from older tooltip filter bug (flags & ToolTip)
        self.setMaximumWidth(16777215)
        self.setMaximumHeight(16777215)
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(960, 640)
            return
        geo = screen.availableGeometry()
        w = min(980, max(800, int(geo.width() * 0.82)))
        h = min(700, max(540, int(geo.height() * 0.82)))
        # Prefer compact on smaller tablets
        if geo.width() <= 1366 or geo.height() <= 900:
            w = min(w, 900)
            h = min(h, 600)
        self.resize(w, h)
        self.move(
            geo.x() + (geo.width() - w) // 2,
            geo.y() + (geo.height() - h) // 2,
        )

    def _wire(self) -> None:
        bus.status_changed.connect(self._on_status)
        bus.log_line.connect(self.log_page.append)
        bus.log_line.connect(lambda _t, d, direction, s: log_bus_line(d, direction, s))
        bus.script_progress.connect(self.script_page.set_progress)

        self.status_bar_widget.chk_sim.toggled.connect(self._on_sim)
        self.status_bar_widget.btn_refresh.clicked.connect(self._refresh_ports)
        self.status_bar_widget.smart_match.connect(lambda: self._smart_match_ports(probe=True))
        self.status_bar_widget.btn_disconnect.clicked.connect(self._disconnect_all_clicked)
        self.status_bar_widget.save_settings.connect(self._on_save_settings_clicked)
        self.status_bar_widget.theme_toggle.connect(self._toggle_theme)
        self.theme.theme_changed.connect(self._on_theme_changed)

        # Relay
        self.relay_page.request_connect.connect(self._relay_connect)
        self.relay_page.request_disconnect.connect(lambda: self._disc(DeviceId.RELAY))
        self.relay_page.channel_action.connect(self._relay_channel)
        self.relay_page.all_action.connect(self._relay_all)
        self.relay_page.refresh_status.connect(self._relay_refresh)
        self.relay_page.ports_refresh.connect(lambda: self._page_ports_refresh(self.relay_page))

        # Motor
        self.motor_page.request_connect.connect(self._motor_connect)
        self.motor_page.ports_refresh.connect(lambda: self._page_ports_refresh(self.motor_page))
        self.motor_page.request_disconnect.connect(lambda: self._disc(DeviceId.MOTOR))
        self.motor_page.set_speed.connect(self._motor_speed)
        self.motor_page.move_deg.connect(self._motor_move)
        self.motor_page.stop.connect(self._motor_stop)
        self.motor_page.refresh_status.connect(self._motor_refresh_status)

        # CTD
        self.ctd_page.request_connect.connect(self._ctd_connect)
        self.ctd_page.request_disconnect.connect(lambda: self._disc(DeviceId.CTD))
        self.ctd_page.ports_refresh.connect(lambda: self._page_ports_refresh(self.ctd_page))
        self.ctd_page.scan.connect(self._ctd_scan)
        self.ctd_page.monitor_start.connect(self._ctd_mon_start)
        self.ctd_page.monitor_stop.connect(self._ctd_mon_stop)
        self.ctd_page.run_mode_changed.connect(self._ctd_on_run_mode_changed)
        self.ctd_page.send_cmd.connect(self._ctd_cmd)

        # Analyzer（电化学）
        self.analyzer_page.request_connect.connect(self._analyzer_connect)
        self.analyzer_page.request_disconnect.connect(lambda: self._disc(DeviceId.ANALYZER))
        self.analyzer_page.ports_refresh.connect(lambda: self._page_ports_refresh(self.analyzer_page))
        self.analyzer_page.start_method.connect(self._analyzer_start)
        self.analyzer_page.stop.connect(self._analyzer_stop)
        self.analyzer_page.pause.connect(self._analyzer_pause)
        self.analyzer_page.resume.connect(self._analyzer_resume)

        # Scripts
        self.script_page.reload_list.connect(self._reload_scripts)
        self.script_page.run_doc.connect(self._run_script)
        self.script_page.abort.connect(self.scripts.abort)

        # Missions (流程编排)
        self.mission_page.reload_requested.connect(self._reload_missions)
        self.mission_page.run_requested.connect(self._mission_run_now)
        self.mission_page.abort_requested.connect(self._mission_abort)
        self.mission_page.scheduler_toggled.connect(self.mission_scheduler.set_enabled)
        self.mission_scheduler.trigger.connect(self._mission_on_schedule)
        self.mission_runner.status_changed.connect(self.mission_page.apply_snapshot)
        self.mission_runner.status_changed.connect(self._sync_mission_tab_busy)
        self.mission_runner.mission_finished.connect(self._mission_finished)
        self.mission_runner.method_started.connect(self._mission_method_started)
        self.mission_runner.relay_changed.connect(self._mission_relay_changed)

    def _toggle_theme(self) -> None:
        self.theme.toggle()

    def _mission_tab_index(self) -> int:
        for i, (key, _title, _iname) in enumerate(_TAB_KEYS):
            if key == "mission":
                return i
        return -1

    def _apply_tab_icons(self, theme: str) -> None:
        from PySide6.QtCore import QSize

        size = QSize(CompactTabBar.ICON, CompactTabBar.ICON)
        self.tabs.setIconSize(size)
        self.tabs.tabBar().setIconSize(size)
        for i, (_key, _title, iname) in enumerate(_TAB_KEYS):
            if _key == "mission" and getattr(self, "_mission_tab_busy", False):
                self._apply_mission_tab_spin_icon(theme)
                continue
            self.tabs.setTabIcon(i, ic.icon(iname, "accent", theme))
        self.tabs.tabBar().update()

    def _sync_mission_tab_busy(self, snap) -> None:
        busy = False
        if getattr(snap, "queue_len", 0):
            busy = True
        elif (getattr(snap, "mission", "") or "").strip() and getattr(
            snap, "state", ""
        ) not in (
            "idle",
            "finished",
            "failed",
            "aborted",
            "skipped",
            "",
        ):
            busy = True
        elif getattr(snap, "state", "") in (
            "running",
            "waiting_complete",
            "waiting_online",
            "queued",
        ):
            busy = True
        self._set_mission_tab_busy(busy)

    def _set_mission_tab_busy(self, busy: bool) -> None:
        busy = bool(busy)
        if busy == getattr(self, "_mission_tab_busy", False):
            return
        self._mission_tab_busy = busy
        theme = self.theme.theme
        idx = self._mission_tab_index()
        if idx < 0:
            return
        if busy:
            self._apply_mission_tab_spin_icon(theme)
        else:
            self._stop_mission_tab_spin()
            idle_icon = next(
                (n for k, _t, n in _TAB_KEYS if k == "mission"),
                "timeline-clock-outline",
            )
            self.tabs.setTabIcon(idx, ic.icon(idle_icon, "accent", theme))
            self.tabs.tabBar().update()

    def _apply_mission_tab_spin_icon(self, theme: str) -> None:
        idx = self._mission_tab_index()
        if idx < 0:
            return
        try:
            import qtawesome as qta
        except ImportError:
            self.tabs.setTabIcon(idx, ic.icon("loading", "accent", theme))
            return
        from PySide6.QtGui import QColor

        self._stop_mission_tab_spin()
        bar = self.tabs.tabBar()
        try:
            spin = qta.Spin(bar, interval=80, step=12)
            self._mission_tab_spin = spin
            color = QColor(ic.theme_colors(theme).get("accent", "#5ec4b6"))
            self.tabs.setTabIcon(
                idx,
                qta.icon("mdi.loading", options=[{"color": color, "animation": spin}]),
            )
        except Exception:
            try:
                spin = qta.Spin(bar, interval=80, step=12)
                self._mission_tab_spin = spin
                color = QColor(ic.theme_colors(theme).get("accent", "#5ec4b6"))
                self.tabs.setTabIcon(
                    idx,
                    qta.icon(
                        "fa5s.spinner", options=[{"color": color, "animation": spin}]
                    ),
                )
            except Exception:
                self.tabs.setTabIcon(idx, ic.icon("sync", "accent", theme))
        bar.update()

    def _stop_mission_tab_spin(self) -> None:
        spin = getattr(self, "_mission_tab_spin", None)
        self._mission_tab_spin = None
        if spin is not None and hasattr(spin, "stop"):
            try:
                spin.stop()
            except Exception:
                pass

    def _refresh_page_icons(self, theme: str) -> None:
        for page in self._tab_pages:
            header = getattr(page, "page_header", None)
            if header is not None:
                refresh_page_header_icon(header, theme)
            if hasattr(page, "apply_action_icons"):
                page.apply_action_icons(theme)

    def _on_theme_changed(self, theme: str) -> None:
        self.status_bar_widget.set_theme_button(theme)
        self._apply_tab_icons(theme)
        self._refresh_page_icons(theme)
        if hasattr(self.analyzer_page, "apply_theme"):
            self.analyzer_page.apply_theme(theme)
        if hasattr(self.overview, "apply_theme"):
            self.overview.apply_theme(theme)
        self._busy_mask.apply_theme(theme)
        apply_caption_chrome(self, theme)
        self.statusBar().showMessage(tr("theme.switched_dark") if theme == "dark" else tr("theme.switched_light"))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        apply_caption_chrome(self, self.theme.theme)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if getattr(self, "_busy_mask", None) is not None and self._busy_mask.isVisible():
            self._busy_mask.setGeometry(self.rect())

    def _show_busy_mask(
        self, title: str, detail: str = "", *, closable: bool = True
    ) -> None:
        self._busy_mask_depth += 1
        if self._busy_mask_depth == 1:
            self._busy_mask.show_busy(title, detail, closable=closable)
        else:
            self._busy_mask.set_closable(closable)
            self._busy_mask.set_message(title, detail)
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def _update_busy_mask(self, title: str, detail: str = "") -> None:
        if self._busy_mask_depth <= 0:
            return
        self._busy_mask.set_message(title, detail)
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def _hide_busy_mask(self) -> None:
        self._busy_mask_depth = max(0, int(self._busy_mask_depth) - 1)
        if self._busy_mask_depth == 0:
            self._busy_mask.hide_busy()

    def _force_hide_busy_mask(self) -> None:
        """Drop nested depth and hide — used when retry loops / isolate must not leave UI stuck."""
        self._busy_mask_depth = 0
        try:
            self._busy_mask.hide_busy()
        except Exception:
            pass

    def _on_busy_mask_cancel(self) -> None:
        """Close button / Esc: dismiss overlay immediately (never block on I/O locks)."""
        log.info("busy mask cancelled by user")
        # Hide first so the UI recovers even if later cleanup is slow
        self._force_hide_busy_mask()
        self._stop_silent_reconnect()
        self._silent_chain_busy = False
        for attr in (
            "_relay_conn_inflight",
            "_motor_conn_inflight",
            "_ctd_conn_inflight",
            "_analyzer_conn_inflight",
        ):
            if hasattr(self, attr):
                setattr(self, attr, False)
        self._analyzer_connect_gen = int(getattr(self, "_analyzer_connect_gen", 0)) + 1
        try:
            # Non-blocking: must not wait on AnalyzerDriver._lock held by STA connect
            self._analyzer().abort_connecting(tr("autoconnect.cancel"))
            self._analyzer().set_connecting(False)
            self.analyzer_page.set_connecting(False)
        except Exception:
            log.debug("cancel analyzer connecting", exc_info=True)
        for page_name in ("relay_page", "motor_page", "ctd_page"):
            page = getattr(self, page_name, None)
            if page is not None and hasattr(page, "set_connecting"):
                try:
                    page.set_connecting(False)
                except Exception:
                    pass
        self.status_bar_widget.show_flash(tr("mw.cancel_wait"), ms=4000)
        self.statusBar().showMessage(tr("mw.cancel_wait_bar"), 5000)

    def _on_io_worker_isolated(self, channel: str, reason: str) -> None:
        log.error("I/O worker isolated: %s · %s", channel, reason)
        self.statusBar().showMessage(
            tr("mw.io_timeout").format(ch=channel), 12000
        )
        self.status_bar_widget.show_flash(tr("mw.io_timeout_flash").format(ch=channel), ms=10000)
        # Clear sticky UI / connect flags so the user can retry after hang-isolate
        if channel == "analyzer":
            self._analyzer_conn_inflight = False
            self._analyzer_connect_gen = int(getattr(self, "_analyzer_connect_gen", 0)) + 1
            try:
                drv = self._analyzer()
                if getattr(drv, "is_connecting", False):
                    drv.abort_connecting("I/O timeout isolated")
                drv.set_connecting(False)
            except Exception:
                log.debug("reset analyzer after isolate", exc_info=True)
            try:
                self.analyzer_page.set_connecting(False)
            except Exception:
                pass
        elif channel == "serial":
            for attr in ("_relay_conn_inflight", "_motor_conn_inflight", "_ctd_conn_inflight"):
                setattr(self, attr, False)
            for page_name in ("relay_page", "motor_page", "ctd_page"):
                page = getattr(self, page_name, None)
                if page is not None and hasattr(page, "set_connecting"):
                    try:
                        page.set_connecting(False)
                    except Exception:
                        pass
        if self._busy_mask_depth > 0:
            self._force_hide_busy_mask()

    def _deferred_mission_catch_up(self) -> None:
        try:
            n = self.mission_scheduler.catch_up_missed()
            if n:
                self.statusBar().showMessage(tr("mw.sched_catchup").format(n=n), 5000)
        except Exception:
            log.debug("deferred mission catch-up", exc_info=True)

    def _startup_port_scan(self) -> None:
        """No connectable setting.ini: fill COM combos only — never open instruments."""
        # Quiet scan: no fullscreen mask (looks like “connecting” and confuses operators)
        try:
            self._smart_match_ports(probe=False)
        except Exception:
            log.debug("startup port scan", exc_info=True)
        self.statusBar().showMessage(
            tr("mw.scanned_ports"),
            8000,
        )

    def _on_sim(self, checked: bool) -> None:
        self.hub.set_simulate(checked)
        self.statusBar().showMessage(tr("sim.enabled") if checked else tr("sim.disabled"))

    def _refresh_ports(self) -> None:
        self.status_bar_widget.set_refresh_busy(True)
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        try:
            self._smart_match_ports(probe=False)
        finally:
            self.status_bar_widget.set_refresh_busy(False)

    def _page_ports_refresh(self, page) -> None:
        """Page-local 刷新：显示 spinner，并执行智能选口。"""
        if hasattr(page, "set_refresh_busy"):
            page.set_refresh_busy(True)
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        try:
            self._smart_match_ports(probe=False)
        finally:
            if hasattr(page, "set_refresh_busy"):
                page.set_refresh_busy(False)

    def _on_tab_changed(self, index: int) -> None:
        key = _TAB_KEYS[index][0] if 0 <= index < len(_TAB_KEYS) else ""
        # 进入继电器页时重新最优选口（热插拔后 COM3 等）
        if key == "relay":
            if self._relay().status.conn == ConnState.DISCONNECTED:
                self._smart_match_ports(probe=False)
        # 数据页：可见时实时跟读 CSV；离开停表
        if hasattr(self, "data_page"):
            self.data_page.set_active(key == "data")

    def _occupied_ports(self, *, for_kind: str | None = None) -> set[str]:
        """Ports held by connected drivers.

        Motor and relay may share one RS485 COM (不同从站地址); when matching /
        auto-picking for either, do not treat the peer's port as unavailable.
        """
        used: set[str] = set()
        share = {DeviceId.MOTOR.value, DeviceId.RELAY.value}
        for did, drv in self.hub.drivers.items():
            if drv.status.conn in (ConnState.DISCONNECTED, ConnState.CONNECTING):
                continue
            if did == DeviceId.ANALYZER:
                hit = getattr(drv, "_last_hit", None)
                if hit is not None and hit.kind == "by_name" and hit.name:
                    used.add(hit.name.upper())
                continue
            ser = getattr(drv, "ser", None)
            port = ""
            if ser is not None and getattr(ser, "port", None):
                port = str(ser.port)
            elif getattr(drv, "port_name", None):
                port = str(drv.port_name)
            if not port:
                continue
            kind = did.value
            if for_kind in share and kind in share and kind != for_kind:
                # Peer on shared RS485 — allow selecting the same COM
                continue
            used.add(port.upper())
        return used

    def _prefer_shared_rs485_port(self, kind: str) -> str:
        """If the RS485 peer is already online, reuse its COM + baud."""
        peer_id = DeviceId.MOTOR if kind == "relay" else DeviceId.RELAY if kind == "motor" else None
        if peer_id is None:
            return ""
        peer = self.hub.get(peer_id)
        if peer.status.conn in (ConnState.DISCONNECTED, ConnState.CONNECTING):
            return ""
        port = (getattr(peer, "port_name", None) or getattr(getattr(peer, "ser", None), "port", None) or "")
        return str(port).strip()

    def _sync_baud_from_peer(self, kind: str, page) -> None:
        peer_id = DeviceId.MOTOR if kind == "relay" else DeviceId.RELAY if kind == "motor" else None
        if peer_id is None:
            return
        peer = self.hub.get(peer_id)
        if peer.status.conn in (ConnState.DISCONNECTED, ConnState.CONNECTING):
            return
        baud = int(getattr(peer, "baud", 0) or 0)
        if baud <= 0 or not hasattr(page, "baud"):
            return
        idx = page.baud.findData(baud)
        if idx >= 0:
            page.baud.setCurrentIndex(idx)
        else:
            page.baud.setEditText(str(baud))

    def _warn_shared_slave_clash(self, kind: str, port: str, slave: int) -> None:
        peer_id = DeviceId.MOTOR if kind == "relay" else DeviceId.RELAY
        peer = self.hub.get(peer_id)
        if peer.status.conn in (ConnState.DISCONNECTED, ConnState.CONNECTING):
            return
        peer_port = (getattr(peer, "port_name", "") or "").strip().upper()
        if not port or peer_port != port.strip().upper():
            return
        if int(getattr(peer, "slave", -1)) == int(slave):
            dialogs.sys_warn(
                self,
                tr("mw.slave_conflict"),
                informative=(
                    tr("mw.slave_conflict_msg").format(port=port, slave=slave)
                ),
            )

    def _smart_match_ports(self, *, probe: bool = False) -> None:
        """Refresh lists and uniquely assign best ports to each instrument page."""
        if probe:
            self.status_bar_widget.set_smart_busy(True)
            self._show_busy_mask(
                tr("mw.smart_match"),
                tr("mw.smart_match_busy"),
            )
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        occupied = self._occupied_ports()
        tips: list[str] = []
        detail_lines: list[str] = []
        try:
            try:
                matches = self.port_matcher.assign_best(occupied=occupied, probe=probe)
            except Exception as e:
                log.exception("smart match failed")
                msg = tr("mw.smart_match_failed") + f": {e}"
                self.statusBar().showMessage(msg, 5000)
                if probe:
                    self.status_bar_widget.show_flash(msg, ms=5000)
                    dialogs.sys_warn(self, tr("mw.smart_match_failed"), informative=str(e))
                return

            # Refresh each page preferring its match (or remembered)
            # Motor↔relay: if peer already online, prefer shared COM
            share_relay = self._prefer_shared_rs485_port("relay")
            share_motor = self._prefer_shared_rs485_port("motor")
            pref = {
                "analyzer": matches.get("analyzer").device if matches.get("analyzer") else self.port_matcher.remembered_device("analyzer"),
                "relay": share_relay
                or (matches.get("relay").device if matches.get("relay") else self.port_matcher.remembered_device("relay")),
                "motor": share_motor
                or (matches.get("motor").device if matches.get("motor") else self.port_matcher.remembered_device("motor")),
                "ctd": matches.get("ctd").device if matches.get("ctd") else self.port_matcher.remembered_device("ctd"),
            }
            self.analyzer_page.refresh_ports(preferred=pref["analyzer"])
            self.relay_page.refresh_ports(preferred=pref["relay"])
            self.motor_page.refresh_ports(preferred=pref["motor"])
            self.ctd_page.refresh_ports(preferred=pref["ctd"])
            if share_relay:
                self._sync_baud_from_peer("relay", self.relay_page)
            if share_motor:
                self._sync_baud_from_peer("motor", self.motor_page)

            name_map = {
                tr("device.analyzer"): tr("device.analyzer"),
                "relay": tr("device.relay"),
                "motor": tr("device.motor"),
                "ctd": "CTD",
            }
            for kind, m in matches.items():
                page = {
                    "analyzer": self.analyzer_page,
                    "relay": self.relay_page,
                    "motor": self.motor_page,
                    "ctd": self.ctd_page,
                }[kind]
                page.apply_smart_port(m.device, m.reason)
                label = name_map.get(kind, kind)
                tips.append(f"{label}→{m.device}")
                detail_lines.append(f"· {label}：{m.device}" + (f"（{m.reason}）" if m.reason else ""))
                if kind == "ctd" and m.baud:
                    try:
                        self.ctd_page.set_baud(int(m.baud))
                    except Exception:
                        pass
                if kind == "analyzer" and m.baud:
                    try:
                        self.analyzer_page.set_baud(int(m.baud))
                    except Exception:
                        pass

            if tips:
                mode = tr("mw.smart_mode_probe") if probe else tr("mw.smart_mode_heuristic")
                bar = tr("mw.smart_bar").format(mode=mode, tips=", ".join(tips))
                self.statusBar().showMessage(bar, 8000)
                if probe:
                    self.status_bar_widget.show_flash(tr("mw.smart_flashed").format(tips=", ".join(tips)), ms=6000)
                    # Hide match-busy mask before modal dialog so user can interact
                    self._hide_busy_mask()
                    self.status_bar_widget.set_smart_busy(False)
                    theme = self.theme.theme if self.theme else "dark"
                    action = dialogs.smart_match_dialog(
                        self,
                        lines=detail_lines,
                        theme=theme,
                        can_auto_connect=True,
                    )
                    if action == "auto":
                        self._auto_connect_matches(matches)
                    return
            else:
                empty = tr("mw.smart_no_port")
                self.statusBar().showMessage(empty, 5000)
                if probe:
                    self.status_bar_widget.show_flash(empty, ms=6000)
                    self._hide_busy_mask()
                    self.status_bar_widget.set_smart_busy(False)
                    theme = self.theme.theme if self.theme else "dark"
                    dialogs.smart_match_dialog(
                        self,
                        lines=[],
                        theme=theme,
                        can_auto_connect=False,
                    )
                    return
        finally:
            if probe and self._busy_mask_depth > 0:
                self._hide_busy_mask()
            if probe:
                self.status_bar_widget.set_smart_busy(False)

    def _auto_connect_matches(self, matches: dict) -> None:
        """Connect devices from smart-match results asynchronously (keeps UI alive)."""
        self._show_busy_mask(
            tr("mw.connect_devices"),
            tr("mw.connect_by_match"),
        )
        jobs: list[tuple[str, Callable[[Callable[[bool], None]], None]]] = []
        results: list[str] = []
        wanted: list[str] = []
        order = ("relay", "motor", "ctd", "analyzer")

        for kind in order:
            m = matches.get(kind)
            if m is None or not m.device:
                continue
            wanted.append(kind)

            if kind == "relay":
                if self._device_link_ok(DeviceId.RELAY):
                    results.append(tr("mw.relay_connected"))
                    continue
                port = self._prefer_shared_rs485_port("relay") or m.device
                baud = int(m.baud or 9600)
                if self._prefer_shared_rs485_port("relay"):
                    self._sync_baud_from_peer("relay", self.relay_page)
                    baud = int(self.relay_page._baud_value())
                slave = int(self.relay_page.slave.value())

                def make_relay(p=port, b=baud, s=slave):
                    def run(done: Callable[[bool], None]) -> None:
                        self._update_busy_mask(tr("mw.connect_devices"), tr("mw.connect_relay_mask").format(p=p))
                        self._relay_connect(p, b, s, silent=True, done=done)

                    return run

                jobs.append(("relay", make_relay()))
            elif kind == "motor":
                if self._device_link_ok(DeviceId.MOTOR):
                    results.append(tr("mw.motor_connected"))
                    continue
                port = self._prefer_shared_rs485_port("motor") or m.device
                baud = int(m.baud or 9600)
                if self._prefer_shared_rs485_port("motor"):
                    self._sync_baud_from_peer("motor", self.motor_page)
                    baud = int(self.motor_page._baud_value())
                slave = int(self.motor_page.slave.value())

                def make_motor(p=port, b=baud, s=slave):
                    def run(done: Callable[[bool], None]) -> None:
                        self._update_busy_mask(tr("mw.connect_devices"), tr("mw.connect_motor_mask").format(p=p))
                        self._motor_connect(p, b, s, silent=True, done=done)

                    return run

                jobs.append(("motor", make_motor()))
            elif kind == "ctd":
                if self._device_link_ok(DeviceId.CTD):
                    results.append(tr("mw.ctd_connected"))
                    continue
                baud = int(m.baud or self.ctd_page._baud_value())
                dev = m.device

                def make_ctd(p=dev, b=baud):
                    def run(done: Callable[[bool], None]) -> None:
                        self._update_busy_mask(tr("mw.connect_devices"), tr("mw.connect_ctd_mask").format(p=p))
                        self._ctd_connect(p, b, silent=True, done=done)

                    return run

                jobs.append(("ctd", make_ctd()))
            elif kind == "analyzer":
                if self._device_link_ok(DeviceId.ANALYZER):
                    results.append(tr("mw.analyzer_connected"))
                    continue
                dev = m.device

                def make_az(p=dev):
                    def run(done: Callable[[bool], None]) -> None:
                        self._update_busy_mask(tr("mw.connect_analyzer"), f"{p} …")
                        self._analyzer_connect(p, True, silent=True, done=done)

                    return run

                jobs.append(("analyzer", make_az()))

        labels = {
            "relay": tr("device.relay"),
            "motor": tr("device.motor"),
            "ctd": "CTD",
            "analyzer": tr("device.analyzer"),
        }

        def finish() -> None:
            self._hide_busy_mask()
            if results:
                self.status_bar_widget.show_flash(
                    tr("mw.autoconn_done").format(results=", ".join(results)), ms=8000
                )
                self.statusBar().showMessage(tr("mw.autoconn_done").format(results=", ".join(results)), 8000)
                dialogs.sys_info(
                    self,
                    tr("mw.autoconn_executed"),
                    informative="\n".join(f"· {r}" for r in results),
                )
            else:
                dialogs.sys_info(
                    self, tr("mw.already_connected"), informative=tr("mw.already_conn_info")
                )
            id_map = {
                "relay": DeviceId.RELAY,
                "motor": DeviceId.MOTOR,
                "ctd": DeviceId.CTD,
                "analyzer": DeviceId.ANALYZER,
            }
            all_ok = bool(wanted) and all(
                self._device_link_ok(id_map[k]) for k in wanted
            )
            if all_ok:
                self._save_connection_settings(quiet=True, source="智能匹配全部成功")
            elif wanted:
                self.statusBar().showMessage(
                    tr("mw.partial_failed"),
                    8000,
                )

        def step(i: int) -> None:
            if i >= len(jobs):
                finish()
                return
            kind, run = jobs[i]

            def after(ok: bool) -> None:
                m = matches.get(kind)
                port = m.device if m else ""
                results.append(
                    tr("mw.connect_failed_item").format(label=labels.get(kind, kind), port=port) if not ok else f"{labels.get(kind, kind)} {port}"
                )
                step(i + 1)

            try:
                run(after)
            except Exception as e:
                log.exception("auto connect %s", kind)
                results.append(f"{kind} failed: {e}")
                step(i + 1)

        if not jobs:
            finish()
            return
        step(0)

    def _remember_port(self, kind: str, port: str) -> None:
        if not port:
            return
        infos = {p.device.upper(): p for p in list_port_infos()}
        self.port_matcher.remember(kind, port, infos.get(port.upper()))

    # ---- setting.ini · save / silent reconnect ----
    def _device_link_ok(self, did: DeviceId) -> bool:
        st = self.hub.get(did).status.conn
        return st in (ConnState.ONLINE, ConnState.BUSY, ConnState.DEGRADED)

    def _set_combo_baud(self, combo, baud: int) -> None:
        baud = int(baud)
        idx = combo.findData(baud)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.setEditText(str(baud))

    def _collect_connection_profile(self) -> ConnectionProfile:
        retry = 3.0
        if self._boot_profile is not None:
            retry = float(self._boot_profile.retry_interval_s)

        def _port_of(page, drv) -> str:
            live = (getattr(drv, "port_name", None) or "").strip()
            if live:
                return live
            return (combo_selected_port(page.port) or "").strip()

        relay_port = _port_of(self.relay_page, self._relay())
        motor_port = _port_of(self.motor_page, self._motor())
        ctd_port = _port_of(self.ctd_page, self._ctd())
        az_name = self.analyzer_page.name.text().strip()
        az_com = combo_selected_port(self.analyzer_page.port) or ""
        hit = getattr(self._analyzer(), "_last_hit", None)
        if hit is not None and getattr(hit, "kind", "") == "by_name" and hit.name:
            az_com = hit.name
        az_target = az_name or az_com
        prev = self._boot_profile

        def _cfg(
            port: str,
            *,
            baud: int,
            slave: int = 0,
            name: str = "",
            prefer_com: bool = True,
            run_mode: str = "manual",
            prev_dev=None,
            with_slave: bool = False,
            with_name: bool = False,
            with_prefer: bool = False,
            with_run_mode: bool = False,
        ) -> DeviceConnectCfg:
            # UI 端口被刷新清空时，保留上次 setting.ini 中的启用项与端口，避免误关无人值守
            if not port and prev_dev is not None and getattr(prev_dev, "port", ""):
                port = str(prev_dev.port or "")
            if with_name and not name and prev_dev is not None:
                name = str(getattr(prev_dev, "name", "") or "")
            enabled = bool(port or name)
            if not enabled and prev_dev is not None:
                enabled = bool(getattr(prev_dev, "enabled", False))
            kw: dict = {"enabled": enabled, "port": port, "baud": baud}
            if with_slave:
                kw["slave"] = slave
            if with_name:
                kw["name"] = name
            if with_prefer:
                kw["prefer_com"] = prefer_com
            if with_run_mode:
                kw["run_mode"] = run_mode
            return DeviceConnectCfg(**kw)

        return ConnectionProfile(
            simulate=bool(self.status_bar_widget.chk_sim.isChecked()),
            retry_interval_s=retry,
            relay=_cfg(
                relay_port,
                baud=int(self.relay_page._baud_value()),
                slave=int(self.relay_page.slave.value()),
                prev_dev=prev.relay if prev else None,
                with_slave=True,
            ),
            motor=_cfg(
                motor_port,
                baud=int(self.motor_page._baud_value()),
                slave=int(self.motor_page.slave.value()),
                prev_dev=prev.motor if prev else None,
                with_slave=True,
            ),
            ctd=_cfg(
                ctd_port,
                baud=int(self.ctd_page._baud_value()),
                run_mode=str(self.ctd_page.run_mode_value() or "manual"),
                prev_dev=prev.ctd if prev else None,
                with_run_mode=True,
            ),
            analyzer=_cfg(
                az_com,
                baud=int(self.analyzer_page.baud_value()),
                name=az_name,
                prefer_com=int(self.analyzer_page.prefer.currentIndex()) == 0,
                prev_dev=prev.analyzer if prev else None,
                with_name=True,
                with_prefer=True,
            ),
        )

    def _apply_connection_profile(self, profile: ConnectionProfile) -> None:
        self.status_bar_widget.chk_sim.blockSignals(True)
        self.status_bar_widget.chk_sim.setChecked(bool(profile.simulate))
        self.status_bar_widget.chk_sim.blockSignals(False)
        self.settings.simulate = bool(profile.simulate)
        self.hub.set_simulate(bool(profile.simulate))

        if profile.relay.port:
            self.relay_page.refresh_ports(preferred=profile.relay.port)
            self.relay_page.apply_smart_port(profile.relay.port, SETTINGS_FILENAME)
            self._set_combo_baud(self.relay_page.baud, profile.relay.baud)
            self.relay_page.slave.setValue(int(profile.relay.slave))
        if profile.motor.port:
            self.motor_page.refresh_ports(preferred=profile.motor.port)
            self.motor_page.apply_smart_port(profile.motor.port, SETTINGS_FILENAME)
            self._set_combo_baud(self.motor_page.baud, profile.motor.baud)
            self.motor_page.slave.setValue(int(profile.motor.slave))
        if profile.ctd.port:
            self.ctd_page.refresh_ports(preferred=profile.ctd.port)
            self.ctd_page.apply_smart_port(
                profile.ctd.port, SETTINGS_FILENAME, baud=int(profile.ctd.baud or 115200)
            )
        elif profile.ctd.baud:
            self.ctd_page.set_baud(int(profile.ctd.baud))
        self.ctd_page.set_run_mode(getattr(profile.ctd, "run_mode", "manual") or "manual")
        az = profile.analyzer
        if az.port:
            self.analyzer_page.refresh_ports(preferred=az.port)
            self.analyzer_page.apply_smart_port(
                az.port, SETTINGS_FILENAME, baud=int(az.baud or 115200)
            )
        elif az.baud:
            self.analyzer_page.set_baud(int(az.baud))
        if az.name:
            self.analyzer_page.name.setText(az.name)
        self.analyzer_page.prefer.setCurrentIndex(0 if bool(az.prefer_com) else 1)

    def _save_connection_settings(self, *, quiet: bool = False, source: str = "") -> bool:
        try:
            profile = self._collect_connection_profile()
            save_connection_profile(self._settings_ini, profile)
            self._boot_profile = profile
            msg = f"Written to {SETTINGS_FILENAME}"
            if source:
                msg += f"（{source}）"
            kinds = profile.enabled_kinds()
            detail = ", ".join(kinds) if kinds else tr("mw.settings_no_device")
            if quiet:
                self.status_bar_widget.show_flash(msg + " · " + detail, ms=6000)
                self.statusBar().showMessage(msg + " · " + detail, 6000)
            else:
                dialogs.sys_info(
                    self,
                    tr("mw.settings_saved"),
                    informative=tr("mw.settings_saved_info").format(msg=msg, path=self._settings_ini, detail=detail),
                )
            return True
        except Exception as e:
            log.exception("save settings")
            if not quiet:
                dialogs.sys_warn(self, tr("mw.settings_failed"), informative=str(e))
            else:
                self.statusBar().showMessage(tr("mw.settings_failed_bar").format(e=e), 8000)
            return False

    def _on_save_settings_clicked(self) -> None:
        self._save_connection_settings(quiet=False, source="手动保存")

    def _disconnect_all_clicked(self) -> None:
        if not dialogs.sys_ask(self, tr("mw.disconnect_confirm")):
            return
        self._stop_silent_reconnect()
        self._ctd_timer.stop()
        self._motor_timer.stop()
        self._analyzer_timer.stop()
        self._analyzer_method = ""
        self.analyzer_page.set_running(False)
        self.data_recorder.close_analyzer(status="interrupted")
        # 清除连接中标志，避免断连后 UI 永久卡在「连接中」
        for attr in (
            "_relay_conn_inflight",
            "_motor_conn_inflight",
            "_ctd_conn_inflight",
            "_analyzer_conn_inflight",
        ):
            setattr(self, attr, False)
        self._analyzer_connect_gen = int(getattr(self, "_analyzer_connect_gen", 0)) + 1
        try:
            self.relay_page.set_connecting(False)
            self.motor_page.set_connecting(False)
            self.ctd_page.set_connecting(False)
            self.analyzer_page.set_connecting(False)
        except Exception:
            pass
        try:
            az = self._analyzer()
            if hasattr(az, "abort_connecting"):
                az.abort_connecting("断开全部")
            az.set_connecting(False)
        except Exception:
            pass

        def work_serial() -> None:
            for did in (DeviceId.RELAY, DeviceId.MOTOR, DeviceId.CTD):
                try:
                    self.hub.get(did).disconnect()
                except Exception as e:
                    log.warning("disconnect %s: %s", did, e)

        def work_az() -> None:
            try:
                self.hub.get(DeviceId.ANALYZER).disconnect()
            except Exception as e:
                log.warning("disconnect analyzer: %s", e)

        def finish(_r=None) -> None:
            for did in DeviceId:
                bus.status_changed.emit(did.value, self.hub.get(did).status)

        def after_serial(_r: object) -> None:
            self.device_io.submit_estop_analyzer(work_az, on_ok=finish, on_err=lambda m: finish(), name="estop.disconnect_all.az")

        self.device_io.submit_estop_serial(
            work_serial, on_ok=after_serial, on_err=lambda m: after_serial(None), name="estop.disconnect_all.serial"
        )

    def _stop_silent_reconnect(self) -> None:
        self._silent_reconnect = False
        self._reconnect_timer.stop()

    def _start_silent_autoconnect(self) -> None:
        profile = self._boot_profile or load_connection_profile(self._settings_ini)
        if profile is None or not profile.connectable_kinds():
            if profile is not None and profile.enabled_kinds():
                log.warning(
                    "silent autoconnect aborted: enabled=%s but no port/name configured",
                    profile.enabled_kinds(),
                )
                self.statusBar().showMessage(
                    tr("mw.port_no_port_warn").format(ini=SETTINGS_FILENAME),
                    8000,
                )
            return
        self._boot_profile = profile
        self._apply_connection_profile(profile)
        self._silent_reconnect = True
        kinds = "、".join(profile.connectable_kinds())
        self.status_bar_widget.show_flash(
            tr("autoconnect.analyzer"),
            ms=0,
        )
        self.statusBar().showMessage(
            tr("autoconnect.start") + f" ({kinds})…", 0
        )
        # No fullscreen busy mask on silent boot — keeps UI usable while COM/CSStudio retries
        self._silent_reconnect_tick(use_mask=False)

    def _silent_reconnect_tick(self, *, use_mask: bool = False) -> None:
        if not self._silent_reconnect or self._silent_chain_busy:
            return
        profile = self._boot_profile
        if profile is None:
            self._stop_silent_reconnect()
            return
        # Connect still in flight — keep timer alive so we resume after it finishes
        if self._analyzer().is_connecting or getattr(self, "_analyzer_conn_inflight", False):
            if not self._reconnect_timer.isActive():
                self._reconnect_timer.start()
            return

        jobs: list[Callable[[Callable[[bool], None]], None]] = []
        if profile.relay.enabled and not self._device_link_ok(DeviceId.RELAY):
            p, b, s = profile.relay.port, int(profile.relay.baud), int(profile.relay.slave)
            if not str(p or "").strip():
                log.warning("静默连接跳过继电器：setting.ini 未指定 port")
            else:

                def run_relay(done: Callable[[bool], None], pp=p, bb=b, ss=s) -> None:
                    if use_mask:
                        self._update_busy_mask(tr("mw.connect_devices"), tr("mw.connect_relay_mask").format(p=pp))
                    self._relay_connect(pp, bb, ss, silent=True, done=done)

                jobs.append(run_relay)
        if profile.motor.enabled and not self._device_link_ok(DeviceId.MOTOR):
            p, b, s = profile.motor.port, int(profile.motor.baud), int(profile.motor.slave)
            if not str(p or "").strip():
                log.warning("静默连接跳过电机：setting.ini 未指定 port")
            else:

                def run_motor(done: Callable[[bool], None], pp=p, bb=b, ss=s) -> None:
                    if use_mask:
                        self._update_busy_mask(tr("mw.connect_devices"), tr("mw.connect_motor_mask").format(p=pp))
                    self._motor_connect(pp, bb, ss, silent=True, done=done)

                jobs.append(run_motor)
        if profile.ctd.enabled and not self._device_link_ok(DeviceId.CTD):
            p, b = profile.ctd.port, int(profile.ctd.baud)
            if not str(p or "").strip():
                log.warning("静默连接跳过 CTD：setting.ini 未指定 port")
            else:

                def run_ctd(done: Callable[[bool], None], pp=p, bb=b) -> None:
                    if use_mask:
                        self._update_busy_mask(tr("mw.connect_devices"), tr("mw.connect_ctd_mask").format(p=pp))
                    self._ctd_connect(pp, bb, silent=True, done=done)

                jobs.append(run_ctd)
        if profile.analyzer.enabled and not self._device_link_ok(DeviceId.ANALYZER):
            target = (profile.analyzer.name or profile.analyzer.port or "").strip()
            prefer = bool(profile.analyzer.prefer_com)
            if not target:
                log.warning("静默连接跳过电化学：setting.ini 未指定 name/port")
            else:

                def run_az(done: Callable[[bool], None], t=target, pref=prefer) -> None:
                    if use_mask:
                        self._update_busy_mask(
                            tr("mw.connect_analyzer"),
                            f"Target: {t}\nPlease wait…",
                        )
                    self.statusBar().showMessage(
                        tr("autoconnect.analyzer"), 0
                    )
                    self._analyzer_connect(t, pref, silent=True, done=done)

                jobs.append(run_az)

        if not jobs:
            still = [
                k
                for k in profile.connectable_kinds()
                if not self._device_link_ok(
                    {
                        "relay": DeviceId.RELAY,
                        "motor": DeviceId.MOTOR,
                        "ctd": DeviceId.CTD,
                        "analyzer": DeviceId.ANALYZER,
                    }[k]
                )
            ]
            if not still:
                self._stop_silent_reconnect()
                enabled_only = [
                    k for k in profile.enabled_kinds() if k not in profile.connectable_kinds()
                ]
                if enabled_only:
                    self.status_bar_widget.show_flash(
                        tr("autoconnect.some_skip"),
                        ms=10000,
                    )
                    self.statusBar().showMessage(
                        f"{SETTINGS_FILENAME} some devices enabled but no port/name, skipped",
                        10000,
                    )
                else:
                    self.status_bar_widget.show_flash(
                        tr("autoconnect.all_done"), ms=8000
                    )
                    self.statusBar().showMessage(
                        tr("autoconnect.all_done"), 8000
                    )
                    self._maybe_start_ctd_auto_monitor()
            elif not self._reconnect_timer.isActive():
                self._reconnect_timer.start()
            return

        if use_mask:
            kinds = "、".join(profile.connectable_kinds())
            self._show_busy_mask(
                tr("mw.connect_init_mask"),
                tr("mw.connect_init_body").format(ini=SETTINGS_FILENAME, kinds=kinds)

            )

        self._silent_chain_busy = True

        def finish() -> None:
            self._silent_chain_busy = False
            if use_mask:
                self._force_hide_busy_mask()
            still = [
                k
                for k in profile.connectable_kinds()
                if not self._device_link_ok(
                    {
                        "relay": DeviceId.RELAY,
                        "motor": DeviceId.MOTOR,
                        "ctd": DeviceId.CTD,
                        "analyzer": DeviceId.ANALYZER,
                    }[k]
                )
            ]
            if not still:
                self._stop_silent_reconnect()
                self.status_bar_widget.show_flash(
                    tr("autoconnect.all_done"), ms=8000
                )
                self.statusBar().showMessage(
                    tr("autoconnect.all_done"), 8000
                )
                self._maybe_start_ctd_auto_monitor()
                return
            self.status_bar_widget.show_flash(
                tr("mw.silent_reconnect") + ": " + ", ".join(still), ms=0
            )
            if not self._reconnect_timer.isActive():
                self._reconnect_timer.start()

        def step(i: int) -> None:
            if not self._silent_reconnect:
                self._silent_chain_busy = False
                if use_mask:
                    self._force_hide_busy_mask()
                return
            if i >= len(jobs):
                finish()
                return
            jobs[i](lambda _ok: step(i + 1))

        step(0)

    def _on_status(self, device_id: str, st) -> None:
        self.status_bar_widget.update_status(device_id, st)
        self.overview.update_status(device_id, st)
        # 连接按钮：成功后主色，断开/失败后恢复普通样式
        page = {
            "analyzer": self.analyzer_page,
            "motor": self.motor_page,
            "relay": self.relay_page,
            "ctd": self.ctd_page,
        }.get(device_id)
        if page is not None and hasattr(page, "set_link_active"):
            linked = st.conn in (ConnState.ONLINE, ConnState.BUSY, ConnState.DEGRADED)
            page.set_link_active(linked)
        # 深水电机页：健康探测（设置地址心跳）结果同步到「当前状态」面板
        if device_id == "motor":
            try:
                self.motor_page.update_live_status(self._motor().snapshot())
            except Exception as e:
                log.debug("motor status ui: %s", e)
        # 运行状态落盘 data/logs（健康探测 / 连接变化）
        try:
            self.data_recorder.append_device_status(
                device=device_id,
                conn=getattr(st.conn, "value", str(st.conn)),
                work=getattr(st.work, "value", str(st.work)),
                latency_ms=st.latency_ms,
                message=str(st.message or ""),
            )
        except Exception as e:
            log.warning("status log: %s", e)

    def _disc(self, did: DeviceId) -> None:
        if did == DeviceId.CTD:
            self._ctd_timer.stop()
            self.ctd_page.set_monitor_active(False)
            self.data_recorder.close_ctd_monitor(status="interrupted")
        if did == DeviceId.MOTOR:
            self._motor_timer.stop()
            self.data_recorder.close_motor(status="complete")
        if did == DeviceId.RELAY:
            self.data_recorder.close_relay(status="complete")
        if did == DeviceId.ANALYZER:
            if self._analyzer().is_connecting:
                dialogs.sys_info(
                    self,
                    tr("mw.wait_analyzer"),
                    informative=tr("mw.wait_analyzer_info"),
                )
                return
            self._analyzer_timer.stop()
            self._analyzer_method = ""
            self.analyzer_page.set_running(False)
            self.data_recorder.close_analyzer(status="interrupted")

        drv = self.hub.get(did)

        def work() -> None:
            drv.disconnect()

        def on_ok(_r: object) -> None:
            bus.status_changed.emit(did.value, drv.status)
            if did == DeviceId.MOTOR:
                self.motor_page.update_live_status(self._motor().snapshot())

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.disconnect_failed"), informative=msg)

        if did == DeviceId.ANALYZER:
            self.device_io.submit_estop_analyzer(work, on_ok=on_ok, on_err=on_err, name="estop.disc.analyzer")
        else:
            self.device_io.submit_estop_serial(work, on_ok=on_ok, on_err=on_err, name="estop.disc.serial")

    # ---- relay ----
    def _relay(self) -> RelayDriver:
        return self.hub.get(DeviceId.RELAY)  # type: ignore

    def _relay_connect(
        self,
        port: str,
        baud: int,
        slave: int,
        *,
        silent: bool = False,
        done: Callable[[bool], None] | None = None,
    ) -> None:
        if getattr(self, "_relay_conn_inflight", False):
            if done:
                done(False)
            return
        self._relay_conn_inflight = True
        if not silent:
            self.relay_page.set_connecting(True)
        if not port:
            if silent:
                log.warning("继电器静默连接跳过：未指定端口")
                self._relay_conn_inflight = False
                self.relay_page.set_connecting(False)
                if done:
                    done(False)
                return
            shared = self._prefer_shared_rs485_port("relay")
            if shared:
                port = shared
                self._sync_baud_from_peer("relay", self.relay_page)
                baud = int(self.relay_page._baud_value())
                self.relay_page.apply_smart_port(port, tr("mw.relay_smart_port"))
            else:
                m = self.port_matcher.best_for(
                    "relay", occupied=self._occupied_ports(for_kind="relay")
                )
                if m:
                    port = m.device
                    self.relay_page.apply_smart_port(port, m.reason)
        if not silent:
            self._warn_shared_slave_clash("relay", port, slave)

        port_f, baud_f, slave_f = port, baud, slave
        drv = self._relay()

        def work() -> list:
            drv.connect(port=port_f, baud=baud_f, slave=slave_f)
            try:
                return list(drv.refresh_status())
            except Exception:
                return [0] * 32

        def on_ok(states: object) -> None:
            self._relay_conn_inflight = False
            self.relay_page.set_connecting(False)
            self._remember_port("relay", port_f)
            self.relay_page.set_states(list(states) if states else [0] * 32)
            bus.status_changed.emit(DeviceId.RELAY.value, drv.status)
            try:
                self.data_recorder.start_relay(
                    port=getattr(drv, "port_name", "") or port_f,
                    slave=int(getattr(drv, "slave", slave_f) or slave_f),
                )
                self._record_relay("connect")
            except Exception as e:
                log.warning("relay record start: %s", e)
            ok = self._device_link_ok(DeviceId.RELAY)
            if done:
                done(ok)

        def on_err(msg: str) -> None:
            self._relay_conn_inflight = False
            self.relay_page.set_connecting(False)
            log.warning("relay connect: %s", msg)
            if not silent:
                dialogs.sys_warn(self, tr("mw.relay_conn_failed"), informative=msg)
            if done:
                done(False)

        self.device_io.submit_serial(
            work,
            on_ok=on_ok,
            on_err=on_err,
            name="relay.connect",
            priority=PRIORITY_CONNECT,
            timeout_s=45.0,
        )

    def _relay_channel(self, ch: int, cmd: int, delay: int) -> None:
        drv = self._relay()

        def work() -> None:
            drv.control(ch, cmd, delay)

        def on_ok(_r: object) -> None:
            self.relay_page.set_states(drv.channel_state)
            bus.status_changed.emit(DeviceId.RELAY.value, drv.status)
            from app.drivers.relay import CMD_CLOSE, CMD_OPEN

            ev = "open" if cmd == CMD_OPEN else ("close" if cmd == CMD_CLOSE else f"cmd_{cmd}")
            self._record_relay(ev)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.ctrl_failed"), informative=msg)

        self.device_io.submit_serial(
            work,
            on_ok=on_ok,
            on_err=on_err,
            name="relay.control",
            priority=PRIORITY_CONTROL,
            timeout_s=15.0,
        )

    def _relay_all(self, cmd: int) -> None:
        drv = self._relay()

        def work() -> None:
            drv.control(0, cmd, 0)

        def on_ok(_r: object) -> None:
            self.relay_page.set_states(drv.channel_state)
            from app.drivers.relay import CMD_ALL_CLOSE, CMD_ALL_OPEN

            ev = (
                "all_open"
                if cmd == CMD_ALL_OPEN
                else ("all_close" if cmd == CMD_ALL_CLOSE else f"cmd_{cmd}")
            )
            self._record_relay(ev)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.ctrl_failed"), informative=msg)

        self.device_io.submit_serial(
            work,
            on_ok=on_ok,
            on_err=on_err,
            name="relay.all",
            priority=PRIORITY_CONTROL,
            timeout_s=15.0,
        )

    def _relay_refresh(self) -> None:
        drv = self._relay()

        def work() -> list:
            return list(drv.refresh_status())

        def on_ok(states: object) -> None:
            self.relay_page.set_states(list(states) if states else [])
            self._record_relay("refresh")

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.refresh_failed"), informative=msg)

        self.device_io.submit_serial(
            work,
            on_ok=on_ok,
            on_err=on_err,
            name="relay.refresh",
            priority=PRIORITY_CONTROL,
            timeout_s=15.0,
        )

    def _record_relay(self, event: str) -> None:
        """Append one relay channel snapshot row (starts session if needed)."""
        try:
            drv = self._relay()
            if self.data_recorder.relay is None:
                self.data_recorder.start_relay(
                    port=getattr(drv, "port_name", "") or "",
                    slave=int(getattr(drv, "slave", 0) or 0),
                )
            st = drv.status
            self.data_recorder.append_relay(
                event=event,
                channel_state=list(getattr(drv, "channel_state", []) or []),
                status=getattr(st.conn, "value", str(st.conn)),
                slave=int(getattr(drv, "slave", 0) or 0),
                port=str(getattr(drv, "port_name", "") or ""),
                message=str(st.message or ""),
            )
        except Exception as e:
            log.warning("relay record: %s", e)

    # ---- motor ----
    def _motor(self) -> MotorDriver:
        return self.hub.get(DeviceId.MOTOR)  # type: ignore

    def _motor_connect(
        self,
        port: str,
        baud: int,
        slave: int,
        *,
        silent: bool = False,
        done: Callable[[bool], None] | None = None,
    ) -> None:
        if getattr(self, "_motor_conn_inflight", False):
            if done:
                done(False)
            return
        self._motor_conn_inflight = True
        if not silent:
            self.motor_page.set_connecting(True)
        if not port:
            if silent:
                log.warning("电机静默连接跳过：未指定端口")
                self._motor_conn_inflight = False
                self.motor_page.set_connecting(False)
                if done:
                    done(False)
                return
            shared = self._prefer_shared_rs485_port("motor")
            if shared:
                port = shared
                self._sync_baud_from_peer("motor", self.motor_page)
                baud = int(self.motor_page._baud_value())
                self.motor_page.apply_smart_port(port, tr("mw.motor_smart_port"))
            else:
                m = self.port_matcher.best_for(
                    "motor", occupied=self._occupied_ports(for_kind="motor")
                )
                if m:
                    port = m.device
                    self.motor_page.apply_smart_port(port, m.reason)
        if not silent:
            self._warn_shared_slave_clash("motor", port, slave)

        port_f, baud_f, slave_f = port, baud, slave
        drv = self._motor()

        def work() -> object:
            drv.connect(port=port_f, baud=baud_f, slave=slave_f)
            return drv.snapshot()

        def on_ok(snap: object) -> None:
            self._motor_conn_inflight = False
            self.motor_page.set_connecting(False)
            self._remember_port("motor", port_f)
            try:
                path = self.data_recorder.start_motor(port=port_f, slave=slave_f)
                self.data_recorder.append_motor(snap, event="connect")
                self.motor_page.update_live_status(snap)
                self._motor_timer.start()
                bus.status_changed.emit(DeviceId.MOTOR.value, drv.status)
                if not silent:
                    self.statusBar().showMessage(tr("mw.motor_state_saved").format(name=path.name), 5000)
            except Exception as e:
                log.warning("motor post-connect: %s", e)
            if done:
                done(self._device_link_ok(DeviceId.MOTOR))

        def on_err(msg: str) -> None:
            self._motor_conn_inflight = False
            self.motor_page.set_connecting(False)
            self._motor_timer.stop()
            self.data_recorder.close_motor(status="interrupted")
            log.warning("motor connect: %s", msg)
            if not silent:
                dialogs.sys_warn(self, tr("mw.motor_conn_failed"), informative=msg)
            if done:
                done(False)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="motor.connect", priority=PRIORITY_CONNECT, timeout_s=45.0)

    def _motor_speed(self, rpm: float) -> None:
        drv = self._motor()

        def work() -> object:
            drv.set_speed_rpm(rpm)
            return drv.snapshot()

        def on_ok(snap: object) -> None:
            self.motor_page.update_live_status(snap)
            self.data_recorder.append_motor(snap, event="set_speed")
            bus.status_changed.emit(DeviceId.MOTOR.value, drv.status)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.motor_speed_failed"), informative=msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="motor.speed", priority=PRIORITY_CONTROL, timeout_s=20.0)

    def _motor_move(self, deg: float, fwd: bool) -> None:
        drv = self._motor()

        def work() -> object:
            drv.move_degrees(deg, fwd)
            return drv.snapshot()

        def on_ok(snap: object) -> None:
            self.motor_page.update_live_status(snap)
            self.data_recorder.append_motor(
                snap, event="move_fwd" if fwd else "move_rev"
            )
            bus.status_changed.emit(DeviceId.MOTOR.value, drv.status)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.motor_move_failed"), informative=msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="motor.move", priority=PRIORITY_CONTROL, timeout_s=30.0)

    def _motor_stop(self) -> None:
        drv = self._motor()

        def work() -> object:
            drv.stop()
            return drv.snapshot()

        def on_ok(snap: object) -> None:
            self.motor_page.update_live_status(snap)
            self.data_recorder.append_motor(snap, event="stop")
            bus.status_changed.emit(DeviceId.MOTOR.value, drv.status)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.motor_stop_failed"), informative=msg)

        self.device_io.submit_estop_serial(work, on_ok=on_ok, on_err=on_err, name="estop.motor")

    def _motor_refresh_status(self) -> None:
        drv = self._motor()

        def work() -> object:
            # 主动走「设置电机地址」心跳，再取指令态快照
            drv.health_check()
            return drv.snapshot()

        def on_ok(snap: object) -> None:
            self.motor_page.update_live_status(snap)
            bus.status_changed.emit(DeviceId.MOTOR.value, drv.status)
            self.statusBar().showMessage(tr("mw.motor_state_refreshed"), 2500)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.motor_state_failed"), informative=msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="motor.refresh", priority=PRIORITY_CONTROL, timeout_s=15.0)

    def _poll_motor_status(self) -> None:
        if self._motor_poll_busy:
            return
        drv = self._motor()
        if drv.status.conn == ConnState.DISCONNECTED:
            self._motor_timer.stop()
            self.data_recorder.close_motor(status="interrupted")
            self.motor_page.update_live_status(drv.snapshot())
            return
        self._motor_poll_busy = True

        def work() -> object:
            return drv.snapshot()

        def on_ok(snap: object) -> None:
            self._motor_poll_busy = False
            try:
                self.motor_page.update_live_status(snap)
                row = snap if isinstance(snap, dict) else {}
                if self.data_recorder.motor is None and self._device_link_ok(
                    DeviceId.MOTOR
                ):
                    self.data_recorder.start_motor(
                        port=str(row.get("port") or getattr(drv, "port_name", "") or ""),
                        slave=int(row.get("slave") or getattr(drv, "slave", 0) or 0),
                    )
                if isinstance(snap, dict):
                    self.data_recorder.append_motor(snap, event="sample")
            except Exception as e:
                log.debug("motor poll ui: %s", e)

        def on_err(msg: str) -> None:
            self._motor_poll_busy = False
            log.debug("motor poll: %s", msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="motor.poll", priority=PRIORITY_POLL, timeout_s=5.0, coalesce_key="poll:motor")

    # ---- ctd ----
    def _ctd(self) -> CtdDriver:
        return self.hub.get(DeviceId.CTD)  # type: ignore

    def _ctd_connect(
        self,
        port: str,
        baud: int,
        *,
        silent: bool = False,
        done: Callable[[bool], None] | None = None,
    ) -> None:
        if getattr(self, "_ctd_conn_inflight", False):
            if done:
                done(False)
            return
        self._ctd_conn_inflight = True
        if not silent:
            self.ctd_page.set_connecting(True)
        if not port:
            if silent:
                log.warning("CTD 静默连接跳过：未指定端口")
                self._ctd_conn_inflight = False
                self.ctd_page.set_connecting(False)
                if done:
                    done(False)
                return
            m = self.port_matcher.best_for("ctd", occupied=self._occupied_ports())
            if m:
                port = m.device
                if m.baud:
                    baud = m.baud
                self.ctd_page.apply_smart_port(port, m.reason)
        port_f, baud_f = port, baud
        drv = self._ctd()

        def work() -> None:
            drv.connect(port=port_f, baud=baud_f)

        def on_ok(_r: object) -> None:
            self._ctd_conn_inflight = False
            self.ctd_page.set_connecting(False)
            self._remember_port("ctd", port_f)
            bus.status_changed.emit(DeviceId.CTD.value, drv.status)
            if self._device_link_ok(DeviceId.CTD):
                self._maybe_start_ctd_auto_monitor()
            if done:
                done(self._device_link_ok(DeviceId.CTD))

        def on_err(msg: str) -> None:
            self._ctd_conn_inflight = False
            self.ctd_page.set_connecting(False)
            log.warning("ctd connect: %s", msg)
            if not silent:
                dialogs.sys_warn(self, tr("mw.ctd_conn_failed"), informative=msg)
            if done:
                done(False)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="ctd.connect", priority=PRIORITY_CONNECT, timeout_s=45.0)

    def _ctd_on_run_mode_changed(self, mode: str) -> None:
        mode = str(mode or "manual").strip().lower()
        self._save_connection_settings(quiet=True, source="CTD 运行模式")
        if mode == "auto":
            self._maybe_start_ctd_auto_monitor()
        else:
            # Leaving auto: stop MONITOR if running
            if getattr(self.ctd_page, "_monitor_active", False) or self._ctd_timer.isActive():
                self._ctd_mon_stop()

    def _maybe_start_ctd_auto_monitor(self) -> None:
        """If CTD run_mode=auto and linked, start MONITOR + CSV under data/.../ctd."""
        try:
            if self.ctd_page.run_mode_value() != "auto":
                return
            if not self._device_link_ok(DeviceId.CTD):
                return
            if getattr(self.ctd_page, "_monitor_active", False) or self._ctd_timer.isActive():
                return
            if (
                getattr(self, "data_recorder", None) is not None
                and self.data_recorder.ctd_monitor is not None
            ):
                return
            log.info("CTD auto run_mode → start MONITOR")
            self._ctd_mon_start()
        except Exception as e:
            log.warning("CTD auto MONITOR: %s", e)

    def _ctd_scan(self) -> None:
        drv = self._ctd()

        def work() -> tuple:
            text = drv.scan()
            return text, drv.display_scan(), drv.last_scan

        def on_ok(result: object) -> None:
            text, scan, last = result  # type: ignore[misc]
            self.ctd_page.append_term(text)
            self.ctd_page.set_scan(scan)
            if scan:
                self.data_recorder.append_ctd_scan_dict(last, to_monitor=False)
                self.statusBar().showMessage(
                    tr("mw.ctd_scan_saved").format(dir=self.data_recorder.device_dir('ctd')), 4000
                )

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.ctd_scan_failed"), informative=msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="ctd.scan", priority=PRIORITY_CONTROL, timeout_s=30.0)

    def _ctd_mon_start(self) -> None:
        drv = self._ctd()
        try:
            path = self.data_recorder.start_ctd_monitor()
        except Exception as e:
            dialogs.sys_warn(self, tr("mw.ctd_mon_failed"), informative=str(e))
            return

        def work() -> None:
            drv.start_monitor()

        def on_ok(_r: object) -> None:
            self._ctd_timer.start()
            self.ctd_page.set_monitor_active(True)
            bus.status_changed.emit(DeviceId.CTD.value, drv.status)
            self.statusBar().showMessage(tr("mw.ctd_mon_saved").format(name=path.name), 5000)

        def on_err(msg: str) -> None:
            self.data_recorder.close_ctd_monitor(status="interrupted")
            self.ctd_page.set_monitor_active(False)
            dialogs.sys_warn(self, tr("mw.ctd_mon_failed"), informative=msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="ctd.mon_start", priority=PRIORITY_CONTROL, timeout_s=20.0)

    def _ctd_mon_stop(self) -> None:
        self._ctd_timer.stop()
        drv = self._ctd()

        def work() -> None:
            drv.stop_monitor()

        def on_ok(_r: object) -> None:
            bus.status_changed.emit(DeviceId.CTD.value, drv.status)
            self.ctd_page.set_monitor_active(False)
            self.data_recorder.close_ctd_monitor(status="complete")

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.ctd_stop_failed"), informative=msg)
            self.ctd_page.set_monitor_active(False)
            self.data_recorder.close_ctd_monitor(status="complete")

        self.device_io.submit_estop_serial(work, on_ok=on_ok, on_err=on_err, name="estop.ctd.mon_stop")

    def _ctd_cmd(self, cmd: str) -> None:
        if not cmd:
            return
        drv = self._ctd()

        def work() -> str:
            return str(drv.send_command(cmd) or "")

        def on_ok(text: object) -> None:
            self.ctd_page.append_term(f"> {cmd}\n{text}")

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.ctd_cmd_failed"), informative=msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="ctd.cmd", priority=PRIORITY_CONTROL, timeout_s=20.0)

    def _poll_ctd_stream(self) -> None:
        if self._ctd_poll_busy:
            return
        self._ctd_poll_busy = True
        drv = self._ctd()

        def work() -> tuple:
            text = drv.read_monitor_chunk()
            return text, drv.last_scan, drv.display_scan()

        def on_ok(result: object) -> None:
            self._ctd_poll_busy = False
            try:
                _text, scan, display = result  # type: ignore[misc]
                # Do not append MONITOR stream into the CLI pane — left table + CSV
                # already carry live/history data; dumping would grow UI forever.
                if scan:
                    self.ctd_page.set_scan(display)
                    self.data_recorder.append_ctd_scan_dict(scan, to_monitor=True)
            except Exception as e:
                log.debug("ctd stream ui: %s", e)

        def on_err(msg: str) -> None:
            self._ctd_poll_busy = False
            log.debug("ctd stream: %s", msg)

        self.device_io.submit_serial(work, on_ok=on_ok, on_err=on_err, name="ctd.poll", priority=PRIORITY_POLL, timeout_s=4.0, coalesce_key="poll:ctd")

    # ---- analyzer（电化学） ----
    def _analyzer(self) -> AnalyzerDriver:
        return self.hub.get(DeviceId.ANALYZER)  # type: ignore

    def _analyzer_connect(
        self,
        name: str,
        prefer_com: bool,
        *,
        silent: bool = False,
        done: Callable[[bool], None] | None = None,
    ) -> None:
        # CSStudio6Lib is STA ActiveX — all COM calls go through AnalyzerSta worker.
        if self._analyzer().is_connecting or getattr(self, "_analyzer_conn_inflight", False):
            if not silent:
                # Keep page spinner in sync if a prior attempt left UI out of date
                self.analyzer_page.set_connecting(True)
                self.statusBar().showMessage(tr("mw.az_connecting"), 3000)
            if done:
                done(False)
            return

        if not self.settings.simulate:
            info = probe_csstudio(self.base_dir, self.bundle_dir)
            if not info.registered:
                if silent:
                    log.warning("Analyzer: CSStudio not registered (silent retry)")
                    if done:
                        done(False)
                    return
                if not self._ensure_csstudio_registered(info):
                    if done:
                        done(False)
                    return

        name = (name or "").strip()
        if not name and prefer_com:
            m = self.port_matcher.best_for("analyzer", occupied=self._occupied_ports())
            if m and m.score >= 10:
                name = m.device
                if not silent:
                    self.statusBar().showMessage(tr("mw.az_smart_select").format(name=name, reason=m.reason))

        if not name:
            # Never start FindDevice / blank search — hangs UI spinner for a long time
            log.warning(
                "Analyzer connect skipped: empty port/name%s",
                f" in {SETTINGS_FILENAME}" if silent else "",
            )
            if not silent:
                self.statusBar().showMessage(tr("mw.az_no_port"), 5000)
                dialogs.sys_warn(
                    self,
                    tr("mw.az_no_port_title"),
                    informative=tr("mw.az_no_port_info"),
                )
            if done:
                done(False)
            return

        # Silent reconnect must not own BusyMask — parent / status bar reports progress.
        # Otherwise every failed COM retry (e.g. COM1) re-shows a full-window overlay.
        own_mask = (not silent) and self._busy_mask_depth == 0
        if own_mask:
            self._show_busy_mask(
                tr("mw.connect_devices"),
                tr("mw.az_conn_mask").format(name=name),
            )
        elif (not silent) and self._busy_mask_depth > 0:
            self._update_busy_mask(
                tr("mw.connect_analyzer"),
                f"{name} …",
            )

        self._analyzer_conn_inflight = True
        self._analyzer().set_connecting(True)
        # Silent boot/retry must not spin the page「连接」button (looks stuck forever)
        if not silent:
            self.analyzer_page.set_connecting(True)
        bus.status_changed.emit(DeviceId.ANALYZER.value, self._analyzer().status)
        if not silent:
            self.statusBar().showMessage(tr("mw.az_connecting_bar").format(name=name))

        name_f, prefer_f = name, prefer_com
        drv = self._analyzer()
        self._analyzer_connect_gen = int(getattr(self, "_analyzer_connect_gen", 0)) + 1
        gen = self._analyzer_connect_gen

        def work() -> tuple:
            drv.connect(
                name=name_f,
                prefer_com=prefer_f,
                pump_ui=False,
                _from_async=True,
            )
            hit = getattr(drv, "_last_hit", None)
            return drv.serial_number, drv.lib_version, hit

        def _clear_connecting_ui() -> None:
            self._analyzer_conn_inflight = False
            try:
                drv.set_connecting(False)
            except Exception:
                pass
            try:
                self.analyzer_page.set_connecting(False)
            except Exception:
                pass

        def on_ok(result: object) -> None:
            if gen != getattr(self, "_analyzer_connect_gen", 0):
                return
            sn, lib, hit = result  # type: ignore[misc]
            _clear_connecting_ui()
            self.analyzer_page.set_device_info(sn, lib)
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
            if hit is not None and getattr(hit, "kind", "") == "by_name" and hit.name:
                self._remember_port("analyzer", hit.name)
            elif name_f:
                self._remember_port("analyzer", name_f)
            if not silent:
                self.statusBar().showMessage(tr("mw.az_connected_bar").format(sn=sn), 5000)
            if own_mask:
                self._hide_busy_mask()
            if done:
                done(self._device_link_ok(DeviceId.ANALYZER))

        def on_err(msg: str) -> None:
            if gen != getattr(self, "_analyzer_connect_gen", 0):
                return
            log.warning("Analyzer connect failed: %s", msg)
            try:
                drv.abort_connecting(tr("drv.connect_failed"))
            except Exception:
                pass
            _clear_connecting_ui()
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
            if own_mask:
                self._hide_busy_mask()
            if not silent:
                self.statusBar().showMessage(tr("mw.az_conn_failed_bar"), 5000)
                self._show_analyzer_connect_error(msg)
            if done:
                done(False)

        job_id = self.device_io.submit_analyzer(
            work,
            on_ok=on_ok,
            on_err=on_err,
            name="analyzer.connect",
            priority=PRIORITY_CONNECT,
            timeout_s=120.0,
        )
        if not job_id:
            log.error("Analyzer connect: submit_analyzer rejected (queue/shutdown)")
            _clear_connecting_ui()
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
            if own_mask:
                self._hide_busy_mask()
            if not silent:
                self.statusBar().showMessage(tr("mw.az_submit_failed"), 5000)
            if done:
                done(False)
            return

        # Safety: if isolate/callback never arrives, do not leave spinner forever
        QTimer.singleShot(125_000, lambda g=gen: self._analyzer_connect_watchdog(g))

    def _analyzer_connect_watchdog(self, gen: int) -> None:
        if gen != getattr(self, "_analyzer_connect_gen", 0):
            return
        busy = getattr(self, "_analyzer_conn_inflight", False) or getattr(
            self._analyzer(), "is_connecting", False
        )
        if not busy:
            return
        log.warning("analyzer connect watchdog: clearing stuck connecting UI (gen=%s)", gen)
        self._analyzer_conn_inflight = False
        try:
            self._analyzer().abort_connecting("connection timeout watchdog")
            self._analyzer().set_connecting(False)
        except Exception:
            pass
        try:
            self.analyzer_page.set_connecting(False)
        except Exception:
            pass
        if self._busy_mask_depth > 0:
            self._force_hide_busy_mask()
        self.statusBar().showMessage(tr("mw.az_timeout"), 8000)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if (
            not self._force_quit
            and self._tray is not None
            and self._tray.isVisible()
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            action = self._ask_exit_action()
            if action == "minimize":
                event.ignore()
                self.showMinimized()
                return
            if action != "quit":
                event.ignore()
                return
            self._force_quit = True

        # Cover the multi-second I/O teardown so the UI does not look frozen
        try:
            if not self.isVisible():
                self.show()
            self.raise_()
            self._show_busy_mask(
                tr("exit.app_title"),
                tr("exit.app_body"),
                closable=False,
            )
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        except Exception:
            log.debug("exit busy mask", exc_info=True)

        try:
            clean_io = False
            self._stop_silent_reconnect()
            self._analyzer_timer.stop()
            self._ctd_timer.stop()
            self._motor_timer.stop()
            self.mission_scheduler.stop()
            self.mission_runner.abort()
            # 给编排一点时间取消脚本播放，再断设备
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
            self.data_recorder.close_all(status="interrupted", status_log_status="complete")
            self.hub.stop_polling()
            clean_io = self._safe_shutdown_devices()
        except Exception:
            log.debug("cleanup on close failed", exc_info=True)
            clean_io = False
        finally:
            # 仅在通讯线程干净退出时标记 clean_exit，否则看门狗可再拉起
            try:
                self.heartbeat.stop(clean=bool(clean_io))
            except Exception:
                log.debug("heartbeat stop on close failed", exc_info=True)
        if self._tray is not None:
            self._tray.hide()
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(True)
        super().closeEvent(event)


    def _safe_shutdown_devices(self) -> bool:
        """急停断开设备并关闭 I/O 线程；返回是否干净退出。"""
        done = {"n": 0}

        def _one(_r=None) -> None:
            done["n"] += 1

        def _err(msg: str) -> None:
            log.warning("shutdown disconnect: %s", msg)
            _one()

        self.device_io.submit_estop_serial(
            lambda: (
                self.hub.get(DeviceId.RELAY).disconnect(),
                self.hub.get(DeviceId.MOTOR).disconnect(),
                self.hub.get(DeviceId.CTD).disconnect(),
            ),
            on_ok=_one,
            on_err=_err,
            name="shutdown.serial",
        )
        self.device_io.submit_estop_analyzer(
            lambda: self.hub.get(DeviceId.ANALYZER).disconnect(),
            on_ok=_one,
            on_err=_err,
            name="shutdown.analyzer",
        )
        # Pump UI up to ~3s waiting for both estop jobs (avoids call_*_sync hang)
        deadline = time.time() + 3.0
        while done["n"] < 2 and time.time() < deadline:
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.02)
        clean = self.device_io.graceful_shutdown(timeout_s=2.0)
        if not clean:
            log.error(
                "UNCLEAN SHUTDOWN: I/O worker hung — instruments may still be running; "
                "check CS100M / RS485 physically"
            )
            try:
                self.statusBar().showMessage(
                    tr("exit.thread_warn"), 8000
                )
            except Exception:
                pass
        return bool(clean) and done["n"] >= 2

    def _ask_exit_action(self) -> str:
        """Styled exit dialog. Returns: minimize | quit | cancel."""
        theme = self.theme.theme if self.theme else "dark"
        dlg = QDialog(self)
        dlg.setObjectName("exitConfirmDialog")
        dlg.setWindowTitle(tr("exit.dialog_title"))
        dlg.setModal(True)
        dlg.setFixedWidth(380)
        if not self._app_icon.isNull():
            dlg.setWindowIcon(self._app_icon)

        root = QVBoxLayout(dlg)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(16)

        head = QHBoxLayout()
        head.setSpacing(12)
        icon_lbl = QLabel()
        icon_lbl.setObjectName("exitDialogIcon")
        icon_lbl.setFixedSize(28, 28)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Compact question mark (~20px) instead of oversized QMessageBox Question icon
        icon_lbl.setPixmap(ic.icon("help-circle-outline", "info", theme).pixmap(20, 20))
        texts = QVBoxLayout()
        texts.setSpacing(4)
        title = QLabel(tr("exit.window_title"))
        title.setObjectName("exitDialogTitle")
        subtitle = QLabel(tr("exit.window_subtitle"))
        subtitle.setObjectName("exitDialogSubtitle")
        subtitle.setWordWrap(True)
        texts.addWidget(title)
        texts.addWidget(subtitle)
        head.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
        head.addLayout(texts, 1)
        root.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        btn_min = QPushButton(tr("exit.btn_minimize"))
        btn_min.setObjectName("primaryBtn")
        btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_quit = QPushButton(tr("exit.btn_quit"))
        btn_quit.setObjectName("dangerBtn")
        btn_quit.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel = QPushButton(tr("exit.btn_cancel"))
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        for b in (btn_min, btn_quit, btn_cancel):
            b.setMinimumWidth(78)
            b.setMinimumHeight(32)
            row.addWidget(b)
        root.addLayout(row)

        result = {"action": "cancel"}

        def _done(action: str) -> None:
            result["action"] = action
            dlg.accept()

        btn_min.clicked.connect(lambda: _done("minimize"))
        btn_quit.clicked.connect(lambda: _done("quit"))
        btn_cancel.clicked.connect(lambda: _done("cancel"))
        dlg.rejected.connect(lambda: result.update(action="cancel"))

        dialogs.run_modal(dlg)
        return result["action"]

    def _show_analyzer_connect_error(self, msg: str) -> None:
        lines = [ln for ln in (msg or tr("drv.connect_failed")).splitlines() if ln is not None]
        head = (lines[0] if lines else tr("drv.connect_failed"))[:200]
        body = "\n".join(lines[1:]) if len(lines) > 1 else ""
        if len(body) > 600:
            tip = (
                tr("reg.az_conn_detail"),

                + body[:4000]
            )
            dialogs.sys_warn(self, head, informative=tip)
        else:
            dialogs.sys_warn(self, head, informative=body)

    def _ensure_csstudio_registered(self, info=None, hint: str = "") -> bool:
        """Prompt user to register CSStudio6Lib; return True if COM becomes available."""
        info = info or probe_csstudio(self.base_dir, self.bundle_dir)
        if info.registered:
            return True

        dll = info.dll_candidate
        text = hint or tr("reg.no_dll")

        while True:
            cmd = format_manual_command(dll) if dll else info.manual_command
            detail = (
                tr("reg.bat_example")
                + r'C:\Windows\SysWOW64\regsvr32.exe %~dp0\CSStudio6Lib.dll'
                + "\n\n"
                + tr("reg.process_bits").format(bits=info.process_bits, cmd=cmd)
                + tr("reg.dll_found").format(dll=dll if dll else tr("reg.dll_not_found"))
                + tr("reg.reg_instructions")
            )
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.NoIcon)
            box.setWindowTitle(tr("reg.title"))
            box.setMinimumWidth(420)
            box.setText(text)
            box.setInformativeText(detail)
            # 小图标替代系统默认过大 Warning
            theme = self.theme.theme if self.theme else "dark"
            box.setIconPixmap(ic.icon("alert-circle-outline", "warn", theme).pixmap(20, 20))
            btn_reg = box.addButton(tr("reg.btn_register"), QMessageBox.ButtonRole.AcceptRole)
            btn_browse = box.addButton(tr("reg.btn_browse"), QMessageBox.ButtonRole.ActionRole)
            btn_copy = box.addButton(tr("reg.btn_copy"), QMessageBox.ButtonRole.ActionRole)
            box.addButton(tr("reg.btn_cancel"), QMessageBox.ButtonRole.RejectRole)
            dialogs.run_modal(box)
            clicked = box.clickedButton()

            if clicked is btn_copy:
                QApplication.clipboard().setText(cmd)
                self.statusBar().showMessage(tr("reg.copied"), 4000)
                continue

            if clicked is btn_browse:
                path, _ = QFileDialog.getOpenFileName(
                    self,
                    tr("reg.select_dll"),
                    str(dll.parent if dll else self.base_dir),
                    tr("reg.dll_filter"),
                )
                if path:
                    dll = Path(path)
                continue

            if clicked is btn_reg:
                if dll is None or not dll.is_file():
                    path, _ = QFileDialog.getOpenFileName(
                        self,
                        tr("reg.select_dll"),
                        str(self.base_dir),
                        tr("reg.dll_filter"),
                    )
                    if not path:
                        continue
                    dll = Path(path)

                ok, msg = register_csstudio_dll(dll)
                if ok:
                    dialogs.sys_info(self, tr("reg.ok"), informative=msg)
                    self.statusBar().showMessage(msg, 5000)
                    return True
                dialogs.sys_warn(self, tr("reg.failed"), informative=msg)
                text = tr("reg.retry")
                continue

            return False

    def _analyzer_start(self, method: str, params: dict) -> None:
        drv = self._analyzer()
        self._analyzer_method = method
        self._analyzer_last_t = None
        self._analyzer_last_eis_key = None
        try:
            self.analyzer_page.set_plot_mode(
                "eis"
                if str(method).upper() == "EIS"
                else ("impe" if str(method).upper() == "IMPE" else "dc")
            )
            path = self.data_recorder.start_analyzer(
                method, params, sn=getattr(drv, "serial_number", "") or ""
            )
        except Exception as e:
            self._analyzer_method = ""
            self.analyzer_page.set_running(False)
            dialogs.sys_warn(self, tr("reg.start_failed"), informative=str(e))
            return

        def work() -> object:
            rel = drv.rel_ocp_enabled(params)
            if method == "OCP":
                drv.start_ocp(params["time"], params["freq"])
            elif method == "Pot":
                (pot,) = drv.resolve_vs_ocp(float(params["pot"]), rel_ocp=rel)
                drv.start_pot(params["wait"], pot, params["time"], params["freq"])
                return pot if rel else None
            elif method == "Gal":
                drv.start_gal(params["wait"], params["current"], params["time"], params["freq"])
            elif method == "LSV":
                init_e, final_e = drv.resolve_vs_ocp(
                    float(params["init"]), float(params["final"]), rel_ocp=rel
                )
                drv.start_lsv(
                    params["wait"], init_e, final_e, params["rate"], params["freq"]
                )
                return (init_e, final_e) if rel else None
            elif method == "CV":
                e1, e2, e3, e4 = drv.resolve_vs_ocp(
                    float(params["e1"]),
                    float(params["e2"]),
                    float(params["e3"]),
                    float(params["e4"]),
                    rel_ocp=rel,
                )
                drv.start_cv(
                    params["wait"],
                    e1,
                    e2,
                    e3,
                    e4,
                    params["rate"],
                    params["freq"],
                    int(params["cycles"]),
                )
                return (e1, e2, e3, e4) if rel else None
            elif method == "EIS":
                (bias,) = drv.resolve_vs_ocp(float(params.get("bias", 0)), rel_ocp=rel)
                drv.start_eis(
                    params["init_f"],
                    params["final_f"],
                    bias,
                    params["amp"],
                    int(params["points"]),
                )
                return bias if rel else None
            elif method == "DPV":
                init_e, final_e = drv.resolve_vs_ocp(
                    float(params["init"]), float(params["final"]), rel_ocp=rel
                )
                drv.start_dpv(
                    params["wait"],
                    init_e,
                    final_e,
                    params["inc"],
                    params["amp"],
                    params["width"],
                    params["period"],
                    params["sample"],
                )
                return (init_e, final_e) if rel else None
            elif method == "IMPE":
                init_e, final_e = drv.resolve_vs_ocp(
                    float(params["init"]), float(params["final"]), rel_ocp=rel
                )
                drv.start_impe(
                    params["freq"],
                    params["amp"],
                    init_e,
                    final_e,
                    params["inc"],
                )
                return (init_e, final_e) if rel else None
            else:
                raise ValueError(method)
            return None

        def on_ok(resolved: object) -> None:
            if resolved is not None:
                try:
                    if isinstance(resolved, (list, tuple)):
                        tip = " / ".join(f"{float(x):.3f}" for x in resolved)
                    else:
                        tip = f"{float(resolved):.3f}"
                    self.status_bar_widget.show_flash(
                        tr("mw.az_ocp_flash").format(method=method, pot=tip), ms=5000
                    )
                except Exception:
                    pass
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
            self._analyzer_timer.start()
            self.statusBar().showMessage(tr("mw.az_data_saved").format(name=path.name), 5000)
            self.analyzer_page.set_running(True)

        def on_err(msg: str) -> None:
            self.data_recorder.close_analyzer(status="interrupted")
            self._analyzer_method = ""
            self.analyzer_page.set_running(False)
            dialogs.sys_warn(self, tr("mw.az_start_failed"), informative=msg)

        self.device_io.submit_analyzer(work, on_ok=on_ok, on_err=on_err, name="analyzer.start", priority=PRIORITY_CONTROL, timeout_s=60.0)

    def _analyzer_stop(self) -> None:
        self._analyzer_timer.stop()
        drv = self._analyzer()

        def work() -> None:
            drv.stop()

        def on_ok(_r: object) -> None:
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
            self.data_recorder.close_analyzer(status="complete")
            self._analyzer_method = ""
            self.analyzer_page.set_running(False)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.az_stop_failed"), informative=msg)
            self.data_recorder.close_analyzer(status="complete")
            self._analyzer_method = ""
            self.analyzer_page.set_running(False)

        self.device_io.submit_estop_analyzer(work, on_ok=on_ok, on_err=on_err, name="estop.analyzer.stop")

    def _analyzer_pause(self) -> None:
        drv = self._analyzer()

        def work() -> None:
            drv.pause()

        def on_ok(_r: object) -> None:
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.az_pause_failed"), informative=msg)

        self.device_io.submit_analyzer(work, on_ok=on_ok, on_err=on_err, name="analyzer.pause", priority=PRIORITY_CONTROL, timeout_s=20.0)

    def _analyzer_resume(self) -> None:
        drv = self._analyzer()

        def work() -> None:
            drv.resume()

        def on_ok(_r: object) -> None:
            bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
            self._analyzer_timer.start()

        def on_err(msg: str) -> None:
            dialogs.sys_warn(self, tr("mw.az_resume_failed"), informative=msg)

        self.device_io.submit_analyzer(work, on_ok=on_ok, on_err=on_err, name="analyzer.resume", priority=PRIORITY_CONTROL, timeout_s=20.0)

    def _poll_analyzer_data(self) -> None:
        if self._analyzer_poll_busy:
            return
        drv = self._analyzer()
        method = self._analyzer_method
        if not method:
            return
        simulate = bool(self.settings.simulate)
        self._analyzer_poll_busy = True

        def work() -> dict:
            out: dict = {
                "end": False,
                "points": [],  # list[(v,i,t)] for DC methods
                "eis_points": [],  # list[dict] for EIS
                "v": 0.0,
                "i": 0.0,
                "t": 0.0,
                "eis": None,
            }
            if drv.status.conn == ConnState.DISCONNECTED and not simulate:
                out["end"] = True
                return out
            # Keep draining while this UI session is open — do not bail merely
            # because health briefly flipped work→IDLE while ExpIsEnd was stale.
            is_ac = str(method).upper() in ("EIS", "IMPE")
            if is_ac:
                epts = drv.get_eis_values()
                if epts:
                    out["eis_points"] = epts
                    out["eis"] = epts[-1]
                    try:
                        drv.note_data_received()
                    except Exception:
                        pass
            else:
                pts = drv.get_values()
                if pts:
                    pts = sorted(pts, key=lambda p: float(p[2]))
                    out["points"] = pts
                    v, i, t = pts[-1]
                    out.update({"v": v, "i": i, "t": t})
                    try:
                        drv.note_data_received()
                    except Exception:
                        pass
            out["end"] = bool(drv.is_end())
            return out

        def on_ok(result: object) -> None:
            self._analyzer_poll_busy = False
            try:
                if self._analyzer_method != method:
                    return
                data = result if isinstance(result, dict) else {}
                method_u = str(method).upper()
                if method_u in ("EIS", "IMPE"):
                    eis_points = data.get("eis_points") or []
                    for ep in eis_points:
                        if not isinstance(ep, dict):
                            continue
                        if method_u == "IMPE":
                            f_ac = float(ep.get("freq", 0))
                            im = float(ep.get("imag", 0))
                            inv_c2 = float("nan")
                            if f_ac > 0 and abs(im) > 1e-30:
                                c = -1.0 / (2.0 * math.pi * f_ac * im)
                                if c != 0 and c == c:
                                    inv_c2 = 1.0 / (c * c)
                            ep = dict(ep)
                            ep["inv_c2"] = inv_c2
                            ok = self.analyzer_page.append_impe_point(
                                bias=float(ep.get("bias", 0)),
                                freq=f_ac,
                                real=float(ep.get("real", 0)),
                                imag=im,
                                z=float(ep.get("z", 0)),
                                phase=float(ep.get("phase", 0)),
                            )
                            if not ok:
                                continue
                            self.data_recorder.append_analyzer(
                                t_s=float(ep.get("bias", 0)),
                                e_v=float(ep.get("bias", 0)),
                                i_a=0.0,
                                method=method,
                                sn=getattr(drv, "serial_number", "") or "",
                                eis=ep,
                            )
                        else:
                            ok = self.analyzer_page.append_eis_point(
                                freq=float(ep.get("freq", 0)),
                                real=float(ep.get("real", 0)),
                                imag=float(ep.get("imag", 0)),
                                z=float(ep.get("z", 0)),
                                phase=float(ep.get("phase", 0)),
                            )
                            if not ok:
                                continue
                            self.data_recorder.append_analyzer(
                                t_s=float(ep.get("freq", 0)),
                                e_v=float(ep.get("real", 0)),
                                i_a=float(ep.get("imag", 0)),
                                method=method,
                                sn=getattr(drv, "serial_number", "") or "",
                                eis=ep,
                            )
                else:
                    points = data.get("points") or []
                    last_t = getattr(self, "_analyzer_last_t", None)
                    for v, i, t in points:
                        t = float(t)
                        # Skip duplicates / time rewind (would connect back to origin)
                        if last_t is not None:
                            if abs(t - float(last_t)) < 1e-9:
                                continue
                            if t + 1e-12 < float(last_t):
                                continue
                        last_t = t
                        self.analyzer_page.append_point(v, i, t)
                        self.data_recorder.append_analyzer(
                            t_s=t,
                            e_v=v,
                            i_a=i,
                            method=method,
                            sn=getattr(drv, "serial_number", "") or "",
                            eis=None,
                        )
                    self._analyzer_last_t = last_t
                if data.get("end"):
                    self._analyzer_timer.stop()
                    if not simulate:
                        try:
                            drv.mark_experiment_idle()
                        except Exception:
                            drv.status.work = WorkState.IDLE
                            drv.status.conn = ConnState.ONLINE
                        bus.status_changed.emit(DeviceId.ANALYZER.value, drv.status)
                    self.data_recorder.close_analyzer(status="complete")
                    self._analyzer_method = ""
                    self._analyzer_last_t = None
                    self._analyzer_last_eis_key = None
                    self.analyzer_page.set_running(False)
            except Exception as e:
                log.debug("cs poll ui: %s", e)

        def on_err(msg: str) -> None:
            self._analyzer_poll_busy = False
            log.debug("cs poll: %s", msg)

        self.device_io.submit_analyzer(work, on_ok=on_ok, on_err=on_err, name="analyzer.poll", priority=PRIORITY_POLL, timeout_s=5.0, coalesce_key="poll:analyzer")

    # ---- scripts ----
    def _reload_scripts(self) -> None:
        root = self.base_dir / self.settings.script_root
        files = self.scripts.list_scripts(root)
        self.script_page.set_files(files)

    def _run_script(self, doc: dict) -> None:
        if self.mission_runner.has_pending_work:
            dialogs.sys_warn(
                self,
                tr("mw.mission_running"),
                informative=tr("mw.mission_running_info"),
            )
            return
        try:
            self.scripts.validate(doc)
            self.scripts.run(doc)
            self.statusBar().showMessage(tr("mw.script_running"))
        except Exception as e:
            dialogs.sys_warn(self, tr("mw.script_failed"), informative=str(e))

    def _mission_ensure_device_online(self, did: DeviceId) -> bool:
        """Kick an async reconnect; return True only if already online.

        Without a saved ``setting.ini`` (or device not enabled there), never open
        a port automatically — UI combo after smart-match must not become an
        implicit connect target during schedule catch-up.
        """
        if self._device_link_ok(did):
            self._ensure_inflight.discard(did.value)
            return True
        key = did.value
        if key in self._ensure_inflight:
            return False
        profile = self._boot_profile or load_connection_profile(self._settings_ini)
        if profile is None:
            log.info(
                "ensure_online skip %s — no %s (connect manually first)",
                key,
                SETTINGS_FILENAME,
            )
            return False

        enabled = {
            DeviceId.RELAY: profile.relay.enabled and bool(str(profile.relay.port or "").strip()),
            DeviceId.MOTOR: profile.motor.enabled and bool(str(profile.motor.port or "").strip()),
            DeviceId.CTD: profile.ctd.enabled and bool(str(profile.ctd.port or "").strip()),
            DeviceId.ANALYZER: profile.analyzer.enabled
            and bool((profile.analyzer.name or profile.analyzer.port or "").strip()),
        }.get(did, False)
        if not enabled:
            log.info(
                "ensure_online skip %s — not connectable in %s",
                key,
                SETTINGS_FILENAME,
            )
            return False

        def clear(_ok: bool = False) -> None:
            self._ensure_inflight.discard(key)

        self._ensure_inflight.add(key)
        try:
            if did == DeviceId.RELAY:
                self._relay_connect(
                    profile.relay.port,
                    int(profile.relay.baud),
                    int(profile.relay.slave),
                    silent=True,
                    done=clear,
                )
            elif did == DeviceId.MOTOR:
                self._motor_connect(
                    profile.motor.port,
                    int(profile.motor.baud),
                    int(profile.motor.slave),
                    silent=True,
                    done=clear,
                )
            elif did == DeviceId.CTD:
                self._ctd_connect(
                    profile.ctd.port, int(profile.ctd.baud), silent=True, done=clear
                )
            elif did == DeviceId.ANALYZER:
                if self._analyzer().is_connecting:
                    self._ensure_inflight.discard(key)
                    return False
                target = (profile.analyzer.name or profile.analyzer.port or "").strip()
                if not target:
                    log.info("ensure_online skip analyzer — empty target in setting.ini")
                    self._ensure_inflight.discard(key)
                    return False
                self._analyzer_connect(
                    target, bool(profile.analyzer.prefer_com), silent=True, done=clear
                )
            else:
                self._ensure_inflight.discard(key)
        except Exception as e:
            log.warning("ensure_online kick: %s", e)
            self._ensure_inflight.discard(key)
        return False

    # ---- missions ----
    def _reload_missions(self) -> None:
        root = self.base_dir / self.settings.script_root / "missions"
        root.mkdir(parents=True, exist_ok=True)
        packs = load_packages_dir(root)
        missions = [p for p in packs if isinstance(p, MissionDoc)]
        suites = [p for p in packs if isinstance(p, SuiteDoc)]
        self._missions_by_name = {m.name: m for m in missions}
        self._suites_by_name = {s.name: s for s in suites}
        # Scheduler accepts both missions and suites (PackageLike)
        self.mission_scheduler.set_missions([*missions, *suites])
        self.mission_page.set_missions(missions, suites)
        self.mission_page.set_next_fires(self.mission_scheduler.next_fires())
        self.mission_page.apply_snapshot(self.mission_runner.snapshot())

    def _mission_run_now(self, names) -> None:
        """按勾选顺序入队；names 为 list[str]（兼容单 str）。"""
        if isinstance(names, str):
            names = [names]
        elif not isinstance(names, (list, tuple)):
            names = list(names) if names else []
        names = [str(n).strip() for n in names if str(n).strip()]
        if not names:
            dialogs.sys_warn(
                self,
                tr("mw.mission_no_select"),
                informative=tr("mw.mission_no_sel_info"),
            )
            return

        suites = getattr(self, "_suites_by_name", {})
        missions = getattr(self, "_missions_by_name", {})
        started: list[str] = []
        errors: list[str] = []

        for name in names:
            try:
                if name in suites:
                    action = self.mission_runner.enqueue_suite(
                        suites[name], missions, trigger="manual"
                    )
                    started.append(f"{name}({action})")
                    continue
                m = missions.get(name)
                if not m:
                    errors.append(tr("mw.mission_not_found").format(name=name))
                    continue
                # 批量勾选时强制 QUEUE，避免后项因 skip_if_busy 被跳过；
                # refresh=False 以免磁盘重载冲掉 concurrency 覆盖。
                queued = replace(
                    m,
                    concurrency=Concurrency(
                        mode=ConcurrencyMode.QUEUE,
                        device_lock=m.concurrency.device_lock,
                    ),
                )
                action = self.mission_runner.enqueue(
                    queued, trigger="manual", refresh=False
                )
                started.append(f"{name}({action})")
            except Exception as e:
                errors.append(f"{name}: {e}")

        self.mission_page.set_next_fires(self.mission_scheduler.next_fires())
        self.mission_page.apply_snapshot(self.mission_runner.snapshot())
        if errors and not started:
            dialogs.sys_warn(
                self,
                tr("mw.mission_start_failed"),
                informative="\n".join(errors),
            )
            return
        msg = tr("mw.mission_started").format(n=len(started)) + (
            tr("mw.mission_started_names").format(names=" → ".join(names)) if len(names) <= 4 else tr("mw.mission_started_many").format(n=len(names))
        )
        self.statusBar().showMessage(msg, 8000)
        if errors:
            dialogs.sys_warn(
                self,
                tr("mw.mission_part_failed"),
                informative="\n".join(errors),
            )

    def _mission_on_schedule(self, package) -> None:
        try:
            if isinstance(package, SuiteDoc):
                action = self.mission_runner.enqueue_suite(
                    package,
                    getattr(self, "_missions_by_name", {}),
                    trigger="schedule",
                )
                self.statusBar().showMessage(
                    tr("mw.mission_timer_pkg").format(name=package.name, action=action), 8000
                )
            else:
                action = self.mission_runner.enqueue(package, trigger="schedule")
                self.statusBar().showMessage(
                    tr("mw.mission_timer").format(name=package.name, action=action), 8000
                )
            self.mission_page.set_next_fires(self.mission_scheduler.next_fires())
        except Exception as e:
            log.exception("schedule enqueue")
            dialogs.sys_warn(self, tr("mw.mission_timer_failed"), informative=str(e))

    def _mission_abort(self) -> None:
        self.mission_runner.abort()
        self.statusBar().showMessage(tr("mw.mission_aborted"), 4000)

    def _mission_finished(self, name: str, result: str) -> None:
        """GUI side of a mission ending; the recorder closes the data files itself."""
        self.mission_page.set_next_fires(self.mission_scheduler.next_fires())
        self.statusBar().showMessage(tr("mw.mission_result").format(name=name, result=result), 6000)

    def _mission_relay_changed(self, event: str) -> None:
        """Refresh the relay page after a mission opens or closes a channel."""
        try:
            self.relay_page.set_states(list(self._relay().channel_state))
        except Exception:
            pass

    def _mission_method_started(self, device: str, op: str, step: object) -> None:
        """Tell the user which file a mission stage has started recording."""
        if device == "ctd" and op == "scan":
            session, key = self.data_recorder.ctd_scan, "mw.mission_ctd_saved"
        elif device == "ctd" and op == "monitor_start":
            session, key = self.data_recorder.ctd_monitor, "mw.mission_ctd_saved"
        elif device != "ctd" and op in _ANALYZER_START_OPS:
            session, key = self.data_recorder.analyzer, "mw.mission_data_saved"
        else:
            return
        csv_path = getattr(session, "path", None)
        if csv_path is not None:
            self.statusBar().showMessage(tr(key).format(name=Path(str(csv_path)).name), 5000)

    def _on_mission_analyzer_state(self, method: str, running: bool) -> None:
        """Recorder hook: an analyzer method started or stopped during a mission."""
        if running:
            plot = "eis" if method == "EIS" else ("impe" if method == "IMPE" else "dc")
            self.analyzer_page.set_plot_mode(plot)
            self.analyzer_page.clear_plot()
        self.analyzer_page.set_running(running)
        bus.status_changed.emit(DeviceId.ANALYZER.value, self._analyzer().status)

    def _on_mission_analyzer_sample(self, method: str, data: dict) -> bool:
        """Recorder hook: draw one sample; return False to skip recording it."""
        kind = method.upper()
        if kind == "IMPE":
            return bool(
                self.analyzer_page.append_impe_point(
                    bias=float(data.get("bias", 0)),
                    freq=float(data.get("freq", 0)),
                    real=float(data.get("real", 0)),
                    imag=float(data.get("imag", 0)),
                    z=float(data.get("z", 0)),
                    phase=float(data.get("phase", 0)),
                )
            )
        if kind == "EIS":
            return bool(
                self.analyzer_page.append_eis_point(
                    freq=float(data.get("freq", 0)),
                    real=float(data.get("real", 0)),
                    imag=float(data.get("imag", 0)),
                    z=float(data.get("z", 0)),
                    phase=float(data.get("phase", 0)),
                )
            )
        self.analyzer_page.append_point(data["v"], data["i"], data["t"])
        return True

    def _on_sim(self, checked: bool) -> None:
        """Handle simulate mode toggle — immediately refresh all device states."""
        self.settings.simulate = checked
        self.hub.set_simulate(checked)
        
        # Immediately update all device statuses (don't wait for polling)
        for did in [DeviceId.ANALYZER, DeviceId.MOTOR, DeviceId.RELAY, DeviceId.CTD]:
            drv = self.hub.get(did)
            status = drv.health_check()
            bus.status_changed.emit(did.value, status)
        
        mode_str = "simulate ON" if checked else "simulate OFF"
        self.statusBar().showMessage(mode_str, 3000)
        log.info("simulate mode toggled: %s", mode_str)

    def _on_language_changed(self, code: str) -> None:
        """Update all UI text when language changes."""
        self.setWindowTitle(tr("app.title"))
        for i, (_key, tr_key, _icon) in enumerate(_TAB_KEYS):
            self.tabs.setTabText(i, tr(tr_key))
        self.statusBar().showMessage(tr("status.ready"), 2000)

    def _save_language_preference(self, code: str) -> None:
        """Persist language choice to settings."""
        self.settings.language = code
        try:
            profile = load_connection_profile(self._settings_ini)
            if profile is not None:
                save_connection_profile(self._settings_ini, profile)
        except Exception as e:
            log.warning("Failed to save language preference: %s", e)
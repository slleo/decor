from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path


def runtime_dir() -> Path:
    """Writable app root (exe directory when frozen)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundle_dir() -> Path:
    """Read-only bundled assets (PyInstaller _MEIPASS or source tree)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", runtime_dir()))
    return runtime_dir()


ROOT = runtime_dir()
BUNDLE = bundle_dir()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(BUNDLE) not in sys.path:
    sys.path.insert(0, str(BUNDLE))


def _set_windows_app_id() -> None:
    """Let Windows taskbar use our icon instead of python.exe when running from source."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "DECOR.WorkflowEngine"
        )
    except Exception:
        pass


_set_windows_app_id()

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

# Must be set before QApplication is created
QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)

import logging

from app.core.logging_setup import setup_logging
from app.core.models import AppSettings
from app.core.connection_settings import load_app_language, save_app_language, settings_path
from app.i18n import Translator
from app.ui.fast_tooltip_style import FastToolTipStyle, install_flat_tooltips
from app.ui.main_window import MainWindow
from app.ui.theme_manager import ThemeManager


# Logo and icon loading
def find_logo_path() -> Path | None:
    for base in (ROOT, BUNDLE):
        logo = base / "resources" / "logo.png"
        if logo.is_file():
            return logo
    return None


def load_app_icon() -> QIcon:
    path = find_logo_path()
    if path is None:
        return QIcon()
    pix = QPixmap(str(path))
    if pix.isNull():
        return QIcon(str(path))
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(
            pix.scaled(
                size,
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
    return icon


def run_headless(args: argparse.Namespace) -> int:
    """Run one mission without a window (``--run``) and return its exit status."""
    from app.headless import run_mission

    settings = AppSettings(simulate=args.simulate)
    setup_logging(ROOT / settings.log_dir)

    translator = Translator.instance()
    for resources in (BUNDLE / "app" / "i18n" / "resources", ROOT / "app" / "i18n" / "resources"):
        if resources.exists():
            translator.load_resources(resources)
            break
    translator.set_language("en_US")

    data_dir = Path(args.data_dir).resolve() if args.data_dir else None
    return run_mission(args.run, root=ROOT, data_dir=data_dir, simulate=args.simulate)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DECOR: A Declarative Workflow Engine for Reproducible Laboratory Automation")
    parser.add_argument("--simulate", action="store_true", help="无硬件模拟模式")
    parser.add_argument("--demo", action="store_true", help="无硬件模拟模式（同 --simulate）")
    parser.add_argument("--health-interval", type=float, default=2.0, help="健康检查间隔(秒)")
    parser.add_argument("--theme", choices=("dark", "light"), default=None, help="启动主题")
    parser.add_argument(
        "--allow-multiple",
        action="store_true",
        help="允许同时运行多个实例（调试用；默认单实例）",
    )
    parser.add_argument(
        "--autostart",
        action="store_true",
        help="无人值守/看门狗拉起：启动后进入托盘，继续定时流程",
    )
    parser.add_argument(
        "--run",
        metavar="MISSION",
        help="无界面运行一个任务（名称或路径），结束后退出；需同时使用 --simulate",
    )
    parser.add_argument(
        "--data-dir",
        metavar="DIR",
        default=None,
        help="数据输出目录（默认 <程序目录>/data），与 --run 配合使用",
    )
    args = parser.parse_args(argv)
    
    # --demo is alias for --simulate
    if args.demo:
        args.simulate = True

    if args.run:
        return run_headless(args)

    settings = AppSettings(simulate=args.simulate)
    settings.health.interval_s = args.health_interval

    setup_logging(ROOT / settings.log_dir)
    log = logging.getLogger("decor")
    
    settings_ini = settings_path(ROOT)
    saved_language = load_app_language(settings_ini)
    startup_language = "en_US" if args.simulate else saved_language
    settings.language = startup_language

    translator = Translator.instance()
    # Try multiple paths to find i18n resources (source dev, frozen exe, source fallback)
    i18n_candidates = [
        BUNDLE / "app" / "i18n" / "resources",      # PyInstaller frozen (_MEIPASS)
        ROOT / "app" / "i18n" / "resources",         # Source tree or exe dir
        ROOT / "lib" / "app" / "i18n" / "resources", # Alternative exe layout
    ]
    i18n_resources = None
    for candidate in i18n_candidates:
        if candidate.exists() and (candidate / f"{startup_language}.json").exists():
            i18n_resources = candidate
            break
    if i18n_resources is None:
        # Fallback: try first existing directory
        for candidate in i18n_candidates:
            if candidate.exists():
                i18n_resources = candidate
                break
    if i18n_resources:
        translator.load_resources(i18n_resources)
        log.info("i18n resources loaded from: %s", i18n_resources)
    else:
        log.warning("i18n resources not found in any candidate path")
    translator.set_language(startup_language)
    translator.language_changed.connect(lambda code: save_app_language(settings_ini, code))
    
    # Enable High DPI scaling for 2K/4K monitors
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)
    
    app = QApplication(sys.argv)
    app.setApplicationName("DECOR")
    app.setApplicationDisplayName("DECOR: A Declarative Workflow Engine for Reproducible Laboratory Automation")
    app.setOrganizationName("DECOR")
    app.setStyle(FastToolTipStyle("Fusion"))
    install_flat_tooltips(app)
    # Keep process alive when main window is hidden to tray
    app.setQuitOnLastWindowClosed(False)

    from app.core.single_instance import SingleInstanceGate, force_window_foreground

    gate: SingleInstanceGate | None = None
    if not args.allow_multiple:
        gate = SingleInstanceGate(app)
        if not gate.acquire_or_signal():
            # Secondary launch: primary will raise its window
            return 0

    # Icon loading
    icon = load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    # Splash before main UI (skip when watchdog --autostart to avoid tray flicker)
    splash = None
    splash_t0 = time.monotonic()
    if not args.autostart:
        from app.ui.splash import create_splash

        splash = create_splash(find_logo_path(), icon)
        splash.show()
        app.processEvents()

    theme_base = BUNDLE if (BUNDLE / "app" / "ui").exists() else ROOT
    theme = ThemeManager(theme_base)
    if args.theme:
        theme.apply(args.theme)
    else:
        theme.apply(theme.theme)
    if splash is not None:
        app.processEvents()

    win = MainWindow(settings, ROOT, theme=theme, app_icon=icon)
    if not icon.isNull():
        win.setWindowIcon(icon)
    if gate is not None:
        gate.activate_requested.connect(lambda: force_window_foreground(win))
    if splash is not None:
        app.processEvents()

    def _reveal_main() -> None:
        win.show()
        # start /MIN (run.bat) can inherit SW_SHOWMINIMIZED onto the GUI — force normal show
        win.ensure_visible_on_startup()
        if splash is not None:
            try:
                splash.finish(win)
            except RuntimeError:
                pass

    if args.autostart:
        from PySide6.QtCore import QTimer

        _reveal_main()
        QTimer.singleShot(800, win.settle_to_tray_for_autostart)
    elif splash is not None:
        from app.ui.splash import finish_splash_after

        finish_splash_after(
            splash, win, started_monotonic=splash_t0, on_done=_reveal_main
        )
    else:
        _reveal_main()

    if QSystemTrayIcon.isSystemTrayAvailable() and not icon.isNull():
        # First run tip once via tray balloon is optional; keep quiet by default
        pass

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

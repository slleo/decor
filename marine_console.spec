# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for DECOR (Windows x64)."""

from __future__ import annotations

from pathlib import Path

from PyInstaller.building.api import COLLECT, EXE, PYZ
from PyInstaller.building.build_main import Analysis
from PyInstaller.utils.hooks import collect_all, collect_data_files

block_cipher = None
ROOT = Path(SPECPATH)

datas = [
    (str(ROOT / "resources"), "resources"),
    (str(ROOT / "script"), "script"),
    (str(ROOT / "app" / "ui" / "theme_dark.qss"), "app/ui"),
    (str(ROOT / "app" / "ui" / "theme_light.qss"), "app/ui"),
    (str(ROOT / "app" / "ui" / "theme.qss"), "app/ui"),
    (str(ROOT / "app" / "i18n" / "resources"), "app/i18n/resources"),
]

datas += collect_data_files("qtawesome")

binaries = []
hiddenimports = [
    "serial",
    "serial.tools.list_ports",
    "pyqtgraph",
    "qtawesome",
    "win32com",
    "win32com.client",
    "pythoncom",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtOpenGL",
]

for pkg in ("qtawesome", "pyqtgraph"):
    try:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_bins
        hiddenimports += pkg_hidden
    except Exception:
        pass

_DENY_SUBSTR = (
    "webengine",
    "webchannel",
    "webview",
    "qt6webengine",
    "/qml/",
    "\\qml\\",
    "qt6qml",
    "qtqml",
    "qt6quick",
    "qtquick",
    "qmlls",
    "qmlformat",
    "qmlcachegen",
    "qmlimportscanner",
    "qmltyperegistrar",
    "multimedia",
    "qt6multimedia",
    "qt6pdf",
    "qtpdf",
    "designer",
    "linguist",
    "assistant",
    "quick3d",
    "qt63d",
    "qt3d",
    "qt6graphs",
    "qtgraphs",
    "shadertools",
    "virtualkeyboard",
    "location",
    "positioning",
    "bluetooth",
    "qt6nfc",
    "sensors",
    "serialbus",
    "texttospeech",
    "remoteobjects",
    "datavisualization",
    "qt6charts",
    "qtcharts",
    "httpserver",
    "avcodec-",
    "avformat-",
    "avutil-",
    "swscale-",
    "swresample-",
    "/doc/",
    "\\doc\\",
    "/include/",
    "\\include\\",
    "/typesystems/",
    "\\typesystems\\",
    "/metatypes/",
    "\\metatypes\\",
    "/glue/",
    "\\glue\\",
)


def _path_norm(item):
    if isinstance(item, (tuple, list)) and item:
        return str(item[0]).replace("\\", "/").lower()
    return str(item).replace("\\", "/").lower()


def _keep(item):
    p = _path_norm(item)
    if p.endswith("opengl32sw.dll") or p.endswith("/opengl32sw.dll"):
        return True
    if "pyside6" not in p and "/qt6" not in p and not p.startswith("qt6"):
        return True
    for s in _DENY_SUBSTR:
        if s in p:
            return False
    if "/translations/" in p or "\\translations\\" in p.replace("/", "\\"):
        base = p.rsplit("/", 1)[-1]
        if base.endswith(".qm"):
            keep_lang = (
                "zh_cn",
                "zh_tw",
                "en",
                "qt_zh_cn",
                "qt_zh_tw",
                "qt_en",
                "qtbase_zh_cn",
                "qtbase_en",
            )
            low = base.lower()
            if not any(k in low for k in keep_lang):
                return False
    return True


a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtWebChannel",
        "PySide6.QtWebView",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickControls2",
        "PySide6.QtQuickWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtDesigner",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtSensors",
        "PySide6.QtBluetooth",
        "PySide6.QtNfc",
        "PySide6.QtPositioning",
        "PySide6.QtLocation",
        "PySide6.QtTextToSpeech",
        "PySide6.QtRemoteObjects",
        "PySide6.QtSerialBus",
        "PySide6.QtGraphs",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

a.binaries = [x for x in a.binaries if _keep(x)]
a.datas = [x for x in a.datas if _keep(x)]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DECOR",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    contents_directory="lib",
    icon=str(ROOT / "resources" / "logo.png")
    if (ROOT / "resources" / "logo.png").exists()
    else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DECOR",
)

"""Persist device connection parameters to setting.ini (offline / unattended boot)."""

from __future__ import annotations

import configparser
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger("decor.settings")

SETTINGS_FILENAME = "setting.ini"


@dataclass
class DeviceConnectCfg:
    enabled: bool = False
    port: str = ""
    baud: int = 9600
    slave: int = 1
    name: str = ""  # analyzer: COM or IP:port
    prefer_com: bool = True
    # CTD only: manual | auto (auto → MONITOR + record under data/.../ctd)
    run_mode: str = "manual"


@dataclass
class ConnectionProfile:
    simulate: bool = False
    retry_interval_s: float = 3.0
    relay: DeviceConnectCfg = field(default_factory=DeviceConnectCfg)
    motor: DeviceConnectCfg = field(default_factory=DeviceConnectCfg)
    ctd: DeviceConnectCfg = field(default_factory=DeviceConnectCfg)
    analyzer: DeviceConnectCfg = field(default_factory=DeviceConnectCfg)

    def enabled_kinds(self) -> list[str]:
        out: list[str] = []
        for kind, cfg in (
            ("relay", self.relay),
            ("motor", self.motor),
            ("ctd", self.ctd),
            ("analyzer", self.analyzer),
        ):
            if cfg.enabled:
                out.append(kind)
        return out

    def connectable_kinds(self) -> list[str]:
        """Devices that are enabled *and* have a concrete port/name to open.

        Boot / silent reconnect must use this — ``enabled=true`` alone must not
        trigger connect attempts or UI spinners when port/name is empty.
        """
        out: list[str] = []
        for kind, cfg in (
            ("relay", self.relay),
            ("motor", self.motor),
            ("ctd", self.ctd),
            ("analyzer", self.analyzer),
        ):
            if not cfg.enabled:
                continue
            if kind == "analyzer":
                if (cfg.name or cfg.port or "").strip():
                    out.append(kind)
            elif (cfg.port or "").strip():
                out.append(kind)
        return out


def settings_path(base_dir: Path) -> Path:
    return Path(base_dir) / SETTINGS_FILENAME


def _get_bool(cp: configparser.ConfigParser, section: str, key: str, default: bool) -> bool:
    if not cp.has_option(section, key):
        return default
    return cp.get(section, key).strip().lower() in ("1", "true", "yes", "on")


def _normalize_run_mode(raw: str, *, default: str = "manual") -> str:
    text = (raw or "").strip().lower()
    if text in ("auto", "automatic", "monitor", "自动", "自动运行"):
        return "auto"
    if text in ("manual", "手动", "手动运行", ""):
        return "manual" if text != "" else default
    return default


def _get_int(cp: configparser.ConfigParser, section: str, key: str, default: int) -> int:
    if not cp.has_option(section, key):
        return default
    try:
        return int(cp.get(section, key).strip())
    except ValueError:
        return default


def _get_float(cp: configparser.ConfigParser, section: str, key: str, default: float) -> float:
    if not cp.has_option(section, key):
        return default
    try:
        return float(cp.get(section, key).strip())
    except ValueError:
        return default


def _load_device(cp: configparser.ConfigParser, section: str, *, defaults: DeviceConnectCfg) -> DeviceConnectCfg:
    if not cp.has_section(section):
        return DeviceConnectCfg(
            baud=defaults.baud,
            slave=defaults.slave,
            prefer_com=defaults.prefer_com,
            run_mode=defaults.run_mode,
        )
    port = cp.get(section, "port", fallback=defaults.port).strip()
    name = cp.get(section, "name", fallback=defaults.name).strip()
    enabled = _get_bool(cp, section, "enabled", bool(port or name))
    run_mode = _normalize_run_mode(
        cp.get(section, "run_mode", fallback=defaults.run_mode),
        default=defaults.run_mode or "manual",
    )
    return DeviceConnectCfg(
        enabled=enabled,
        port=port,
        baud=_get_int(cp, section, "baud", defaults.baud),
        slave=_get_int(cp, section, "slave", defaults.slave),
        name=name,
        prefer_com=_get_bool(cp, section, "prefer_com", defaults.prefer_com),
        run_mode=run_mode,
    )


def load_connection_profile(path: Path) -> Optional[ConnectionProfile]:
    path = Path(path)
    if not path.is_file():
        return None
    cp = configparser.ConfigParser()
    try:
        cp.read(path, encoding="utf-8")
    except Exception as e:
        log.warning("read %s failed: %s", path, e)
        return None
    profile = ConnectionProfile(
        simulate=_get_bool(cp, "general", "simulate", False),
        retry_interval_s=max(
            1.0, _get_float(cp, "general", "retry_interval_s", 3.0)
        ),
        relay=_load_device(
            cp, "relay", defaults=DeviceConnectCfg(baud=9600, slave=2)
        ),
        motor=_load_device(
            cp, "motor", defaults=DeviceConnectCfg(baud=9600, slave=1)
        ),
        ctd=_load_device(
            cp, "ctd", defaults=DeviceConnectCfg(baud=115200, run_mode="manual")
        ),
        analyzer=_load_device(
            cp, "analyzer", defaults=DeviceConnectCfg(prefer_com=True)
        ),
    )
    log.info(
        "loaded %s · enabled=%s connectable=%s retry=%.1fs",
        path,
        profile.enabled_kinds(),
        profile.connectable_kinds(),
        profile.retry_interval_s,
    )
    return profile


def save_connection_profile(path: Path, profile: ConnectionProfile) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cp = configparser.ConfigParser()
    cp["general"] = {
        "simulate": "true" if profile.simulate else "false",
        "retry_interval_s": str(profile.retry_interval_s),
    }

    def put(section: str, cfg: DeviceConnectCfg, *, extra: bool = False, with_run_mode: bool = False) -> None:
        data = {
            "enabled": "true" if cfg.enabled else "false",
            "port": cfg.port or "",
            "baud": str(int(cfg.baud)),
            "slave": str(int(cfg.slave)),
        }
        if extra:
            data["name"] = cfg.name or ""
            data["prefer_com"] = "true" if cfg.prefer_com else "false"
        if with_run_mode:
            mode = _normalize_run_mode(cfg.run_mode, default="manual")
            data["run_mode"] = mode
        cp[section] = data

    put("relay", profile.relay)
    put("motor", profile.motor)
    put("ctd", profile.ctd, with_run_mode=True)
    put("analyzer", profile.analyzer, extra=True)
    tmp = path.with_suffix(".ini.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(
            "; DECOR device connection settings\n"
            "; Auto-loaded at startup for unattended reconnect (retry_interval_s).\n"
            "; Only devices with enabled=true AND a non-empty port (analyzer: name/port)\n"
            "; will be connected at boot. Empty port skips that device.\n"
            "; Updated by Save button, or by magic-wand when all connects succeed.\n\n"
        )
        cp.write(f)
    tmp.replace(path)
    log.info("saved %s · enabled=%s", path, profile.enabled_kinds())
    return path


def load_app_language(path: Path) -> str:
    """Load UI language preference from settings file."""
    path = Path(path)
    if not path.is_file():
        return "en_US"
    cp = configparser.ConfigParser()
    try:
        cp.read(path, encoding="utf-8")
    except Exception as e:
        log.warning("Failed to read language setting: %s", e)
        return "en_US"
    language = cp.get("general", "language", fallback="en_US").strip()
    if language not in ("en_US", "zh_CN"):
        return "en_US"
    return language


def save_app_language(path: Path, language: str) -> None:
    """Save UI language preference to settings file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cp = configparser.ConfigParser()
    try:
        if path.is_file():
            cp.read(path, encoding="utf-8")
    except Exception as e:
        log.warning("Failed to read existing settings: %s", e)
    if not cp.has_section("general"):
        cp["general"] = {}
    cp["general"]["language"] = language
    try:
        with path.open("w", encoding="utf-8", newline="\n") as f:
            cp.write(f)
        log.info("Saved language preference: %s", language)
    except Exception as e:
        log.warning("Failed to save language preference: %s", e)

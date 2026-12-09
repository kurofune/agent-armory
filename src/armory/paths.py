"""OS-aware path resolution for Agent Armory."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def current_os() -> str:
    override = os.environ.get("ARMORY_OS", "").strip().lower()
    if override:
        return override
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def resolve_home() -> Path:
    override = os.environ.get("ARMORY_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home()


def resolve_store() -> Path:
    override = os.environ.get("AGENTS_STORE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "harnesses.toml").is_file() or (candidate / "skills").is_dir():
        return candidate
    return resolve_home() / ".agents"


def expand_home(path_str: str, home: Path) -> Path:
    if path_str == "~":
        return home
    if path_str.startswith("~/") or path_str.startswith("~\\"):
        return home / Path(path_str[2:])
    return Path(path_str)


def state_dir(home: Path, os_name: str | None = None) -> Path:
    plat = os_name or current_os()
    hermetic = bool(os.environ.get("ARMORY_HOME", "").strip())
    if plat == "windows":
        if not hermetic and os.environ.get("LOCALAPPDATA"):
            return Path(os.environ["LOCALAPPDATA"]) / "armory"
        return home / "AppData" / "Local" / "armory"
    if not hermetic and os.environ.get("XDG_CONFIG_HOME"):
        return Path(os.environ["XDG_CONFIG_HOME"]) / "armory"
    return home / ".config" / "armory"


def beads_config_dir(home: Path, os_name: str | None = None) -> Path:
    plat = os_name or current_os()
    hermetic = bool(os.environ.get("ARMORY_HOME", "").strip())
    if plat == "darwin":
        return home / "Library" / "Application Support" / "beads"
    if plat == "windows":
        if not hermetic and os.environ.get("APPDATA"):
            return Path(os.environ["APPDATA"]) / "beads"
        return home / "AppData" / "Roaming" / "beads"
    if not hermetic and os.environ.get("XDG_CONFIG_HOME"):
        return Path(os.environ["XDG_CONFIG_HOME"]) / "beads"
    return home / ".config" / "beads"

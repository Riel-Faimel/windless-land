"""Filesystem locations for source checkouts and frozen desktop builds.

A source checkout keeps its data in the repository's ``saves/`` directory.
A packaged executable installs no writable files beside itself, so it stores
worlds under a per-user data directory instead. ``YAM_ADVENTURE_DATA_DIR`` can
override that location for both forms, which is also useful for tests and
portable builds. The DSH plugin searches the matching Documents location for a
frozen build's session file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DATA_DIR_NAME = "YamAdventure"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def application_root() -> Path:
    """Directory a launched application is considered to live in."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _windows_documents_dir() -> Path:
    """Return the user's real Documents folder, including OneDrive redirects."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "Personal")
        if isinstance(value, str) and value:
            return Path(os.path.expandvars(value))
    except (OSError, ImportError):
        pass
    return Path.home() / "Documents"


def user_data_root() -> Path:
    if os.name == "nt":
        return _windows_documents_dir() / APP_DATA_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DATA_DIR_NAME
    override = os.environ.get("XDG_DATA_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".local" / "share"
    return base / "yam-adventure"


def default_saves_dir() -> Path:
    override = os.environ.get("YAM_ADVENTURE_DATA_DIR")
    if override:
        return Path(override).expanduser() / "saves"
    if is_frozen():
        return user_data_root() / "saves"
    return application_root() / "saves"


def default_session_file() -> Path:
    override = os.environ.get("YAM_ADVENTURE_SESSION_FILE")
    if override:
        return Path(override).expanduser()
    return default_saves_dir() / "session.json"


def default_log_dir() -> Path:
    return default_saves_dir() / "logs"

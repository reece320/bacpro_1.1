"""Where bacpro keeps its files, and which version it is.

Shared by the desktop launcher (run.py) and the web service (server.py), so
they can never disagree about the data folder.  The version lives in one place,
the VERSION file at the project root, which is also bundled into the
executable (see bacpro.spec) and read by the installer script.
"""
from __future__ import annotations

import os
import sys
import tempfile

APP_NAME = "bacpro"


def _bundle_dir() -> str:
    """The project root from source, or PyInstaller's unpack folder."""
    return getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))


def app_version() -> str:
    try:
        with open(os.path.join(_bundle_dir(), "VERSION"), encoding="utf-8") as fh:
            return fh.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def data_dir() -> str:
    """Per-user writable folder for settings, inventory, device cache and logs.

    Windows: %LOCALAPPDATA%\\bacpro.  macOS: ~/Library/Application Support/bacpro.
    Linux: $XDG_DATA_HOME/bacpro (default ~/.local/share/bacpro).  Falls back to
    the temp folder if the usual place cannot be created.
    """
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if not base:
            base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
        path = os.path.join(base, APP_NAME)
    elif sys.platform == "darwin":
        path = os.path.join(os.path.expanduser("~"), "Library",
                            "Application Support", APP_NAME)
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "share")
        path = os.path.join(base, APP_NAME)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        path = tempfile.gettempdir()
    return path

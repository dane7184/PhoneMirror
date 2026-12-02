"""Application constants and on-disk locations.

Phase 0 holds only the fixed values that the rest of the code and the docs
agree on. Phase 2 adds the ``Config`` dataclass that loads and saves
``config.json`` (save folder, port, last-used values).
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "PhoneMirror"
SERVER_NAME = "PhoneMirror-Desktop"

#: TCP port the desktop app listens on unless the user changes it.
DEFAULT_PORT = 47800

#: URI scheme encoded in the pairing QR code: ``phonemirror://<ip>:<port>``.
PAIRING_SCHEME = "phonemirror"

#: Disk-space thresholds for recording, in bytes.
DISK_WARN_BYTES = 2 * 1024**3
DISK_STOP_BYTES = 500 * 1024**2


def app_data_dir() -> Path:
    """Return ``%APPDATA%\\PhoneMirror`` (falls back to ``~/.phonemirror``)."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_NAME
    return Path.home() / ".phonemirror"


def config_path() -> Path:
    """Return the path of the settings file."""
    return app_data_dir() / "config.json"


def log_dir() -> Path:
    """Return the folder that holds rotating log files."""
    return app_data_dir() / "logs"


def default_save_dir() -> Path:
    """Return ``%USERPROFILE%\\Videos\\PhoneMirror``, the default recordings folder."""
    return Path.home() / "Videos" / APP_NAME

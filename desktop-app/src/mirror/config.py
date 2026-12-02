"""Application constants and on-disk locations.

The constants are the fixed values that the rest of the code and the docs agree
on. :class:`Config` holds what the user can change (save folder, port) and is
stored in ``config.json``.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

APP_NAME = "PhoneMirror"
SERVER_NAME = "PhoneMirror-Desktop"

#: TCP port the desktop app listens on unless the user changes it.
DEFAULT_PORT = 47800

#: URI scheme encoded in the pairing QR code: ``phonemirror://<ip>:<port>``.
PAIRING_SCHEME = "phonemirror"

#: Disk-space thresholds for recording, in bytes.
DISK_WARN_BYTES = 2 * 1024**3
DISK_STOP_BYTES = 500 * 1024**2

#: Ports the settings dialog and ``config.json`` accept.
MIN_PORT = 1024
MAX_PORT = 65535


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


@dataclass
class Config:
    """User settings. Unknown or invalid values in the file fall back to the defaults."""

    save_dir: Path = field(default_factory=default_save_dir)
    port: int = DEFAULT_PORT

    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        """Read ``config.json``. A missing or unreadable file gives the defaults."""
        path = path or config_path()
        config = cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return config
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable settings file %s: %s", path, exc)
            return config
        if not isinstance(data, dict):
            log.warning("ignoring settings file %s: not a JSON object", path)
            return config
        save_dir = data.get("save_dir")
        if isinstance(save_dir, str) and save_dir.strip():
            config.save_dir = Path(save_dir)
        port = data.get("port")
        if isinstance(port, int) and not isinstance(port, bool) and MIN_PORT <= port <= MAX_PORT:
            config.port = port
        return config

    def save(self, path: Path | None = None) -> None:
        """Write ``config.json``. Raises :class:`OSError` if it cannot be written."""
        path = path or config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"save_dir": str(self.save_dir), "port": self.port}, indent=2)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(body + "\n", encoding="utf-8")
        os.replace(temporary, path)  # a crash mid-write never leaves half a file

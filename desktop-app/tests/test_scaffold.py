"""Phase 0 smoke tests: the package imports and the agreed constants are in place."""

from __future__ import annotations

import pytest

from mirror import config
from mirror.main import main


def test_default_port_matches_protocol_doc() -> None:
    assert config.DEFAULT_PORT == 47800


def test_paths_are_under_app_folder() -> None:
    assert config.config_path().parent == config.app_data_dir()
    assert config.log_dir().parent == config.app_data_dir()
    assert config.default_save_dir().name == "PhoneMirror"


def test_main_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "PhoneMirror" in capsys.readouterr().out


def test_media_dependencies_import() -> None:
    """The heavy native dependencies must be installable on this machine."""
    import av  # noqa: F401
    import qrcode  # noqa: F401
    from PySide6 import QtWidgets  # noqa: F401

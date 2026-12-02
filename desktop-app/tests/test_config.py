"""The constants and paths that the docs promise."""

from __future__ import annotations

import pytest

from mirror import config
from mirror.main import build_parser


def test_default_port_matches_protocol_doc() -> None:
    assert config.DEFAULT_PORT == 47800


def test_paths_are_under_app_folder() -> None:
    assert config.config_path().parent == config.app_data_dir()
    assert config.log_dir().parent == config.app_data_dir()
    assert config.default_save_dir().name == "PhoneMirror"


def test_cli_defaults_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    args = build_parser().parse_args([])
    assert (args.port, args.host) == (47800, "0.0.0.0")
    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["--version"])
    assert exit_info.value.code == 0
    assert "PhoneMirror" in capsys.readouterr().out

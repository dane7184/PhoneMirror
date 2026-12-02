"""The constants and paths that the docs promise."""

from __future__ import annotations

import json
from pathlib import Path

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
    assert (args.port, args.host) == (None, "0.0.0.0")  # no --port: the settings decide
    assert build_parser().parse_args(["--port", "5000"]).port == 5000
    with pytest.raises(SystemExit) as exit_info:
        build_parser().parse_args(["--version"])
    assert exit_info.value.code == 0
    assert "PhoneMirror" in capsys.readouterr().out


def test_config_defaults_when_file_is_missing(tmp_path: Path) -> None:
    loaded = config.Config.load(tmp_path / "missing.json")
    assert loaded.port == 47800
    assert loaded.save_dir == config.default_save_dir()


def test_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.json"
    config.Config(save_dir=tmp_path / "My Videos", port=5000).save(path)
    loaded = config.Config.load(path)
    assert (loaded.save_dir, loaded.port) == (tmp_path / "My Videos", 5000)
    assert not path.with_name("config.json.tmp").exists()


def test_config_uses_app_data_folder_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    config.Config(save_dir=tmp_path, port=5001).save()
    assert json.loads((tmp_path / "PhoneMirror" / "config.json").read_text(encoding="utf-8"))["port"] == 5001
    assert config.Config.load().port == 5001


@pytest.mark.parametrize(
    "body",
    ["", "not json", "[1, 2]", '{"port": 80, "save_dir": ""}', '{"port": "47801", "save_dir": 5}', '{"port": true}'],
)
def test_config_ignores_bad_files_and_values(tmp_path: Path, body: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(body, encoding="utf-8")
    loaded = config.Config.load(path)
    assert (loaded.save_dir, loaded.port) == (config.default_save_dir(), 47800)


def test_config_keeps_valid_values_next_to_bad_ones(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"port": 99999, "save_dir": "D:/Clips", "future": 1}', encoding="utf-8")
    loaded = config.Config.load(path)
    assert (loaded.save_dir, loaded.port) == (Path("D:/Clips"), 47800)

"""Recorder: stream copy to MKV, remux to MP4, file rotation, disk-space rules."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import av
import pytest
from fake_sender import FakeSender, PatternSource
from PySide6.QtWidgets import QApplication

from mirror.config import Config
from mirror.media import recorder as recorder_module
from mirror.media.recorder import Recorder, RecorderError, RecordingResult, format_size, safe_file_stem
from mirror.ui.main_window import MainWindow, format_duration
from mirror.ui.settings_dialog import SettingsDialog

WIDTH, HEIGHT, FPS = 320, 480, 30
GB = 1024**3
PTS_ORIGIN = 987_654_321  # the phone's clock has an arbitrary origin


def encoded_frames(count: int, width: int = WIDTH, height: int = HEIGHT) -> list[tuple[bytes, bytes, bool]]:
    """``count`` frames of the test pattern as ``(config, frame, keyframe)``."""
    source = PatternSource(width, height, FPS, 1_000_000)
    return [frame for _, frame in zip(range(count), source.frames())]


def feed(rec: Recorder, frames: list[tuple[bytes, bytes, bool]], start_index: int = 0) -> None:
    """Deliver frames the way a Session does: config first, then access units."""
    config = None
    for index, (frame_config, data, keyframe) in enumerate(frames, start_index):
        if frame_config != config:
            config = frame_config
            rec.on_video_config(config)
        rec.on_video_frame(PTS_ORIGIN + index * 1_000_000 // FPS, keyframe, data)


class Events:
    """Collects recorder callbacks."""

    def __init__(self) -> None:
        self.started: list[Path] = []
        self.stopped: list[str] = []
        self.finished: list[RecordingResult] = []
        self.warnings: list[str] = []
        self.keyframe_requests = 0

    def request_keyframe(self) -> None:
        self.keyframe_requests += 1

    def recorder(self, save_dir: Path, device: str = "Test Phone", **kwargs: object) -> Recorder:
        return Recorder(
            save_dir,
            device,
            request_keyframe=self.request_keyframe,
            on_file_started=self.started.append,
            on_stopped=self.stopped.append,
            on_file_finished=self.finished.append,
            on_warning=self.warnings.append,
            **kwargs,  # type: ignore[arg-type]
        )


def probe(path: Path) -> tuple[int, float, float, tuple[int, int]]:
    """Decode a file: ``(frames, first pts in s, duration in s, (width, height))``."""
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        times = [float(frame.pts * stream.time_base) for frame in container.decode(stream)]
        return len(times), times[0], container.duration / 1e6, (stream.width, stream.height)


def test_records_mp4_with_every_frame(tmp_path: Path) -> None:
    events = Events()
    rec = events.recorder(tmp_path / "new" / "folder")
    rec.start()
    assert rec.is_active and events.keyframe_requests == 1
    feed(rec, encoded_frames(3 * FPS))
    assert rec.elapsed_s == pytest.approx(3.0, abs=0.01)
    assert rec.bytes_written > 0
    assert events.started[0].suffix == ".mkv" and events.started[0].exists()
    rec.stop("stopped by user")
    assert not rec.is_active and events.stopped == ["stopped by user"]
    assert rec.wait(20)

    (result,) = events.finished
    assert result.error is None and result.path is not None
    assert result.path.suffix == ".mp4" and result.path.name.startswith("Test_Phone_")
    assert not events.started[0].exists()  # the .mkv is gone once the .mp4 is good
    assert result.frames == 3 * FPS and result.size_bytes == result.path.stat().st_size
    assert result.duration_s == pytest.approx(3.0, abs=0.01)
    frames, first, duration, size = probe(result.path)
    assert (frames, size) == (3 * FPS, (WIDTH, HEIGHT))
    assert first == pytest.approx(0.0, abs=0.001)  # timestamps rebased to 0
    assert duration == pytest.approx(3.0, abs=0.05)
    raw = result.path.read_bytes()
    assert 0 < raw.find(b"moov") < raw.find(b"mdat")  # faststart


def test_waits_for_a_keyframe_before_writing(tmp_path: Path) -> None:
    events = Events()
    rec = events.recorder(tmp_path)
    rec.start()
    frames = encoded_frames(2 * FPS)
    feed(rec, frames[5:])  # joins mid-GOP: 25 frames that cannot be decoded on their own
    rec.stop()
    assert rec.wait(20)
    (result,) = events.finished
    assert result.path is not None and result.frames == FPS
    assert probe(result.path)[0] == FPS


def test_nothing_recorded_leaves_no_file(tmp_path: Path) -> None:
    events = Events()
    rec = events.recorder(tmp_path)
    rec.start()
    rec.stop("stopped by user")
    rec.stop("again")
    assert rec.wait(5)
    assert events.stopped == ["stopped by user"] and events.finished == []
    assert list(tmp_path.iterdir()) == []


def test_new_video_format_starts_a_new_file(tmp_path: Path) -> None:
    events = Events()
    rec = events.recorder(tmp_path)
    rec.start()
    portrait = encoded_frames(FPS)
    feed(rec, portrait)
    rec.on_video_config(portrait[0][0])  # the same SPS/PPS again must not split the file
    feed(rec, encoded_frames(FPS, HEIGHT, WIDTH), start_index=FPS)  # rotated
    assert rec.is_active
    assert rec.elapsed_s == pytest.approx(2.0, abs=0.01)
    rec.on_stream_end()
    assert rec.wait(20)
    assert events.stopped == ["phone disconnected"]
    results = sorted(events.finished, key=lambda r: str(r.path))
    assert [r.error for r in results] == [None, None]
    first, second = (r.path for r in results)
    assert first is not None and second is not None
    assert second.name == first.stem + "_part2.mp4"
    assert probe(first)[::3] == (FPS, (WIDTH, HEIGHT))
    assert probe(second)[::3] == (FPS, (HEIGHT, WIDTH))
    assert probe(second)[1] == pytest.approx(0.0, abs=0.001)


def test_refuses_to_start_when_disk_is_nearly_full(tmp_path: Path) -> None:
    events = Events()
    rec = events.recorder(tmp_path, free_space=lambda _: 100 * 1024**2)
    with pytest.raises(RecorderError, match="Not enough free disk space"):
        rec.start()
    assert not rec.is_active and events.keyframe_requests == 0


def test_refuses_to_start_in_an_unusable_folder(tmp_path: Path) -> None:
    blocker = tmp_path / "file.txt"
    blocker.write_text("not a folder")
    with pytest.raises(RecorderError, match="Cannot use the recordings folder"):
        Events().recorder(blocker / "sub").start()


def test_warns_once_then_stops_when_disk_fills_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder_module, "DISK_CHECK_INTERVAL", 0.0)
    free = [10 * GB]
    events = Events()
    rec = events.recorder(tmp_path, free_space=lambda _: free[0])
    rec.start()
    frames = encoded_frames(FPS)
    feed(rec, frames[:10])
    assert events.warnings == []
    free[0] = GB
    feed(rec, frames[10:20], start_index=10)
    assert len(events.warnings) == 1 and "1.0 GB free" in events.warnings[0]
    free[0] = 400 * 1024**2
    feed(rec, frames[20:], start_index=20)  # the first of these is written, then recording stops
    assert not rec.is_active
    assert events.stopped == ["disk almost full (400 MB free)"]
    free[0] = 10 * GB  # room again for the conversion
    assert rec.wait(20)
    (result,) = events.finished
    assert result.path is not None and result.path.suffix == ".mp4" and result.frames == 21


def test_start_warns_when_disk_is_low(tmp_path: Path) -> None:
    events = Events()
    events.recorder(tmp_path, free_space=lambda _: GB).start()
    assert len(events.warnings) == 1


def test_failed_conversion_keeps_the_mkv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(source: Path, target: Path) -> int:
        target.write_bytes(b"partial")
        raise RuntimeError("boom")

    monkeypatch.setattr(recorder_module, "remux_to_mp4", broken)
    events = Events()
    rec = events.recorder(tmp_path)
    rec.start()
    feed(rec, encoded_frames(FPS))
    rec.stop()
    assert rec.wait(20)
    (result,) = events.finished
    assert result.path is not None and result.path.suffix == ".mkv"
    assert result.error is not None and "kept as" in result.error
    assert [p.suffix for p in tmp_path.iterdir()] == [".mkv"]  # no partial .mp4 left behind
    assert probe(result.path)[0] == FPS  # and the .mkv plays


def test_conversion_is_skipped_without_room_for_it(tmp_path: Path) -> None:
    free = [10 * GB]
    events = Events()
    rec = events.recorder(tmp_path, free_space=lambda _: free[0], stop_bytes=0, warn_bytes=0)
    rec.start()
    feed(rec, encoded_frames(FPS))
    free[0] = 10
    rec.stop()
    assert rec.wait(20)
    (result,) = events.finished
    assert result.path is not None and result.path.suffix == ".mkv" and "only 0 MB left" in (result.error or "")


def test_write_error_stops_and_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events = Events()
    rec = events.recorder(tmp_path)
    rec.start()
    frames = encoded_frames(FPS)
    feed(rec, frames[:10])

    def fail(*args: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(recorder_module._Segment, "write", fail)
    feed(rec, frames[10:], start_index=10)
    assert events.stopped == ["write error: No space left on device"]
    monkeypatch.undo()
    assert rec.wait(20)
    (result,) = events.finished
    assert result.path is not None and probe(result.path)[0] == 10  # what was written is kept


def test_names_do_not_collide(tmp_path: Path) -> None:
    paths = []
    for _ in range(2):  # two recordings within the same second
        events = Events()
        rec = events.recorder(tmp_path)
        rec.start()
        feed(rec, encoded_frames(5))
        rec.stop()
        assert rec.wait(20)
        paths.append(events.finished[0].path)
    assert paths[0] != paths[1] and all(p is not None and p.exists() for p in paths)


def test_file_name_and_formatting_helpers() -> None:
    assert safe_file_stem('Pixel 7 <Pro>: "A/B"') == "Pixel_7_Pro_AB"
    assert safe_file_stem("ទូរស័ព្ទ") == "ទូរស័ព្ទ"
    assert safe_file_stem(' ..:?* ') == "phone"
    assert format_size(1.5 * GB) == "1.5 GB" and format_size(300 * 1024**2) == "300 MB"
    assert format_duration(75.9) == "1:15" and format_duration(3725) == "1:02:05"


# ------------------------------------------------------------------ window and settings


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _spin(qapp: QApplication, condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def window(qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MainWindow]:
    win = MainWindow(port=0, host="127.0.0.1", config=Config(save_dir=tmp_path / "recordings"))
    win.alerts = []  # type: ignore[attr-defined]
    monkeypatch.setattr(win, "_alert", lambda title, text: win.alerts.append((title, text)))
    win.show()
    yield win
    win.close()


def _stream(window: MainWindow, seconds: float) -> tuple[FakeSender, threading.Thread]:
    sender = FakeSender(port=window.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=seconds, device="Pixel Test")
    thread = threading.Thread(target=sender.run, daemon=True)
    thread.start()
    return sender, thread


def test_window_records_and_saves(qapp: QApplication, window: MainWindow, tmp_path: Path) -> None:
    assert not window._record_action.isEnabled()
    sender, thread = _stream(window, 30)
    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    assert window._record_action.isEnabled() and window._record_action.text() == "Record"

    window.toggle_recording()
    assert window.is_recording and window._record_action.text() == "Stop recording"
    assert _spin(qapp, lambda: window._bridge.recorder.elapsed_s >= 1.0)
    assert sender.keyframe_requests >= 1  # the file started at a requested keyframe, not a second later
    # The label is refreshed once a second, so it may first be seen at 0:01 or 0:02.
    assert _spin(qapp, lambda: re.search(r"REC 0:0[1-9]", window._recording_label.text()), timeout=3)

    window.toggle_recording()
    assert not window.is_recording
    assert _spin(qapp, lambda: window._recording_label.text().startswith("Saved "))
    assert window._record_action.text() == "Record"
    (saved,) = (tmp_path / "recordings").iterdir()
    assert saved.suffix == ".mp4" and saved.name.startswith("Pixel_Test_")
    assert saved.name in window._recording_label.text()
    frames, first, duration, size = probe(saved)
    assert frames >= FPS and size == (WIDTH, HEIGHT) and first == pytest.approx(0, abs=0.001)
    assert window._pages.currentWidget() is window._preview  # still mirroring
    assert window.alerts == []
    sender.stop()
    thread.join(5)


def test_disconnect_finalizes_the_recording(qapp: QApplication, window: MainWindow, tmp_path: Path) -> None:
    _, thread = _stream(window, 2.0)
    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    window.toggle_recording()
    assert _spin(qapp, lambda: window._pages.currentWidget() is window._pairing)
    thread.join(5)
    assert _spin(qapp, lambda: window._recording_label.text().startswith("Saved "))
    assert not window.is_recording and not window._record_action.isEnabled()
    (saved,) = (tmp_path / "recordings").iterdir()
    assert saved.suffix == ".mp4" and probe(saved)[0] >= 1


def test_closing_the_window_saves_the_recording(qapp: QApplication, tmp_path: Path) -> None:
    win = MainWindow(port=0, host="127.0.0.1", config=Config(save_dir=tmp_path))
    win.show()
    sender, thread = _stream(win, 30)
    assert _spin(qapp, lambda: win._preview.image_size() is not None)
    win.toggle_recording()
    assert _spin(qapp, lambda: win._bridge.recorder.elapsed_s >= 0.5)
    win.close()
    thread.join(5)
    (saved,) = tmp_path.iterdir()  # converted before close() returned
    assert saved.suffix == ".mp4" and probe(saved)[0] >= FPS // 2


def test_record_failure_is_reported(qapp: QApplication, window: MainWindow, tmp_path: Path) -> None:
    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    window._config.save_dir = blocker / "sub"
    sender, thread = _stream(window, 30)
    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    window.toggle_recording()
    assert not window.is_recording and window._record_action.text() == "Record"
    assert window.alerts and window.alerts[0][0] == "Cannot record"
    sender.stop()
    thread.join(5)


def test_settings_are_applied_and_saved(qapp: QApplication, window: MainWindow, tmp_path: Path) -> None:
    old_port = window.port
    with_free_port = MainWindow(port=0, host="127.0.0.1")
    new_port = with_free_port.port
    with_free_port.close()

    window.apply_settings(tmp_path / "elsewhere", new_port)
    assert window.port == new_port != old_port
    assert f"port {new_port}" in window._state_label.text()
    loaded = Config.load()
    assert (loaded.save_dir, loaded.port) == (tmp_path / "elsewhere", new_port)

    _, thread = _stream(window, 0.5)  # the new port accepts a phone
    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    thread.join(5)


def test_settings_keep_configured_port_when_only_the_folder_changes(qapp: QApplication, window: MainWindow, tmp_path: Path) -> None:
    window.apply_settings(tmp_path / "clips", window.port)  # running on an ad-hoc port (like --port)
    assert Config.load().port == 47800 and Config.load().save_dir == tmp_path / "clips"


def test_settings_dialog(qapp: QApplication, tmp_path: Path) -> None:
    dialog = SettingsDialog(tmp_path / "a", 47800, port_locked=True)
    assert dialog.save_dir() == tmp_path / "a" and dialog.port() == 47800
    assert not dialog._port.isEnabled()
    dialog._folder.setText(str(tmp_path / "b" / "c"))
    dialog.accept()
    assert dialog.result() == SettingsDialog.DialogCode.Accepted and (tmp_path / "b" / "c").is_dir()
    assert SettingsDialog(tmp_path, 47800)._port.isEnabled()

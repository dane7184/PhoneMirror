"""fake_sender → server → decoder → window, using the real protocol on loopback."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator

import pytest
from fake_sender import FakeSender, split_access_unit, split_nal_units
from helpers import RecordingListener, wait_until
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from mirror.media.decoder import Decoder
from mirror.network.server import ServerListener, Session, StreamServer
from mirror.ui.main_window import MainWindow
from mirror.ui.pairing_panel import pairing_uri
from mirror.ui.qr import make_qr_image

WIDTH, HEIGHT, FPS = 320, 480, 30


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_nal_splitting() -> None:
    data = b"\x00\x00\x00\x01\x67sps\x00\x00\x01\x68pps\x00\x00\x00\x01\x65idr\x00\x00\x01\x41p"
    assert split_nal_units(data) == [b"\x67sps", b"\x68pps", b"\x65idr", b"\x41p"]
    config, frame, keyframe = split_access_unit(data)
    assert config == b"\x00\x00\x00\x01\x67sps\x00\x00\x00\x01\x68pps"
    assert frame == b"\x00\x00\x00\x01\x65idr\x00\x00\x00\x01\x41p"
    assert keyframe is True
    assert split_access_unit(b"\x00\x00\x01\x41p") == (b"", b"\x00\x00\x00\x01\x41p", False)


def test_fake_sender_stream_is_well_formed() -> None:
    """One config, a keyframe first, a keyframe every second, rising timestamps."""
    listener = RecordingListener()
    server = StreamServer(listener, host="127.0.0.1", port=0)
    server.start()
    try:
        sender = FakeSender(port=server.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=2, realtime=False)
        assert sender.run() == 2 * FPS
        assert listener.ended.wait(5)
    finally:
        server.stop()
    sink = listener.sink
    assert len(sink.configs) == 1
    assert [unit[0] & 0x1F for unit in split_nal_units(sink.configs[0])] == [7, 8]
    assert len(sink.frames) == 2 * FPS
    assert [i for i, (_, key, _) in enumerate(sink.frames) if key] == [0, FPS]
    pts = [p for p, _, _ in sink.frames]
    assert pts == sorted(pts) and len(set(pts)) == len(pts)
    assert pts[-1] - pts[0] == pytest.approx((2 * FPS - 1) * 1_000_000 / FPS, abs=2)
    assert listener.end_reasons == ["phone stopped (fake sender finished)"]
    assert listener.sessions[0].hello.device == "FakePhone"


class _DecodingListener(ServerListener):
    """Attaches a real Decoder to the session and collects its images."""

    def __init__(self) -> None:
        self.images: list[tuple[QImage, int]] = []
        self.decoder: Decoder | None = None
        self.ended = threading.Event()

    def on_session_started(self, session: Session) -> None:
        self.decoder = Decoder(lambda image, pts: self.images.append((image, pts)), session.request_keyframe)
        self.decoder.start()
        session.add_sink(self.decoder)

    def on_session_ended(self, session: Session, reason: str) -> None:
        self.ended.set()


def test_decoder_decodes_every_frame_from_fake_sender() -> None:
    listener = _DecodingListener()
    server = StreamServer(listener, host="127.0.0.1", port=0)
    server.start()
    try:
        sender = FakeSender(port=server.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=1, realtime=True)
        assert sender.run() == FPS
        assert listener.ended.wait(5)
        decoder = listener.decoder
        assert decoder is not None
        assert wait_until(lambda: decoder.frames_decoded == FPS)
        decoder.stop()
    finally:
        server.stop()
    assert decoder.frames_shown >= FPS // 2  # real-time pace: almost all are shown
    image, _ = listener.images[-1]
    assert (image.width(), image.height()) == (WIDTH, HEIGHT)
    # The top colour band of the test pattern is light grey; x264 keeps it close.
    pixel = image.pixelColor(WIDTH - 5, HEIGHT // 16 + 20)
    assert all(abs(channel - 192) < 30 for channel in (pixel.red(), pixel.green(), pixel.blue()))
    pts = [p for _, p in listener.images]
    assert pts == sorted(pts)


def test_decoder_skips_images_but_not_decoding_when_flooded() -> None:
    """Sent as fast as possible, every frame is still decoded and the last one is shown."""
    listener = _DecodingListener()
    server = StreamServer(listener, host="127.0.0.1", port=0)
    server.start()
    try:
        sender = FakeSender(port=server.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=1.5, realtime=False)
        sent = sender.run()
        assert listener.ended.wait(5)
        decoder = listener.decoder
        assert decoder is not None
        assert wait_until(lambda: decoder.frames_decoded == sent)
        decoder.stop()
    finally:
        server.stop()
    assert 1 <= decoder.frames_shown <= sent


def test_qr_code_image(qapp: QApplication) -> None:
    assert pairing_uri("192.168.1.20", 47800) == "phonemirror://192.168.1.20:47800"
    image = make_qr_image(pairing_uri("192.168.1.20", 47800), size=260)
    assert image.width() == image.height() and 150 <= image.width() <= 260
    assert image.pixelColor(0, 0).lightness() == 255  # quiet zone
    dark = sum(image.pixelColor(x, image.height() // 2).lightness() < 128 for x in range(image.width()))
    assert 0 < dark < image.width()


def _spin(qapp: QApplication, condition, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def window(qapp: QApplication) -> Iterator[MainWindow]:
    win = MainWindow(port=0, host="127.0.0.1")
    win.show()
    yield win
    win.close()


def test_window_shows_fake_sender_then_returns_to_pairing(qapp: QApplication, window: MainWindow) -> None:
    assert window._pages.currentWidget() is window._pairing
    assert f"port {window.port}" in window._state_label.text()

    sender = FakeSender(port=window.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=2.5, device="Pixel Test")
    thread = threading.Thread(target=sender.run, daemon=True)
    thread.start()

    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    assert window._pages.currentWidget() is window._preview
    assert "Pixel Test" in window._state_label.text()
    size = window._preview.image_size()
    assert (size.width(), size.height()) == (WIDTH, HEIGHT)
    assert _spin(qapp, lambda: "fps" in window._stats_label.text(), timeout=3)
    assert f"{WIDTH}x{HEIGHT}" in window._stats_label.text()

    assert _spin(qapp, lambda: window._pages.currentWidget() is window._pairing)
    thread.join(5)
    assert "Disconnected" in window._state_label.text()
    assert window._preview.image_size() is None
    assert window.windowTitle() == "PhoneMirror"


def test_window_reports_port_in_use(qapp: QApplication, window: MainWindow) -> None:
    second = MainWindow(port=window.port, host="127.0.0.1")
    try:
        assert "Cannot listen" in second._pairing._error.text()
        assert second._state_label.text() == "Not listening"
    finally:
        second.close()


def test_window_turns_with_the_phone(qapp: QApplication, window: MainWindow) -> None:
    assert window.height() > window.width()  # starts portrait
    sender = FakeSender(port=window.port, width=HEIGHT, height=WIDTH, fps=FPS, seconds=1.0)  # landscape
    thread = threading.Thread(target=sender.run, daemon=True)
    thread.start()
    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    assert _spin(qapp, lambda: window.width() > window.height(), timeout=2)
    assert _spin(qapp, lambda: window._pages.currentWidget() is window._pairing)
    thread.join(5)

    window.showMaximized()  # a maximized window is left alone
    qapp.processEvents()
    before = window.size()
    window._fit_window_to(landscape=False)
    assert window.size() == before


def test_window_reports_refused_connections(qapp: QApplication, window: MainWindow) -> None:
    from helpers import HELLO, connect

    sock, reply = connect(window.port, {**HELLO.to_dict(), "version": 2})
    sock.close()
    assert reply == {"ok": False, "error": "unsupported protocol version 2"}
    assert _spin(qapp, lambda: "Refused a connection from 127.0.0.1" in window._state_label.text())
    assert "unsupported protocol version 2" in window._state_label.text()

    first = FakeSender(port=window.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=3, device="First")
    thread = threading.Thread(target=first.run, daemon=True)
    thread.start()
    assert _spin(qapp, lambda: window._preview.image_size() is not None)
    sock, reply = connect(window.port)  # a second phone while the first is mirroring
    sock.close()
    assert reply["error"] == "busy: already mirroring First"
    assert _spin(qapp, lambda: "busy" in window.statusBar().currentMessage())
    assert "First" in window._state_label.text()  # the connected phone stays in the status line
    first.stop()
    thread.join(5)


def test_stats_show_time_connected(qapp: QApplication, window: MainWindow) -> None:
    sender = FakeSender(port=window.port, width=WIDTH, height=HEIGHT, fps=FPS, seconds=2.5)
    thread = threading.Thread(target=sender.run, daemon=True)
    thread.start()
    assert _spin(qapp, lambda: "0:01" in window._stats_label.text() or "0:02" in window._stats_label.text())
    assert "skipped" not in window._stats_label.text()
    thread.join(5)

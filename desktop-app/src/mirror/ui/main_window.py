"""Main window: pairing page or live preview, plus a status bar with stream stats."""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QLabel, QMainWindow, QStackedWidget, QWidget

from mirror.config import APP_NAME
from mirror.network.netinfo import lan_ipv4_addresses
from mirror.network.server import Session, StreamServer
from mirror.ui.pairing_panel import PairingPanel
from mirror.ui.preview_widget import PreviewWidget
from mirror.ui.session_bridge import SessionBridge

log = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """Owns the server and shows either the pairing page or the live preview."""

    def __init__(self, port: int, host: str = "0.0.0.0", parent: QWidget | None = None) -> None:
        """Create the window and start listening on ``host:port``."""
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)

        self._bridge = SessionBridge(self)
        self._server = StreamServer(self._bridge, host=host, port=port)
        self._session: Session | None = None
        self._last_counts = (0.0, 0, 0)  # time, frames, bytes at the previous stats tick

        self._pairing = PairingPanel()
        self._preview = PreviewWidget()
        self._pages = QStackedWidget()
        self._pages.addWidget(self._pairing)
        self._pages.addWidget(self._preview)
        self.setCentralWidget(self._pages)

        self._state_label = QLabel()
        self._stats_label = QLabel()
        self.statusBar().addWidget(self._state_label, 1)
        self.statusBar().addPermanentWidget(self._stats_label)

        self._bridge.session_started.connect(self._on_session_started)
        self._bridge.session_ended.connect(self._on_session_ended)
        self._bridge.frame_ready.connect(self._on_frame_ready)

        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._update_stats)

        available = self.screen().availableGeometry().height()
        self.resize(460, min(880, int(available * 0.85)))
        self._start_server(port)

    @property
    def port(self) -> int:
        """The port the server is listening on."""
        return self._server.port

    # ---------------------------------------------------------------------- server

    def _start_server(self, port: int) -> None:
        try:
            self._server.start()
        except OSError as exc:
            log.error("cannot listen on port %d: %s", port, exc)
            self._pairing.set_endpoint(lan_ipv4_addresses(), port)
            self._pairing.set_error(
                f"Cannot listen on port {port}. Is PhoneMirror already running, "
                f"or is another program using the port?\n({exc})"
            )
            self._state_label.setText("Not listening")
            return
        self._pairing.set_error(None)
        self._pairing.set_endpoint(lan_ipv4_addresses(), self._server.port)
        self._state_label.setText(f"Listening on port {self._server.port}")

    # -------------------------------------------------------- bridge signals (UI)

    def _on_session_started(self, session: Session) -> None:
        self._session = session
        self._last_counts = (time.monotonic(), session.frames_received, session.video_bytes)
        self._preview.set_image(None)
        self._pages.setCurrentWidget(self._preview)
        self._state_label.setText(f"Connected: {session.hello.device} ({session.address[0]})")
        self._stats_label.setText("")
        self.setWindowTitle(f"{session.hello.device} - {APP_NAME}")
        self._stats_timer.start()

    def _on_session_ended(self, session: Session, reason: str) -> None:
        if session is not self._session:
            return
        self._session = None
        self._stats_timer.stop()
        self._bridge.take_latest_frame()  # discard a frame that arrived after the end
        self._preview.set_image(None)
        self._pages.setCurrentWidget(self._pairing)
        self._pairing.set_endpoint(lan_ipv4_addresses(), self._server.port)
        self._state_label.setText(f"Disconnected: {reason}")
        self._stats_label.setText("")
        self.setWindowTitle(APP_NAME)

    def _on_frame_ready(self) -> None:
        image = self._bridge.take_latest_frame()
        if image is not None and self._session is not None:
            self._preview.set_image(image)

    def _update_stats(self) -> None:
        session = self._session
        if session is None:
            return
        now = time.monotonic()
        last_time, last_frames, last_bytes = self._last_counts
        elapsed = max(now - last_time, 1e-3)
        fps = (session.frames_received - last_frames) / elapsed
        mbps = (session.video_bytes - last_bytes) * 8 / elapsed / 1e6
        self._last_counts = (now, session.frames_received, session.video_bytes)
        parts = []
        size = self._preview.image_size()
        if size is not None:
            parts.append(f"{size.width()}x{size.height()}")
        parts.append(f"{fps:.0f} fps")
        parts.append(f"{mbps:.1f} Mbps")
        if session.rtt_ms is not None:
            parts.append(f"ping {session.rtt_ms} ms")
        self._stats_label.setText("   ".join(parts))

    # ----------------------------------------------------------------------- close

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt naming)
        """Stop the server (and with it any session) before the window closes."""
        self._stats_timer.stop()
        self._server.stop()
        super().closeEvent(event)

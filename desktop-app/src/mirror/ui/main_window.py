"""Main window: pairing page or live preview, recording controls, status bar."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QToolBar,
    QWidget,
)

from mirror.config import APP_NAME, Config
from mirror.media.recorder import RecorderError, RecordingResult, format_size
from mirror.network.netinfo import lan_ipv4_addresses
from mirror.network.server import Session, StreamServer
from mirror.ui.pairing_panel import PairingPanel
from mirror.ui.preview_widget import PreviewWidget
from mirror.ui.session_bridge import SessionBridge
from mirror.ui.settings_dialog import SettingsDialog

log = logging.getLogger(__name__)

_RECORDING_STYLE = "color: #c62828; font-weight: bold;"
_WARNING_STYLE = "color: #b26a00; font-weight: bold;"


def format_duration(seconds: float) -> str:
    """Return ``m:ss`` or ``h:mm:ss``."""
    total = int(seconds)
    hours, minutes, secs = total // 3600, total % 3600 // 60, total % 60
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class MainWindow(QMainWindow):
    """Owns the server and shows either the pairing page or the live preview."""

    def __init__(
        self,
        port: int,
        host: str = "0.0.0.0",
        config: Config | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """Create the window and start listening on ``host:port``.

        :param config: user settings (recordings folder). Defaults are used when
            omitted. ``port`` wins over ``config.port`` for this run.
        """
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)

        self._config = config or Config()
        self._host = host
        self._bridge = SessionBridge(self)
        self._server = StreamServer(self._bridge, host=host, port=port)
        self._session: Session | None = None
        self._last_counts = (0.0, 0, 0)  # time, frames, bytes at the previous stats tick
        self._connected_at = 0.0
        self._landscape: bool | None = None  # orientation of the frames being shown
        self._disk_warning: str | None = None

        self._pairing = PairingPanel()
        self._preview = PreviewWidget()
        self._pages = QStackedWidget()
        self._pages.addWidget(self._pairing)
        self._pages.addWidget(self._preview)
        self.setCentralWidget(self._pages)

        self._record_action = QAction("Record", self)
        self._record_action.setShortcut(QKeySequence("Ctrl+R"))
        self._record_action.setEnabled(False)
        self._record_action.triggered.connect(self.toggle_recording)
        folder_action = QAction("Open folder", self)
        folder_action.setToolTip("Open the recordings folder")
        folder_action.triggered.connect(self._open_save_dir)
        settings_action = QAction("Settings…", self)
        settings_action.triggered.connect(self._open_settings)
        toolbar = QToolBar("Main")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        toolbar.addActions([self._record_action, folder_action, settings_action])
        self.addToolBar(toolbar)
        self._set_record_action(recording=False)

        self._state_label = QLabel()
        self._recording_label = QLabel()
        self._stats_label = QLabel()
        self.statusBar().addWidget(self._state_label, 1)
        self.statusBar().addPermanentWidget(self._recording_label)
        self.statusBar().addPermanentWidget(self._stats_label)

        self._bridge.session_started.connect(self._on_session_started)
        self._bridge.session_ended.connect(self._on_session_ended)
        self._bridge.frame_ready.connect(self._on_frame_ready)
        self._bridge.connection_rejected.connect(self._on_connection_rejected)
        self._bridge.recording_stopped.connect(self._on_recording_stopped)
        self._bridge.recording_file_finished.connect(self._on_recording_file_finished)
        self._bridge.recording_warning.connect(self._on_recording_warning)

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

    @property
    def is_recording(self) -> bool:
        """True while a recording is running (including waiting for its first keyframe)."""
        recorder = self._bridge.recorder
        return recorder is not None and recorder.is_active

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

    def _restart_server(self, port: int) -> None:
        """Listen on a different port. Any connected phone is disconnected."""
        self._server.stop()
        self._server = StreamServer(self._bridge, host=self._host, port=port)
        self._start_server(port)

    # ------------------------------------------------------------------- recording

    def toggle_recording(self) -> None:
        """Start recording the connected phone, or stop the running recording."""
        if self.is_recording:
            self._bridge.stop_recording("stopped by user")
            return
        if self._session is None:
            return
        try:
            self._bridge.start_recording(self._session, self._config.save_dir)
        except RecorderError as exc:
            log.warning("cannot start recording: %s", exc)
            self._alert("Cannot record", str(exc))
            return
        self._disk_warning = None
        self._set_record_action(recording=True)
        self._show_recording_progress()

    def _set_record_action(self, *, recording: bool) -> None:
        self._record_action.setText("Stop recording" if recording else "Record")
        self._record_action.setToolTip(
            "Stop and save the recording (Ctrl+R)" if recording else "Record the phone screen to a file (Ctrl+R)"
        )

    def _show_recording_progress(self) -> None:
        recorder = self._bridge.recorder
        if recorder is None or not recorder.is_active:
            return
        text = f"● REC {format_duration(recorder.elapsed_s)}   {format_size(recorder.bytes_written)}"
        if self._disk_warning:
            text += f"   {self._disk_warning}"
        self._recording_label.setStyleSheet(_WARNING_STYLE if self._disk_warning else _RECORDING_STYLE)
        self._recording_label.setText(text)

    def _on_recording_stopped(self, reason: str) -> None:
        self._set_record_action(recording=False)
        self._recording_label.setStyleSheet("")
        self._recording_label.setText("Saving recording…")
        if reason.startswith(("disk", "write error")):
            self._alert("Recording stopped", f"The recording was stopped: {reason}.")

    def _on_recording_file_finished(self, result: RecordingResult) -> None:
        if result.path is None:
            self._recording_label.setText("Recording failed")
            self._alert("Recording failed", result.error or "Nothing was recorded.")
            return
        self._recording_label.setStyleSheet("")
        self._recording_label.setText(
            f"Saved {result.path.name} ({format_duration(result.duration_s)}, {format_size(result.size_bytes)})"
        )
        self._recording_label.setToolTip(str(result.path))
        if result.error:
            self._alert("Recording saved as MKV", result.error)

    def _on_recording_warning(self, message: str) -> None:
        log.warning("%s", message)
        self._disk_warning = "low disk space"
        self._recording_label.setToolTip(message)
        self._show_recording_progress()

    def _alert(self, title: str, text: str) -> None:
        """Show a problem the user has to know about."""
        QMessageBox.warning(self, title, text)

    # -------------------------------------------------------------------- settings

    def _open_save_dir(self) -> None:
        folder = self._config.save_dir
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._alert("Recordings folder", f"Cannot open {folder}:\n{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _open_settings(self) -> None:
        dialog = SettingsDialog(
            self._config.save_dir, self._server.port, port_locked=self._session is not None, parent=self
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.apply_settings(dialog.save_dir(), dialog.port())

    def apply_settings(self, save_dir: Path, port: int) -> None:
        """Use and save new settings. A changed port restarts the server.

        A recording that is already running keeps its folder.
        """
        self._config.save_dir = save_dir
        port_changed = port != self._server.port
        if port_changed:
            self._config.port = port
        try:
            self._config.save()
        except OSError as exc:
            log.error("cannot save settings: %s", exc)
            self._alert("Settings", f"The settings could not be saved:\n{exc}")
        if port_changed:
            self._restart_server(port)

    # -------------------------------------------------------- bridge signals (UI)

    def _on_session_started(self, session: Session) -> None:
        self._session = session
        self._connected_at = time.monotonic()
        self._last_counts = (self._connected_at, session.frames_received, session.video_bytes)
        self._landscape = None
        self._preview.set_image(None)
        self._pages.setCurrentWidget(self._preview)
        self._state_label.setText(f"Connected: {session.hello.device} ({session.address[0]})")
        self._stats_label.setText("")
        self.setWindowTitle(f"{session.hello.device} - {APP_NAME}")
        self._record_action.setEnabled(True)
        self._stats_timer.start()

    def _on_session_ended(self, session: Session, reason: str) -> None:
        if session is not self._session:
            return
        self._session = None
        self._stats_timer.stop()
        self._record_action.setEnabled(False)
        self._bridge.take_latest_frame()  # discard a frame that arrived after the end
        self._preview.set_image(None)
        self._pages.setCurrentWidget(self._pairing)
        self._pairing.set_endpoint(lan_ipv4_addresses(), self._server.port)
        self._state_label.setText(f"Disconnected: {reason}")
        self._stats_label.setText("")
        self.setWindowTitle(APP_NAME)

    def _on_frame_ready(self) -> None:
        image = self._bridge.take_latest_frame()
        if image is None or self._session is None:
            return
        self._preview.set_image(image)
        landscape = image.width() > image.height()
        if landscape != self._landscape:  # first frame, or the phone was rotated
            self._landscape = landscape
            self._fit_window_to(landscape)

    def _fit_window_to(self, landscape: bool) -> None:
        """Turn the window to the picture's orientation, unless the user maximized it."""
        if self.isMaximized() or self.isFullScreen():
            return
        width, height = self.width(), self.height()
        if (width > height) == landscape or width == height:
            return
        available = self.screen().availableGeometry()
        new_width = min(height, int(available.width() * 0.95))
        new_height = min(width, int(available.height() * 0.9))
        self.resize(new_width, new_height)
        # Keep the window on the screen after it changed shape.
        left = min(max(self.x(), available.left()), max(available.left(), available.right() - new_width))
        top = min(max(self.y(), available.top()), max(available.top(), available.bottom() - new_height))
        self.move(left, top)

    def _on_connection_rejected(self, address: str, reason: str) -> None:
        text = f"Refused a connection from {address}: {reason}"
        if self._session is None:
            self._state_label.setText(text)
        else:  # keep "Connected: ..." and show this for a few seconds on top
            self.statusBar().showMessage(text, 8000)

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
        if session.frames_dropped:
            parts.append(f"{session.frames_dropped} skipped")
        parts.append(format_duration(now - self._connected_at))
        self._stats_label.setToolTip(
            "Video size, frames per second and bitrate received, network round trip, "
            "frames skipped while waiting for a keyframe, time connected"
        )
        self._stats_label.setText("   ".join(parts))
        self._show_recording_progress()

    # ----------------------------------------------------------------------- close

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt naming)
        """Stop the server (and with it any session), then wait for recordings to be saved."""
        self._stats_timer.stop()
        self._server.stop()  # ends the session, which stops a running recording
        self._bridge.stop_recording("desktop app closed")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._bridge.wait_for_recordings()
        finally:
            QApplication.restoreOverrideCursor()
        super().closeEvent(event)

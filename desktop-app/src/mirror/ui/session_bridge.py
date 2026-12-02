"""Connects the network threads to the Qt UI thread.

The server calls :class:`SessionBridge` on session threads. The bridge attaches a
decoder to each new session right there (before any packet is read) and then
re-emits what happened as Qt signals, which Qt delivers on the UI thread. It also
owns the recorder, whose callbacks arrive on session and remux threads.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from mirror.media.decoder import Decoder
from mirror.media.recorder import Recorder
from mirror.network.server import Session

log = logging.getLogger(__name__)


class SessionBridge(QObject):
    """Implements ``ServerListener`` and keeps only the newest decoded frame."""

    session_started = Signal(object)  # Session
    session_ended = Signal(object, str)  # Session, reason
    frame_ready = Signal()  # call take_latest_frame() to get it
    connection_rejected = Signal(str, str)  # phone address, reason
    recording_file_started = Signal(str)  # path of the .mkv being written
    recording_stopped = Signal(str)  # reason; files may still be converting
    recording_file_finished = Signal(object)  # RecordingResult
    recording_warning = Signal(str)  # low disk space

    def __init__(self, parent: QObject | None = None) -> None:
        """Create a bridge with no sessions."""
        super().__init__(parent)
        self._lock = threading.Lock()
        self._decoders: dict[int, Decoder] = {}
        self._latest: QImage | None = None
        self._notified = False
        self._recorder: Recorder | None = None
        self._recording_session: Session | None = None
        self._recorders: list[Recorder] = []  # every recorder that may still be converting

    # ------------------------------------------- ServerListener (session threads)

    def on_session_started(self, session: Session) -> None:
        """Attach a decoder to the new session, then tell the UI."""
        decoder = Decoder(self._store_frame, session.request_keyframe)
        decoder.start()
        session.add_sink(decoder)
        with self._lock:
            self._decoders[session.id] = decoder
        self.session_started.emit(session)

    def on_session_ended(self, session: Session, reason: str) -> None:
        """Stop the session's decoder, then tell the UI."""
        with self._lock:
            decoder = self._decoders.pop(session.id, None)
        if decoder is not None:
            decoder.stop()
            log.info("%r: decoded %d frames, showed %d", session, decoder.frames_decoded, decoder.frames_shown)
        self.session_ended.emit(session, reason)

    def on_control(self, session: Session, message: dict[str, Any]) -> None:
        """Nothing to do: a rotation shows up as frames of a new size, which the window follows."""

    def on_connection_rejected(self, address: tuple[str, int], reason: str) -> None:
        """Tell the UI that a phone was turned away."""
        self.connection_rejected.emit(address[0], reason)

    # ------------------------------------------------------------ recording (UI)

    @property
    def recorder(self) -> Recorder | None:
        """The recorder of the current or most recent recording."""
        return self._recorder

    def start_recording(self, session: Session, save_dir: Path) -> Recorder:
        """Start recording ``session`` into ``save_dir``.

        Raises :class:`~mirror.media.recorder.RecorderError` if it cannot start.
        """
        self.stop_recording("replaced by a new recording")
        recorder = Recorder(
            save_dir,
            session.hello.device,
            request_keyframe=session.request_keyframe,
            on_file_started=lambda path: self.recording_file_started.emit(str(path)),
            on_stopped=self.recording_stopped.emit,
            on_file_finished=self.recording_file_finished.emit,
            on_warning=self.recording_warning.emit,
        )
        recorder.start()
        self._recorders = [r for r in self._recorders if not r.wait(0)] + [recorder]
        self._recorder, self._recording_session = recorder, session
        session.add_sink(recorder)  # the sink gets the current SPS/PPS right away
        return recorder

    def stop_recording(self, reason: str = "stopped by user") -> None:
        """Stop the running recording, if any. The file is finalized in the background."""
        recorder, session = self._recorder, self._recording_session
        self._recording_session = None
        if recorder is None:
            return
        recorder.stop(reason)
        if session is not None:
            session.remove_sink(recorder)

    def wait_for_recordings(self, timeout: float | None = None) -> bool:
        """Block until every recording file is converted. False if ``timeout`` ran out."""
        return all([recorder.wait(timeout) for recorder in self._recorders])

    # ------------------------------------------------------------- frame hand-off

    def _store_frame(self, image: QImage, pts_us: int) -> None:
        """Decoder thread: keep this frame as the newest and wake the UI once."""
        with self._lock:
            self._latest = image
            already_notified, self._notified = self._notified, True
        if not already_notified:
            self.frame_ready.emit()

    def take_latest_frame(self) -> QImage | None:
        """UI thread: return the newest undisplayed frame, or None."""
        with self._lock:
            image, self._latest = self._latest, None
            self._notified = False
        return image

"""Connects the network threads to the Qt UI thread.

The server calls :class:`SessionBridge` on session threads. The bridge attaches a
decoder to each new session right there (before any packet is read) and then
re-emits what happened as Qt signals, which Qt delivers on the UI thread.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from mirror.media.decoder import Decoder
from mirror.network.server import Session

log = logging.getLogger(__name__)


class SessionBridge(QObject):
    """Implements ``ServerListener`` and keeps only the newest decoded frame."""

    session_started = Signal(object)  # Session
    session_ended = Signal(object, str)  # Session, reason
    frame_ready = Signal()  # call take_latest_frame() to get it

    def __init__(self, parent: QObject | None = None) -> None:
        """Create a bridge with no sessions."""
        super().__init__(parent)
        self._lock = threading.Lock()
        self._decoders: dict[int, Decoder] = {}
        self._latest: QImage | None = None
        self._notified = False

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
        """Nothing to do yet; rotation is picked up from the new video config."""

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

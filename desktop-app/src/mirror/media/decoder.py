"""H.264 decoding for the live preview.

:class:`Decoder` is a :class:`~mirror.network.server.VideoSink`. The session
thread only enqueues packets; a worker thread decodes them with PyAV and hands
finished frames to a callback as ``QImage`` objects.

Latency rules:

* Every packet is decoded (later frames depend on earlier ones), but a frame is
  converted to an image only when no newer packet is already waiting. Under load
  the preview skips pictures instead of falling behind.
* If the backlog still grows past :data:`MAX_BACKLOG`, the queue is cut back to
  its newest keyframe, or cleared and a fresh keyframe requested.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from typing import NamedTuple

import av
from av.codec.context import Flags
from PySide6.QtGui import QImage

log = logging.getLogger(__name__)

#: Packets allowed to wait before the decoder cuts the queue (about 2 s at 30 fps).
MAX_BACKLOG = 60


class _Item(NamedTuple):
    config: bool
    keyframe: bool
    pts_us: int
    data: bytes


class Decoder:
    """Decodes one session's video on its own thread."""

    def __init__(
        self,
        on_image: Callable[[QImage, int], None],
        request_keyframe: Callable[[], object] | None = None,
    ) -> None:
        """Create a decoder (not started yet).

        :param on_image: called on the decoder thread with ``(image, pts_us)``
            for each frame worth showing. The image owns its pixels.
        :param request_keyframe: called when the decoder lost sync and needs a
            keyframe to recover.
        """
        self._on_image = on_image
        self._request_keyframe = request_keyframe
        self._queue: deque[_Item] = deque()
        self._wake = threading.Condition()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name="decoder", daemon=True)
        self._context: av.CodecContext | None = None
        self._need_keyframe = True
        self.frames_decoded = 0
        self.frames_shown = 0

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the worker thread."""
        self._thread.start()

    def stop(self) -> None:
        """Stop the worker thread and wait for it. Safe to call more than once."""
        with self._wake:
            self._stopped = True
            self._queue.clear()
            self._wake.notify()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=3)

    # ------------------------------------------------- VideoSink (session thread)

    def on_video_config(self, config: bytes) -> None:
        """Queue a new SPS/PPS; the decoder is rebuilt when the worker reaches it."""
        self._put(_Item(True, False, 0, config))

    def on_video_frame(self, pts_us: int, keyframe: bool, data: bytes) -> None:
        """Queue one access unit."""
        self._put(_Item(False, keyframe, pts_us, data))

    def on_stream_end(self) -> None:
        """Nothing to flush: the owner calls :meth:`stop`."""

    def _put(self, item: _Item) -> None:
        with self._wake:
            if self._stopped:
                return
            self._queue.append(item)
            if len(self._queue) > MAX_BACKLOG:
                self._trim_backlog()
            self._wake.notify()

    def _trim_backlog(self) -> None:
        """Cut the queue to its newest keyframe. Caller holds the lock."""
        items = list(self._queue)
        last_key = max((i for i, item in enumerate(items) if item.keyframe), default=None)
        if last_key is None:
            kept = [item for item in items if item.config][-1:]
            ask = True
        else:
            # Keep the newest config that precedes the keyframe, then everything from it on.
            configs = [item for item in items[:last_key] if item.config][-1:]
            kept = configs + items[last_key:]
            ask = False
        log.warning("decoder backlog of %d packets, dropped %d", len(items), len(items) - len(kept))
        self._queue.clear()
        self._queue.extend(kept)
        if ask:
            self._queue.append(_Item(False, False, -1, b""))  # marker: resync needed

    # --------------------------------------------------------------- worker thread

    def _run(self) -> None:
        while True:
            with self._wake:
                while not self._queue and not self._stopped:
                    self._wake.wait()
                if self._stopped:
                    return
                item = self._queue.popleft()
                newest = not self._queue
            try:
                self._process(item, newest)
            except Exception:
                log.exception("decoder failed on a packet; waiting for the next keyframe")
                self._resync()

    def _process(self, item: _Item, newest: bool) -> None:
        if item.config:
            self._open(item.data)
            return
        if not item.data:  # resync marker left by _trim_backlog
            self._resync()
            return
        if self._context is None:
            return
        if self._need_keyframe:
            if not item.keyframe:
                return
            self._need_keyframe = False
        packet = av.Packet(item.data)
        packet.pts = packet.dts = item.pts_us
        try:
            frames = self._context.decode(packet)
        except av.error.InvalidDataError as exc:
            log.warning("corrupt video data (%s); requesting a keyframe", exc)
            self._resync()
            return
        self.frames_decoded += len(frames)
        if frames and newest:
            frame = frames[-1]
            self._on_image(_to_qimage(frame), item.pts_us)
            self.frames_shown += 1

    def _open(self, config: bytes) -> None:
        """(Re)create the codec context for a new SPS/PPS."""
        context = av.CodecContext.create("h264", "r")
        context.extradata = config
        context.flags |= Flags.low_delay
        # Slice threading adds no frame delay; frame threading would add one frame per thread.
        context.thread_type = "SLICE"
        self._context = context
        self._need_keyframe = True
        log.info("decoder configured (%d bytes of SPS/PPS)", len(config))

    def _resync(self) -> None:
        self._need_keyframe = True
        if self._request_keyframe is not None:
            self._request_keyframe()


def _to_qimage(frame: av.VideoFrame) -> QImage:
    """Convert a decoded frame to an RGB ``QImage`` that owns its pixel data."""
    rgb = frame.to_ndarray(format="rgb24")
    height, width, _ = rgb.shape
    image = QImage(rgb.data, width, height, 3 * width, QImage.Format.Format_RGB888)
    return image.copy()  # detach from the numpy buffer, which is freed on return

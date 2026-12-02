"""Recording: stream-copy to .mkv, remux to .mp4 on stop, disk-space checks.

:class:`Recorder` is a :class:`~mirror.network.server.VideoSink`. It never
decodes or re-encodes: each packet from the phone is written to disk as it is.

* While recording, the file is Matroska (``.mkv``) because that stays playable
  after a crash or power loss.
* When a file is closed it is remuxed to ``.mp4`` (faststart) on a background
  thread, and the ``.mkv`` is deleted only if that worked.
* A new SPS/PPS in the middle of a recording (rotation, resolution change)
  closes the current file and starts the next one, ``..._part2``, because one
  stream-copied file can only describe one video format.

Nothing here depends on Qt. Callbacks run on whichever thread caused them (the
session thread, the caller of :meth:`Recorder.stop`, or a remux thread).
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import av

from mirror.config import DISK_STOP_BYTES, DISK_WARN_BYTES

log = logging.getLogger(__name__)

#: Seconds between free-space checks while recording.
DISK_CHECK_INTERVAL = 1.0

_MICROSECONDS = Fraction(1, 1_000_000)
_UNSAFE_IN_FILE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class RecorderError(Exception):
    """Recording cannot start. The message is meant to be shown to the user."""


@dataclass(frozen=True, slots=True)
class RecordingResult:
    """One finished recording file."""

    #: The final file: the ``.mp4``, or the ``.mkv`` if converting failed.
    #: ``None`` if nothing usable was written.
    path: Path | None
    duration_s: float
    size_bytes: int
    frames: int
    #: What went wrong, if anything. A result can have both a path and an error
    #: (the recording was kept as ``.mkv``).
    error: str | None = None


def format_size(size_bytes: float) -> str:
    """Return a short human-readable size such as ``"1.4 GB"``."""
    if size_bytes >= 1024**3:
        return f"{size_bytes / 1024**3:.1f} GB"
    return f"{size_bytes / 1024**2:.0f} MB"


def free_disk_space(folder: Path) -> int:
    """Return the free bytes on the drive that holds ``folder``."""
    return shutil.disk_usage(folder).free


def safe_file_stem(device: str) -> str:
    """Turn a device name into something Windows accepts in a file name."""
    stem = _UNSAFE_IN_FILE_NAME.sub("", device)
    stem = "_".join(stem.split()).strip("._")
    return stem or "phone"


def remux_to_mp4(source: Path, target: Path) -> int:
    """Copy the video stream of ``source`` into a faststart MP4. Returns the packet count.

    Raises on any failure; the caller removes a partial ``target``.
    """
    with av.open(str(source)) as inp:
        in_stream = inp.streams.video[0]
        with av.open(str(target), "w", format="mp4", options={"movflags": "faststart"}) as out:
            out_stream = out.add_stream_from_template(in_stream)
            packets = 0
            for packet in inp.demux(in_stream):
                if packet.dts is None:  # the flush packet at the end of the input
                    continue
                packet.stream = out_stream
                out.mux(packet)
                packets += 1
    with av.open(str(target)) as check:
        written = check.streams.video[0].frames
    if packets == 0 or written != packets:
        raise RuntimeError(f"MP4 has {written} frames, expected {packets}")
    return packets


class _Segment:
    """One open ``.mkv`` file."""

    def __init__(self, path: Path, config: bytes, keyframe: bytes) -> None:
        self.path = path
        self.frames = 0
        self.first_pts: int | None = None
        self.last_time = -1  # microseconds from the start of the file
        self.frame_interval = 0
        self._container = av.open(str(path), "w", format="matroska")
        try:
            # The probe carries the phone's real SPS/PPS into the file header.
            # add_stream("h264") would write an x264 encoder's own instead.
            with av.open(io.BytesIO(config + keyframe), format="h264") as probe:
                self._stream = self._container.add_stream_from_template(probe.streams.video[0])
            self._stream.time_base = _MICROSECONDS
        except Exception:
            self._container.close()
            raise

    def write(self, pts_us: int, keyframe: bool, data: bytes) -> None:
        if self.first_pts is None:
            self.first_pts = pts_us
        elapsed = pts_us - self.first_pts
        if elapsed <= self.last_time:  # the protocol forbids it; keep the file valid anyway
            elapsed = self.last_time + 1
        if self.frames:
            self.frame_interval = elapsed - self.last_time
        packet = av.Packet(data)
        packet.pts = packet.dts = elapsed
        packet.duration = self.frame_interval
        packet.time_base = _MICROSECONDS
        packet.is_keyframe = keyframe
        packet.stream = self._stream
        self._container.mux(packet)
        self.last_time = elapsed
        self.frames += 1

    @property
    def duration_s(self) -> float:
        return (self.last_time + self.frame_interval) / 1e6 if self.frames else 0.0

    def close(self) -> None:
        self._container.close()


class Recorder:
    """Records one session's video. Use one instance per press of Record."""

    def __init__(
        self,
        save_dir: Path,
        device: str,
        *,
        request_keyframe: Callable[[], object] | None = None,
        on_file_started: Callable[[Path], None] | None = None,
        on_stopped: Callable[[str], None] | None = None,
        on_file_finished: Callable[[RecordingResult], None] | None = None,
        on_warning: Callable[[str], None] | None = None,
        free_space: Callable[[Path], int] = free_disk_space,
        warn_bytes: int = DISK_WARN_BYTES,
        stop_bytes: int = DISK_STOP_BYTES,
    ) -> None:
        """Create a recorder (not started yet).

        :param save_dir: folder for the recordings; created by :meth:`start`.
        :param device: phone name, used in the file name.
        :param request_keyframe: asks the phone for a keyframe so the file can
            start right away.
        :param on_file_started: a ``.mkv`` was opened (its path is given).
        :param on_stopped: recording ended, with the reason. Called once. Files
            may still be converting; ``on_file_finished`` follows for each.
        :param on_file_finished: one file is final (converted, or failed).
        :param on_warning: free space dropped below ``warn_bytes``.
        :param free_space: returns the free bytes for a folder (replaceable in tests).
        """
        self._save_dir = save_dir
        self._device = device
        self._request_keyframe = request_keyframe
        self._on_file_started = on_file_started
        self._on_stopped = on_stopped
        self._on_file_finished = on_file_finished
        self._on_warning = on_warning
        self._free_space = free_space
        self._warn_bytes = warn_bytes
        self._stop_bytes = stop_bytes

        self._lock = threading.RLock()
        self._events: list[Callable[[], None]] = []
        self._active = False
        self._config: bytes | None = None
        self._segment: _Segment | None = None
        self._base_name = ""
        self._part = 0
        self._warned = False
        self._next_disk_check = 0.0
        self._finished_duration = 0.0
        self._finalizers: list[threading.Thread] = []
        #: Bytes of video written so far, over all files of this recording.
        self.bytes_written = 0

    # ------------------------------------------------------------------ public API

    @property
    def is_active(self) -> bool:
        """True from :meth:`start` until the recording stops (for any reason)."""
        return self._active

    @property
    def elapsed_s(self) -> float:
        """Seconds of video written so far, over all files of this recording."""
        with self._lock:
            current = self._segment.duration_s if self._segment else 0.0
            return self._finished_duration + current

    def start(self) -> None:
        """Arm the recorder: the file opens at the next keyframe.

        Raises :class:`RecorderError` when the folder cannot be used or the
        drive has less than the stop threshold free.
        """
        try:
            self._save_dir.mkdir(parents=True, exist_ok=True)
            free = self._free_space(self._save_dir)
        except OSError as exc:
            raise RecorderError(f"Cannot use the recordings folder {self._save_dir}: {exc}") from exc
        if free < self._stop_bytes:
            raise RecorderError(
                f"Not enough free disk space to record: {format_size(free)} free, "
                f"at least {format_size(self._stop_bytes)} needed."
            )
        with self._lock:
            if self._active or self._finalizers:
                raise RecorderError("This recorder was already used.")
            self._active = True
            self._base_name = self._unique_base_name()
            self._check_disk(free)
        self._flush_events()
        if self._request_keyframe is not None:
            self._request_keyframe()
        log.info("recording armed: %s in %s (%s free)", self._base_name, self._save_dir, format_size(free))

    def stop(self, reason: str = "stopped") -> None:
        """Stop recording and finalize the file in the background. Safe to call twice."""
        with self._lock:
            self._stop_locked(reason)
        self._flush_events()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until every file is final. Returns False if ``timeout`` ran out."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            threads = list(self._finalizers)
        for thread in threads:
            thread.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                return False
        return True

    # ------------------------------------------------- VideoSink (session thread)

    def on_video_config(self, config: bytes) -> None:
        """Remember the SPS/PPS. A changed one ends the current file."""
        with self._lock:
            if self._segment is not None and config != self._config:
                log.info("video format changed while recording; starting a new file")
                self._close_segment()
            self._config = config
        self._flush_events()

    def on_video_frame(self, pts_us: int, keyframe: bool, data: bytes) -> None:
        """Write one access unit. The first one written to a file is a keyframe."""
        with self._lock:
            if self._active:
                self._write(pts_us, keyframe, data)
        self._flush_events()

    def on_stream_end(self) -> None:
        """The phone is gone: finalize what was recorded."""
        self.stop("phone disconnected")

    # ------------------------------------------------------------------- internals

    def _write(self, pts_us: int, keyframe: bool, data: bytes) -> None:
        """Caller holds the lock."""
        try:
            if self._segment is None:
                if not keyframe or self._config is None:
                    return
                self._open_segment(data)
            assert self._segment is not None
            self._segment.write(pts_us, keyframe, data)
        except Exception as exc:  # disk full, folder removed, drive unplugged, muxer error
            log.exception("recording failed while writing")
            self._stop_locked(f"write error: {exc}")
            return
        self.bytes_written += len(data)
        now = time.monotonic()
        if now >= self._next_disk_check:
            self._next_disk_check = now + DISK_CHECK_INTERVAL
            try:
                self._check_disk(self._free_space(self._save_dir))
            except OSError as exc:
                log.warning("cannot read free disk space: %s", exc)

    def _check_disk(self, free: int) -> None:
        """Warn once below the warning threshold, stop below the stop threshold."""
        if free < self._stop_bytes and (self._segment is not None):
            log.warning("stopping the recording: only %s free", format_size(free))
            self._stop_locked(f"disk almost full ({format_size(free)} free)")
        elif free < self._warn_bytes and not self._warned:
            self._warned = True
            self._emit(
                self._on_warning,
                f"Low disk space: {format_size(free)} free. "
                f"Recording stops at {format_size(self._stop_bytes)}.",
            )

    def _open_segment(self, keyframe: bytes) -> None:
        assert self._config is not None
        self._part += 1
        suffix = "" if self._part == 1 else f"_part{self._part}"
        path = self._save_dir / f"{self._base_name}{suffix}.mkv"
        self._segment = _Segment(path, self._config, keyframe)
        log.info("recording to %s", path)
        self._emit(self._on_file_started, path)

    def _close_segment(self) -> None:
        """Close the open file and convert it on a background thread. Caller holds the lock."""
        segment, self._segment = self._segment, None
        if segment is None:
            return
        self._finished_duration += segment.duration_s
        error = None
        try:
            segment.close()
        except Exception as exc:
            log.exception("error closing %s", segment.path)
            error = str(exc)
        thread = threading.Thread(
            target=self._finalize, args=(segment, error), name=f"remux-{segment.path.stem}"
        )  # not a daemon: the app must not exit in the middle of a conversion
        self._finalizers.append(thread)
        thread.start()

    def _stop_locked(self, reason: str) -> None:
        if not self._active:
            return
        self._active = False
        self._close_segment()
        log.info("recording stopped: %s", reason)
        self._emit(self._on_stopped, reason)

    def _finalize(self, segment: _Segment, close_error: str | None) -> None:
        """Remux thread: .mkv → .mp4, then report the result."""
        try:
            result = self._convert(segment, close_error)
        except Exception as exc:  # never lose the report, whatever went wrong
            log.exception("finalizing %s failed", segment.path)
            result = RecordingResult(segment.path, segment.duration_s, 0, segment.frames, str(exc))
        log.info("recording finished: %s", result)
        if self._on_file_finished is not None:
            try:
                self._on_file_finished(result)
            except Exception:
                log.exception("on_file_finished callback failed")

    def _convert(self, segment: _Segment, close_error: str | None) -> RecordingResult:
        mkv = segment.path
        if segment.frames == 0:
            mkv.unlink(missing_ok=True)
            return RecordingResult(None, 0.0, 0, 0, close_error or "no video was written")
        mp4 = mkv.with_suffix(".mp4")
        final, error = mkv, None
        try:
            needed = mkv.stat().st_size
            free = self._free_space(mkv.parent)
            if free < needed:
                raise OSError(f"needs {format_size(needed)} free, only {format_size(free)} left")
            remux_to_mp4(mkv, mp4)
        except Exception as exc:
            log.exception("could not convert %s to MP4", mkv)
            error = f"Could not convert to MP4 ({exc}). The recording was kept as {mkv.name}."
            try:
                mp4.unlink(missing_ok=True)
            except OSError as unlink_exc:
                log.warning("could not remove partial %s: %s", mp4, unlink_exc)
        else:
            final = mp4
            try:
                mkv.unlink()
            except OSError as exc:
                log.warning("could not remove %s after converting: %s", mkv, exc)
        try:
            size = final.stat().st_size
        except OSError:
            size = 0
        return RecordingResult(final, segment.duration_s, size, segment.frames, error)

    def _unique_base_name(self) -> str:
        """``<device>_<date>_<time>``, with a counter if that name is taken."""
        base = f"{safe_file_stem(self._device)}_{datetime.now():%Y-%m-%d_%H-%M-%S}"
        candidate, counter = base, 1
        while any((self._save_dir / f"{candidate}{ext}").exists() for ext in (".mkv", ".mp4")):
            counter += 1
            candidate = f"{base}_{counter}"
        return candidate

    def _emit(self, callback: Callable[..., None] | None, *args: object) -> None:
        """Queue a callback; it runs after the lock is released."""
        if callback is not None:
            self._events.append(lambda: callback(*args))

    def _flush_events(self) -> None:
        with self._lock:
            events, self._events = self._events, []
        for event in events:
            try:
                event()
            except Exception:
                log.exception("recorder callback failed")

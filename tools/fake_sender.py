"""Stream a test H.264 video to the desktop app using the PhoneMirror protocol.

Lets you test the desktop app without a phone. It behaves like the Android app:
handshake, VIDEO_CONFIG, real-time VIDEO_FRAME packets with keyframe flags, and
it answers ``request_keyframe``, ``ping`` and ``stop``.

Examples (run with the desktop app's Python so PyAV is available)::

    python tools/fake_sender.py                       # moving test pattern, until Ctrl+C
    python tools/fake_sender.py --seconds 10 --fps 60
    python tools/fake_sender.py --file clip.h264      # raw Annex-B H.264 file
"""

from __future__ import annotations

import argparse
import logging
import re
import socket
import sys
import threading
import time
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from av.codec.context import Flags
from av.video.frame import PictureType

try:
    from mirror.protocol import packets as proto
except ImportError:  # running from a checkout without `pip install -e desktop-app`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop-app" / "src"))
    from mirror.protocol import packets as proto

log = logging.getLogger("fake_sender")

_START_CODE = re.compile(b"\x00\x00\x01")
_NAL_SPS, _NAL_PPS, _NAL_IDR = 7, 8, 5


def split_nal_units(data: bytes) -> list[bytes]:
    """Split Annex-B data into NAL units (without start codes)."""
    starts = [m.end() for m in _START_CODE.finditer(data)]
    units = []
    for index, start in enumerate(starts):
        end = starts[index + 1] - 3 if index + 1 < len(starts) else len(data)
        unit = data[start:end].rstrip(b"\x00")  # drops the extra 00 of a 4-byte start code
        if unit:
            units.append(unit)
    return units


def split_access_unit(data: bytes) -> tuple[bytes, bytes, bool]:
    """Separate one access unit into ``(config, frame, is_keyframe)``.

    ``config`` holds any SPS/PPS found (Annex-B, may be empty); ``frame`` holds
    every other NAL unit.
    """
    config, frame, keyframe = bytearray(), bytearray(), False
    for unit in split_nal_units(data):
        nal_type = unit[0] & 0x1F
        target = config if nal_type in (_NAL_SPS, _NAL_PPS) else frame
        target += b"\x00\x00\x00\x01" + unit
        keyframe = keyframe or nal_type == _NAL_IDR
    return bytes(config), bytes(frame), keyframe


class PatternSource:
    """Encodes a moving test pattern with x264, one access unit per frame."""

    def __init__(self, width: int, height: int, fps: int, bitrate: int) -> None:
        """Open the encoder. ``width`` and ``height`` should be multiples of 16."""
        self.width, self.height, self.fps = width, height, fps
        encoder = av.CodecContext.create("libx264", "w")
        encoder.width, encoder.height, encoder.pix_fmt = width, height, "yuv420p"
        encoder.time_base = Fraction(1, fps)
        encoder.framerate = Fraction(fps, 1)
        encoder.bit_rate = bitrate
        encoder.gop_size = fps  # one keyframe per second, like the phone
        encoder.flags |= Flags.global_header  # SPS/PPS in extradata, not in every keyframe
        encoder.options = {
            "preset": "ultrafast",
            "tune": "zerolatency",
            "forced-idr": "1",
            "x264-params": "scenecut=0",
        }
        self._encoder = encoder
        self._index = 0
        self._force_keyframe = False
        self._background = self._make_background()

    def request_keyframe(self) -> None:
        """Make the next frame an IDR frame."""
        self._force_keyframe = True

    def frames(self) -> Iterator[tuple[bytes, bytes, bool]]:
        """Yield ``(config, frame, is_keyframe)`` forever."""
        while True:
            frame = av.VideoFrame.from_ndarray(self._draw(self._index), format="rgb24")
            frame.pts = self._index
            if self._force_keyframe:
                self._force_keyframe = False
                frame.pict_type = PictureType.I
            self._index += 1
            for packet in self._encoder.encode(frame):
                config, data, keyframe = split_access_unit(bytes(packet))
                yield config or bytes(self._encoder.extradata or b""), data, keyframe

    def _make_background(self) -> np.ndarray:
        colors = [(192, 192, 192), (192, 192, 0), (0, 192, 192), (0, 192, 0),
                  (192, 0, 192), (192, 0, 0), (0, 0, 192), (24, 24, 24)]
        image = np.zeros((self.height, self.width, 3), np.uint8)
        band = self.height / len(colors)
        for i, color in enumerate(colors):
            image[int(i * band) : int((i + 1) * band)] = color
        return image

    def _draw(self, index: int) -> np.ndarray:
        """Colour bands, a bar sweeping left to right once every 2 s, a bouncing box, a frame counter."""
        w, h = self.width, self.height
        image = self._background.copy()
        bar = max(8, w // 40)
        x = int((index % (2 * self.fps)) / (2 * self.fps) * w)
        image[:, x : x + bar] = 255
        box = w // 6
        span = max(1, h - box)
        y = abs((index * max(2, h // (3 * self.fps))) % (2 * span) - span)
        image[y : y + box, (w - box) // 2 : (w + box) // 2] = (255, 128, 0)
        cell = max(4, w // 20)
        for bit in range(16):  # frame number in binary, most significant bit on the left
            color = 255 if (index >> (15 - bit)) & 1 else 0
            image[cell : 2 * cell, cell + bit * cell : cell + (bit + 1) * cell - 2] = color
        return image


class FileSource:
    """Reads a raw Annex-B H.264 file, one access unit per packet."""

    def __init__(self, path: Path, fps: int) -> None:
        """Open the file and read its size from the stream."""
        self._container = av.open(str(path), format="h264")
        stream = self._container.streams.video[0]
        self.width, self.height, self.fps = stream.codec_context.width, stream.codec_context.height, fps
        self._stream = stream

    def request_keyframe(self) -> None:
        """A file cannot produce keyframes on demand; the request is ignored."""
        log.info("keyframe requested; ignored when playing a file")

    def frames(self) -> Iterator[tuple[bytes, bytes, bool]]:
        """Yield ``(config, frame, is_keyframe)`` until the file ends."""
        config = b""
        for packet in self._container.demux(self._stream):
            if packet.size == 0:
                continue
            found, data, keyframe = split_access_unit(bytes(packet))
            config = found or config
            if data:
                yield config, data, keyframe


class FakeSender:
    """Connects to the desktop app and streams a source using the wire protocol."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 47800,
        *,
        width: int = 720,
        height: int = 1600,
        fps: int = 30,
        bitrate: int = 4_000_000,
        device: str = "FakePhone",
        seconds: float = 0.0,
        realtime: bool = True,
        source_file: Path | None = None,
    ) -> None:
        """Configure the sender. ``seconds=0`` streams until stopped."""
        self.host, self.port = host, port
        self.device, self.bitrate = device, bitrate
        self.seconds, self.realtime = seconds, realtime
        self._source: PatternSource | FileSource = (
            FileSource(source_file, fps) if source_file else PatternSource(width, height, fps, bitrate)
        )
        self._stop = threading.Event()
        self._send_lock = threading.Lock()
        self.frames_sent = 0
        self.keyframes_sent = 0
        self.keyframe_requests = 0
        self.stop_reason: str | None = None

    def stop(self) -> None:
        """Ask a running :meth:`run` to finish."""
        self._stop.set()

    def run(self) -> int:
        """Stream until done. Returns the number of frames sent.

        Raises :class:`ConnectionError` when the server rejects the handshake.
        """
        source = self._source
        with socket.create_connection((self.host, self.port), timeout=5) as sock:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._handshake(sock)
            sock.settimeout(None)
            reader = threading.Thread(target=self._read_controls, args=(sock,), name="fake-rx", daemon=True)
            reader.start()
            try:
                self._send_frames(sock, source)
                self._stop.set()  # from here on, the server closing the socket is expected
                self._send(sock, proto.encode_control("stop", reason="fake sender finished"))
            except OSError as exc:
                self.stop_reason = self.stop_reason or f"connection lost: {exc}"
            finally:
                self._stop.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # the server already closed the connection
                reader.join(timeout=2)
        return self.frames_sent

    # ------------------------------------------------------------------ internals

    def _handshake(self, sock: socket.socket) -> None:
        hello = proto.ClientHello(
            device=self.device, width=self._source.width, height=self._source.height,
            fps=self._source.fps, bitrate=self.bitrate,
        )
        sock.sendall(proto.encode_handshake(hello.to_dict()))
        length = proto.decode_handshake_length(_recv_exact(sock, 4))
        reply = proto.decode_handshake_body(_recv_exact(sock, length))
        if reply.get("ok") is not True:
            raise ConnectionError(f"server rejected the connection: {reply.get('error', reply)}")
        log.info("connected to %s (protocol %s)", reply.get("server"), reply.get("version"))

    def _send_frames(self, sock: socket.socket, source: PatternSource | FileSource) -> None:
        fps = source.fps
        base_pts = time.monotonic_ns() // 1000  # arbitrary origin, as on a real phone
        started = time.monotonic()
        sent_config = b""
        limit = int(self.seconds * fps) if self.seconds > 0 else None
        for index, (config, data, keyframe) in enumerate(source.frames()):
            if self._stop.is_set() or (limit is not None and index >= limit):
                break
            if self.realtime:
                delay = started + index / fps - time.monotonic()
                if delay > 0 and self._stop.wait(delay):
                    break
            if config and config != sent_config:
                self._send(sock, proto.encode_video_config(config))
                sent_config = config
            pts = base_pts + index * 1_000_000 // fps
            self._send(sock, proto.encode_video_frame(data, pts=pts, keyframe=keyframe))
            self.frames_sent += 1
            self.keyframes_sent += keyframe

    def _send(self, sock: socket.socket, data: bytes) -> None:
        with self._send_lock:
            sock.sendall(data)

    def _read_controls(self, sock: socket.socket) -> None:
        parser = proto.PacketParser(require_config=False)
        try:
            while not self._stop.is_set():
                data = sock.recv(65536)
                if not data:
                    if not self._stop.is_set():
                        self.stop_reason = self.stop_reason or "server closed the connection"
                    break
                for packet in parser.feed(data):
                    if packet.type is proto.PacketType.CONTROL:
                        self._on_control(sock, proto.decode_control(packet.payload))
        except (OSError, proto.ProtocolError) as exc:
            if not self._stop.is_set():
                self.stop_reason = self.stop_reason or f"receive failed: {exc}"
        finally:
            self._stop.set()

    def _on_control(self, sock: socket.socket, message: dict) -> None:
        cmd = message["cmd"]
        if cmd == "request_keyframe":
            self.keyframe_requests += 1
            self._source.request_keyframe()
        elif cmd == "ping":
            self._send(sock, proto.encode_control("pong", t=message.get("t", 0)))
        elif cmd == "stop":
            self.stop_reason = f"server sent stop ({message.get('reason', '')})"
            self._stop.set()
        else:
            log.info("ignoring control %s", message)


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("connection closed during handshake")
        data += chunk
    return bytes(data)


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1", help="desktop app address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=47800)
    parser.add_argument("--width", type=int, default=720, help="pattern width, multiple of 16")
    parser.add_argument("--height", type=int, default=1600, help="pattern height, multiple of 16")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--bitrate", type=int, default=4_000_000)
    parser.add_argument("--seconds", type=float, default=0.0, help="stop after this long (default: run until Ctrl+C)")
    parser.add_argument("--device", default="FakePhone", help="device name sent in the handshake")
    parser.add_argument("--file", type=Path, default=None, help="send this raw Annex-B .h264 file instead of the pattern")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    if args.width % 16 or args.height % 16:
        parser.error("--width and --height must be multiples of 16")

    sender = FakeSender(
        args.host, args.port, width=args.width, height=args.height, fps=args.fps,
        bitrate=args.bitrate, device=args.device, seconds=args.seconds, source_file=args.file,
    )
    try:
        sender.run()
    except KeyboardInterrupt:
        sender.stop()
    except OSError as exc:  # includes a rejected handshake and "connection refused"
        log.error("%s", exc)
        log.error("Is the desktop app running and listening on %s:%d?", args.host, args.port)
        return 2
    log.info(
        "sent %d frames (%d keyframes, %d keyframe requests)%s",
        sender.frames_sent, sender.keyframes_sent, sender.keyframe_requests,
        f"; {sender.stop_reason}" if sender.stop_reason else "",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

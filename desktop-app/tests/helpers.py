"""Small fakes shared by the network tests."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from mirror.network.server import ServerListener, Session
from mirror.protocol import packets as proto

HELLO = proto.ClientHello(device="TestPhone", width=640, height=368, fps=30, bitrate=1_000_000)


class CollectingSink:
    """VideoSink that records everything it is given."""

    def __init__(self) -> None:
        self.configs: list[bytes] = []
        self.frames: list[tuple[int, bool, bytes]] = []
        self.ended = threading.Event()

    def on_video_config(self, config: bytes) -> None:
        self.configs.append(config)

    def on_video_frame(self, pts_us: int, keyframe: bool, data: bytes) -> None:
        self.frames.append((pts_us, keyframe, data))

    def on_stream_end(self) -> None:
        self.ended.set()


class RecordingListener(ServerListener):
    """ServerListener that attaches a sink to each session and records events."""

    def __init__(self) -> None:
        self.sink = CollectingSink()
        self.started = threading.Event()
        self.ended = threading.Event()
        self.sessions: list[Session] = []
        self.end_reasons: list[str] = []
        self.controls: list[dict[str, Any]] = []

    def on_session_started(self, session: Session) -> None:
        session.add_sink(self.sink)
        self.sessions.append(session)
        self.started.set()

    def on_session_ended(self, session: Session, reason: str) -> None:
        self.end_reasons.append(reason)
        self.ended.set()

    def on_control(self, session: Session, message: dict[str, Any]) -> None:
        self.controls.append(message)


def recv_exact(sock: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return bytes(data)


def read_reply(sock: socket.socket) -> dict[str, Any]:
    length = proto.decode_handshake_length(recv_exact(sock, 4))
    return proto.decode_handshake_body(recv_exact(sock, length))


def connect(port: int, hello: dict[str, Any] | None = None) -> tuple[socket.socket, dict[str, Any]]:
    """Connect, send a hello (default: a valid one) and return the socket and the reply."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(proto.encode_handshake(HELLO.to_dict() if hello is None else hello))
    return sock, read_reply(sock)


def read_controls(sock: socket.socket, until: Callable[[list[dict[str, Any]]], bool], timeout: float = 5) -> list[dict[str, Any]]:
    """Read CONTROL messages from the server until ``until(messages)`` is true."""
    parser = proto.PacketParser(require_config=False)
    messages: list[dict[str, Any]] = []
    deadline = time.monotonic() + timeout
    while not until(messages):
        sock.settimeout(max(0.01, deadline - time.monotonic()))
        data = sock.recv(65536)
        if not data:
            break
        messages += [proto.decode_control(p.payload) for p in parser.feed(data)]
    return messages


def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def closed_by_peer(sock: socket.socket, timeout: float = 5.0) -> bool:
    """True if the peer closes the connection within ``timeout`` (discarding any data)."""
    sock.settimeout(timeout)
    try:
        while sock.recv(65536):
            pass
    except TimeoutError:
        return False
    except OSError:
        return True
    return True

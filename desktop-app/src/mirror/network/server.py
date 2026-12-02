"""TCP server for incoming phone connections.

:class:`StreamServer` listens and accepts. Each accepted connection gets its own
thread, which performs the handshake and then runs a :class:`Session` until the
phone disconnects. Nothing here depends on Qt: the UI observes the server through
a :class:`ServerListener` and receives video through :class:`VideoSink` objects.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from itertools import count
from typing import Any, Protocol

from mirror.config import DEFAULT_PORT, SERVER_NAME
from mirror.protocol.packets import (
    ClientHello,
    Packet,
    PacketParser,
    PacketType,
    ProtocolError,
    decode_control,
    decode_handshake_body,
    decode_handshake_length,
    encode_control,
    encode_handshake,
    server_reply_error,
    server_reply_ok,
)

log = logging.getLogger(__name__)

HANDSHAKE_TIMEOUT = 5.0
PING_INTERVAL = 2.0
IDLE_TIMEOUT = 10.0
_POLL_INTERVAL = 0.5
_RECV_SIZE = 256 * 1024


class VideoSink(Protocol):
    """Receives the video of one session. Called on the session's reader thread.

    Implementations must return quickly (enqueue, or write one packet to disk).
    """

    def on_video_config(self, config: bytes) -> None:
        """A new SPS/PPS arrived. The next frame delivered will be a keyframe."""

    def on_video_frame(self, pts_us: int, keyframe: bool, data: bytes) -> None:
        """One Annex-B access unit arrived."""

    def on_stream_end(self) -> None:
        """The session is over. No more calls follow."""


class ServerListener(Protocol):
    """Observer for server events. Subclass it to inherit the no-op defaults.

    All methods are called on a session's own thread, never on the UI thread.
    """

    def on_session_started(self, session: Session) -> None:
        """Handshake succeeded. Attach sinks here: no packet has been read yet."""

    def on_session_ended(self, session: Session, reason: str) -> None:
        """The session is closed and its sinks have been told."""

    def on_control(self, session: Session, message: dict[str, Any]) -> None:
        """A CONTROL message that the session does not handle itself (e.g. ``rotate``)."""

    def on_connection_rejected(self, address: tuple[str, int], reason: str) -> None:
        """A phone connected but its handshake was refused (wrong version, busy, ...)."""


class Session:
    """One connected phone: reads packets, answers pings, feeds the sinks."""

    _ids = count(1)

    def __init__(
        self,
        sock: socket.socket,
        address: tuple[str, int],
        hello: ClientHello,
        listener: ServerListener,
        *,
        ping_interval: float = PING_INTERVAL,
        idle_timeout: float = IDLE_TIMEOUT,
    ) -> None:
        """Wrap an accepted socket whose handshake has already succeeded."""
        self.id = next(self._ids)
        self.hello = hello
        self.address = address
        self._sock = sock
        self._listener = listener
        self._ping_interval = ping_interval
        self._idle_timeout = idle_timeout
        self._parser = PacketParser()
        self._send_lock = threading.Lock()
        self._sink_lock = threading.Lock()
        self._sinks: list[VideoSink] = []
        self._config: bytes | None = None
        self._need_keyframe = True
        self._closing = threading.Event()
        self._close_reason = "closed"
        # Counters read by the UI once a second. Plain ints: updates are atomic enough.
        self.frames_received = 0
        self.frames_dropped = 0
        self.video_bytes = 0
        self.rtt_ms: int | None = None

    def __repr__(self) -> str:
        return f"<Session #{self.id} {self.hello.device!r} {self.address[0]}:{self.address[1]}>"

    # ------------------------------------------------------------------ public API

    def add_sink(self, sink: VideoSink) -> None:
        """Attach a sink. If a config is already known the sink gets it immediately."""
        with self._sink_lock:
            self._sinks.append(sink)
            if self._config is not None:
                self._call_sink(sink, "on_video_config", self._config)

    def remove_sink(self, sink: VideoSink) -> None:
        """Detach a sink. Unknown sinks are ignored."""
        with self._sink_lock:
            if sink in self._sinks:
                self._sinks.remove(sink)

    def send_control(self, cmd: str, **fields: Any) -> bool:
        """Send a CONTROL message to the phone. Returns False if the send failed."""
        data = encode_control(cmd, **fields)
        try:
            with self._send_lock:
                self._sock.sendall(data)
        except OSError as exc:
            log.warning("%r: could not send %s: %s", self, cmd, exc)
            return False
        return True

    def request_keyframe(self) -> bool:
        """Ask the phone for a keyframe as soon as possible."""
        return self.send_control("request_keyframe")

    def close(self, reason: str = "closed by desktop") -> None:
        """End the session from any thread. The reader thread does the cleanup."""
        if self._closing.is_set():
            return
        self._close_reason = reason
        self._closing.set()
        self.send_control("stop", reason=reason)
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already disconnected

    # ---------------------------------------------------------------- reader thread

    def run(self) -> None:
        """Read until the session ends. Blocks; called on the connection thread."""
        log.info("%r: started %dx%d @%dfps", self, self.hello.width, self.hello.height, self.hello.fps)
        reason = "phone disconnected"
        try:
            self._listener.on_session_started(self)
            reason = self._read_loop()
        except ProtocolError as exc:
            reason = f"protocol error: {exc}"
            log.warning("%r: %s", self, reason)
        except OSError as exc:
            reason = self._close_reason if self._closing.is_set() else f"connection lost: {exc}"
        except Exception:
            reason = "internal error (see log)"
            log.exception("%r: unexpected error in the reader", self)
        finally:
            self._finish(reason)

    def _read_loop(self) -> str:
        self._sock.settimeout(_POLL_INTERVAL)
        last_received = last_ping = time.monotonic()
        while not self._closing.is_set():
            now = time.monotonic()
            if now - last_ping >= self._ping_interval:
                self.send_control("ping", t=int(now * 1000))
                last_ping = now
            try:
                data = self._sock.recv(_RECV_SIZE)
            except TimeoutError:
                if time.monotonic() - last_received > self._idle_timeout:
                    return f"no data for {self._idle_timeout:.0f} s"
                continue
            if not data:
                return self._close_reason if self._closing.is_set() else "phone disconnected"
            last_received = time.monotonic()
            for packet in self._parser.feed(data):
                stop_reason = self._dispatch(packet)
                if stop_reason is not None:
                    return stop_reason
        return self._close_reason

    def _dispatch(self, packet: Packet) -> str | None:
        """Handle one packet. Returns a reason string when the session should end."""
        if packet.type is PacketType.VIDEO_FRAME:
            self.frames_received += 1
            self.video_bytes += len(packet.payload)
            if self._need_keyframe and not packet.is_keyframe:
                self.frames_dropped += 1
                return None
            self._need_keyframe = False
            with self._sink_lock:
                for sink in self._sinks:
                    self._call_sink(sink, "on_video_frame", packet.pts, packet.is_keyframe, packet.payload)
        elif packet.type is PacketType.VIDEO_CONFIG:
            log.info("%r: video config, %d bytes", self, len(packet.payload))
            with self._sink_lock:
                self._config = packet.payload
                self._need_keyframe = True
                for sink in self._sinks:
                    self._call_sink(sink, "on_video_config", packet.payload)
        elif packet.type is PacketType.CONTROL:
            return self._handle_control(decode_control(packet.payload))
        # AUDIO_FRAME: reserved for version 2, validated by the parser and skipped.
        return None

    def _handle_control(self, message: dict[str, Any]) -> str | None:
        cmd = message["cmd"]
        if cmd == "ping":
            self.send_control("pong", t=message.get("t", 0))
        elif cmd == "pong":
            sent = message.get("t")
            if isinstance(sent, int) and not isinstance(sent, bool):
                self.rtt_ms = max(0, int(time.monotonic() * 1000) - sent)
        elif cmd == "stop":
            return f"phone stopped ({message.get('reason', 'no reason given')})"
        elif cmd == "rotate":
            log.info("%r: rotate %s", self, message)
            self._listener.on_control(self, message)
        else:
            log.info("%r: ignoring unknown control command %r", self, cmd)
        return None

    def _call_sink(self, sink: VideoSink, method: str, *args: Any) -> None:
        try:
            getattr(sink, method)(*args)
        except Exception:
            log.exception("%r: sink %r failed in %s", self, sink, method)

    def _finish(self, reason: str) -> None:
        self._closing.set()
        with self._sink_lock:
            sinks, self._sinks = self._sinks, []
        for sink in sinks:
            self._call_sink(sink, "on_stream_end")
        try:
            self._sock.close()
        except OSError as exc:
            log.debug("%r: error closing socket: %s", self, exc)
        log.info(
            "%r: ended (%s), %d frames, %.1f MB",
            self, reason, self.frames_received, self.video_bytes / 1e6,
        )
        try:
            self._listener.on_session_ended(self, reason)
        except Exception:
            log.exception("%r: listener failed in on_session_ended", self)


class StreamServer:
    """Listens for phones and runs one :class:`Session` per accepted connection."""

    def __init__(
        self,
        listener: ServerListener,
        *,
        host: str = "0.0.0.0",
        port: int = DEFAULT_PORT,
        max_sessions: int = 1,
        handshake_timeout: float = HANDSHAKE_TIMEOUT,
        ping_interval: float = PING_INTERVAL,
        idle_timeout: float = IDLE_TIMEOUT,
    ) -> None:
        """Configure the server. Nothing is bound until :meth:`start`.

        :param max_sessions: how many phones may be connected at once. Version 1
            of the app uses 1; the server itself has no single-phone assumption.
        """
        self._listener = listener
        self._host = host
        self._port = port
        self._max_sessions = max_sessions
        self._handshake_timeout = handshake_timeout
        self._ping_interval = ping_interval
        self._idle_timeout = idle_timeout
        self._socket: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._sessions: list[Session] = []
        self._pending: set[socket.socket] = set()
        self._threads: list[threading.Thread] = []

    @property
    def port(self) -> int:
        """The port actually bound (useful when constructed with port 0)."""
        return self._port

    @property
    def sessions(self) -> list[Session]:
        """A snapshot of the currently connected sessions."""
        with self._lock:
            return list(self._sessions)

    def start(self) -> None:
        """Bind and start accepting. Raises :class:`OSError` if the port is unavailable."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                # Windows: refuse to share the port with another process.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self._host, self._port))
            sock.listen(8)
        except OSError:
            sock.close()
            raise
        sock.settimeout(_POLL_INTERVAL)
        self._port = sock.getsockname()[1]
        self._socket = sock
        self._stopping.clear()
        self._accept_thread = threading.Thread(target=self._accept_loop, name="accept", daemon=True)
        self._accept_thread.start()
        log.info("listening on %s:%d", self._host, self._port)

    def stop(self) -> None:
        """Stop accepting, close every session and wait for the threads to finish."""
        self._stopping.set()
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        with self._lock:
            sessions = list(self._sessions)
            pending = list(self._pending)
            threads = list(self._threads)
        for session in sessions:
            session.close("desktop app closed")
        for sock in pending:
            _close_quietly(sock)
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=3)
            self._accept_thread = None
        for thread in threads:
            thread.join(timeout=3)
            if thread.is_alive():
                log.warning("connection thread %s did not stop in time", thread.name)
        log.info("server stopped")

    # ------------------------------------------------------------------- internals

    def _accept_loop(self) -> None:
        sock = self._socket
        assert sock is not None
        while not self._stopping.is_set():
            try:
                conn, address = sock.accept()
            except TimeoutError:
                continue
            except OSError as exc:
                if not self._stopping.is_set():
                    log.error("accept failed, server is no longer listening: %s", exc)
                return
            thread = threading.Thread(
                target=self._serve_connection,
                args=(conn, address),
                name=f"conn-{address[0]}:{address[1]}",
                daemon=True,
            )
            with self._lock:
                self._pending.add(conn)
                self._threads = [t for t in self._threads if t.is_alive()] + [thread]
            thread.start()

    def _serve_connection(self, conn: socket.socket, address: tuple[str, int]) -> None:
        log.info("connection from %s:%d", *address)
        session: Session | None = None
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            session = self._handshake(conn, address)
        except ProtocolError as exc:
            log.warning("rejected %s:%d: %s", *address, exc)
            self._reply(conn, server_reply_error(str(exc)))
            try:
                self._listener.on_connection_rejected(address, str(exc))
            except Exception:
                log.exception("listener failed in on_connection_rejected")
        except OSError as exc:
            log.warning("handshake with %s:%d failed: %s", *address, exc)
        finally:
            with self._lock:
                self._pending.discard(conn)
            if session is None:
                _close_quietly(conn)
        if session is None:
            return
        try:
            session.run()
        finally:
            with self._lock:
                if session in self._sessions:
                    self._sessions.remove(session)

    def _handshake(self, conn: socket.socket, address: tuple[str, int]) -> Session:
        """Read and validate the hello, reply, and register the new session."""
        deadline = time.monotonic() + self._handshake_timeout
        length = decode_handshake_length(_recv_exact(conn, 4, deadline))
        hello = ClientHello.from_dict(decode_handshake_body(_recv_exact(conn, length, deadline)))
        session = Session(
            conn, address, hello, self._listener,
            ping_interval=self._ping_interval, idle_timeout=self._idle_timeout,
        )
        with self._lock:
            if self._stopping.is_set():
                raise ProtocolError("server is shutting down")
            if len(self._sessions) >= self._max_sessions:
                busy_with = self._sessions[0].hello.device
                raise ProtocolError(f"busy: already mirroring {busy_with}")
            self._sessions.append(session)
        try:
            conn.settimeout(self._handshake_timeout)
            conn.sendall(encode_handshake(server_reply_ok(SERVER_NAME)))
        except OSError:
            with self._lock:
                self._sessions.remove(session)
            raise
        return session

    def _reply(self, conn: socket.socket, message: dict[str, Any]) -> None:
        try:
            conn.settimeout(1.0)
            conn.sendall(encode_handshake(message))
        except OSError as exc:
            log.debug("could not send handshake reply: %s", exc)


def _recv_exact(sock: socket.socket, size: int, deadline: float) -> bytes:
    """Read exactly ``size`` bytes or raise. ``deadline`` is a ``time.monotonic`` value."""
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise TimeoutError("handshake timed out")
        sock.settimeout(timeout)
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("connection closed during handshake")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _close_quietly(sock: socket.socket) -> None:
    try:
        sock.close()
    except OSError as exc:
        log.debug("error closing socket: %s", exc)

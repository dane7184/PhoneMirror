"""Handshake and session behaviour of the TCP server, over real loopback sockets."""

from __future__ import annotations

import socket
import struct
from collections.abc import Iterator

import pytest
from helpers import (
    HELLO,
    CollectingSink,
    RecordingListener,
    closed_by_peer,
    connect,
    read_controls,
    wait_until,
)

from mirror.network.server import StreamServer
from mirror.protocol import packets as proto

CONFIG = b"\x00\x00\x00\x01\x67cfg\x00\x00\x00\x01\x68pps"


@pytest.fixture
def listener() -> RecordingListener:
    return RecordingListener()


@pytest.fixture
def server(listener: RecordingListener) -> Iterator[StreamServer]:
    srv = StreamServer(listener, host="127.0.0.1", port=0, handshake_timeout=1.0, ping_interval=0.2, idle_timeout=1.5)
    srv.start()
    yield srv
    srv.stop()


# --------------------------------------------------------------------- handshake


def test_handshake_accepts_a_valid_hello(server: StreamServer, listener: RecordingListener) -> None:
    sock, reply = connect(server.port)
    with sock:
        assert reply == {"ok": True, "server": "PhoneMirror-Desktop", "version": 1}
        assert listener.started.wait(2)
        assert listener.sessions[0].hello == HELLO
        assert len(server.sessions) == 1


@pytest.mark.parametrize(
    ("change", "error"),
    [({"version": 2}, "unsupported protocol version 2"), ({"codec": "vp9"}, "unsupported codec")],
)
def test_handshake_rejects_and_closes(server: StreamServer, listener: RecordingListener, change: dict, error: str) -> None:
    sock, reply = connect(server.port, {**HELLO.to_dict(), **change})
    with sock:
        assert reply["ok"] is False
        assert error in reply["error"]
        assert closed_by_peer(sock)
    assert not listener.started.is_set()
    assert server.sessions == []


def test_handshake_with_absurd_length_is_closed(server: StreamServer) -> None:
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
        sock.sendall(struct.pack(">I", 0x7FFFFFFF))
        assert closed_by_peer(sock)


def test_handshake_times_out(server: StreamServer, listener: RecordingListener) -> None:
    with socket.create_connection(("127.0.0.1", server.port), timeout=5) as sock:
        sock.sendall(b"\x00\x00")  # never finishes the length prefix
        assert closed_by_peer(sock, timeout=4)
    assert not listener.started.is_set()


def test_second_phone_is_rejected_as_busy_then_accepted_after_the_first_leaves(
    server: StreamServer, listener: RecordingListener
) -> None:
    first, reply = connect(server.port)
    assert reply["ok"] is True
    second, busy = connect(server.port)
    with second:
        assert busy["ok"] is False
        assert "busy" in busy["error"] and "TestPhone" in busy["error"]
    first.close()
    assert listener.ended.wait(3)
    assert wait_until(lambda: server.sessions == [])
    third, reply = connect(server.port)
    with third:
        assert reply["ok"] is True


def test_port_in_use_raises(server: StreamServer) -> None:
    other = StreamServer(RecordingListener(), host="127.0.0.1", port=server.port)
    with pytest.raises(OSError):
        other.start()


# ----------------------------------------------------------------------- session


def test_video_reaches_the_sink_and_delta_frames_before_a_keyframe_are_dropped(
    server: StreamServer, listener: RecordingListener
) -> None:
    sock, _ = connect(server.port)
    with sock:
        sock.sendall(
            proto.encode_video_config(CONFIG)
            + proto.encode_video_frame(b"p0", pts=10, keyframe=False)  # dropped: no keyframe yet
            + proto.encode_video_frame(b"k1", pts=20, keyframe=True)
            + proto.encode_video_frame(b"p2", pts=30, keyframe=False)
            + proto.encode_video_config(CONFIG + b"2")  # encoder restart
            + proto.encode_video_frame(b"p3", pts=40, keyframe=False)  # dropped again
            + proto.encode_video_frame(b"k4", pts=50, keyframe=True)
        )
        assert wait_until(lambda: len(listener.sink.frames) == 3)
    assert listener.sink.configs == [CONFIG, CONFIG + b"2"]
    assert listener.sink.frames == [(20, True, b"k1"), (30, False, b"p2"), (50, True, b"k4")]
    session = listener.sessions[0]
    assert (session.frames_received, session.frames_dropped) == (5, 2)
    assert listener.ended.wait(3)
    assert listener.sink.ended.is_set()
    assert listener.end_reasons == ["phone disconnected"]


def test_sink_added_late_gets_the_current_config(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        sock.sendall(proto.encode_video_config(CONFIG))
        assert wait_until(lambda: listener.sink.configs == [CONFIG])
        late = CollectingSink()
        listener.sessions[0].add_sink(late)
        assert late.configs == [CONFIG]


@pytest.mark.parametrize(
    ("bad_bytes", "reason"),
    [
        (proto.HEADER.pack(9, 0, 0, 0), "unknown packet type 9"),
        (proto.HEADER.pack(1, 0, 0, proto.MAX_PAYLOAD + 1), "exceeds"),
        (proto.encode_video_frame(b"x", pts=0, keyframe=True), "before any VIDEO_CONFIG"),
        (proto.encode_packet(proto.PacketType.CONTROL, b"not json"), "not valid JSON"),
        (proto.encode_packet(proto.PacketType.CONTROL, b"{}"), 'no string "cmd"'),
    ],
)
def test_malformed_data_closes_the_connection(
    server: StreamServer, listener: RecordingListener, bad_bytes: bytes, reason: str
) -> None:
    sock, _ = connect(server.port)
    with sock:
        sock.sendall(bad_bytes)
        assert closed_by_peer(sock)
    assert listener.ended.wait(3)
    assert listener.end_reasons[0].startswith("protocol error")
    assert reason in listener.end_reasons[0]
    assert wait_until(lambda: server.sessions == [])


def test_server_pings_and_answers_pings(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        sock.sendall(proto.encode_control("ping", t=42))
        messages = read_controls(
            sock, lambda m: {"cmd": "pong", "t": 42} in m and any(x["cmd"] == "ping" for x in m)
        )
        assert {"cmd": "pong", "t": 42} in messages
        ping = next(m for m in messages if m["cmd"] == "ping")
        sock.sendall(proto.encode_control("pong", t=ping["t"]))
        assert wait_until(lambda: listener.sessions[0].rtt_ms is not None)


def test_request_keyframe_reaches_the_phone(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        assert listener.started.wait(2)
        assert listener.sessions[0].request_keyframe()
        messages = read_controls(sock, lambda m: {"cmd": "request_keyframe"} in m)
        assert {"cmd": "request_keyframe"} in messages


def test_phone_stop_ends_the_session_with_its_reason(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        sock.sendall(proto.encode_control("stop", reason="user"))
        assert listener.ended.wait(3)
    assert listener.end_reasons == ["phone stopped (user)"]


def test_rotate_is_forwarded_and_unknown_commands_are_ignored(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        sock.sendall(
            proto.encode_control("from_the_future", x=1)
            + proto.encode_packet(proto.PacketType.AUDIO_FRAME, b"aac")
            + proto.encode_control("rotate", width=368, height=640, rotation=90)
        )
        assert wait_until(lambda: len(listener.controls) == 1)
        assert listener.controls[0]["rotation"] == 90
        assert not listener.ended.is_set()


def test_silent_phone_is_dropped_after_the_idle_timeout(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        assert listener.ended.wait(4)  # we never answer the pings
    assert "no data" in listener.end_reasons[0]


def test_desktop_close_sends_stop_and_disconnects(server: StreamServer, listener: RecordingListener) -> None:
    sock, _ = connect(server.port)
    with sock:
        assert listener.started.wait(2)
        listener.sessions[0].close("test says goodbye")
        messages = read_controls(sock, lambda m: any(x["cmd"] == "stop" for x in m))
        assert {"cmd": "stop", "reason": "test says goodbye"} in messages
        assert closed_by_peer(sock)
    assert listener.ended.wait(3)
    assert listener.end_reasons == ["test says goodbye"]


def test_server_stop_ends_sessions(listener: RecordingListener) -> None:
    srv = StreamServer(listener, host="127.0.0.1", port=0)
    srv.start()
    sock, _ = connect(srv.port)
    with sock:
        assert listener.started.wait(2)
        srv.stop()
        assert listener.ended.is_set()
        assert closed_by_peer(sock)
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", srv.port), timeout=1)

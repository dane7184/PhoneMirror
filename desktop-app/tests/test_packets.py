"""Packet and handshake encoding, decoding and malformed-input rejection."""

from __future__ import annotations

import json
import struct

import pytest

from mirror.protocol import packets as proto
from mirror.protocol.packets import PacketParser, PacketType, ProtocolError

CONFIG = b"\x00\x00\x00\x01\x67\x64\x00\x1f\x00\x00\x00\x01\x68\xee\x3c\x80"
HELLO = {
    "version": 1, "device": "Pixel 7", "width": 1080, "height": 2400,
    "fps": 30, "bitrate": 8_000_000, "codec": "h264", "audio": False,
}


# ----------------------------------------------------------------------- packets


def test_header_is_14_bytes_big_endian() -> None:
    wire = proto.encode_packet(PacketType.VIDEO_FRAME, b"abc", pts=0x0102030405060708, flags=1)
    assert proto.HEADER_SIZE == 14
    assert wire[:14] == bytes([1, 1, 1, 2, 3, 4, 5, 6, 7, 8, 0, 0, 0, 3])
    assert wire[14:] == b"abc"


def test_request_keyframe_matches_the_worked_example_in_the_doc() -> None:
    wire = proto.encode_control("request_keyframe")
    assert wire[:14].hex() == "0300" + "00" * 8 + "0000001a"
    assert wire[14:] == b'{"cmd":"request_keyframe"}'


def test_round_trip_all_packet_types() -> None:
    wire = (
        proto.encode_video_config(CONFIG)
        + proto.encode_video_frame(b"\x00\x00\x00\x01\x65key", pts=1_000, keyframe=True)
        + proto.encode_video_frame(b"\x00\x00\x00\x01\x41p", pts=34_333, keyframe=False)
        + proto.encode_packet(PacketType.AUDIO_FRAME, b"aac", pts=5)
        + proto.encode_control("rotate", width=2400, height=1088, rotation=90)
    )
    config, key, delta, audio, control = PacketParser().feed(wire)
    assert (config.type, config.payload, config.pts, config.flags) == (PacketType.VIDEO_CONFIG, CONFIG, 0, 0)
    assert (key.type, key.is_keyframe, key.pts) == (PacketType.VIDEO_FRAME, True, 1_000)
    assert (delta.is_keyframe, delta.pts, delta.payload) == (False, 34_333, b"\x00\x00\x00\x01\x41p")
    assert (audio.type, audio.payload) == (PacketType.AUDIO_FRAME, b"aac")
    assert proto.decode_control(control.payload) == {
        "cmd": "rotate", "width": 2400, "height": 1088, "rotation": 90,
    }


def test_negative_pts_round_trips() -> None:
    (packet,) = PacketParser(require_config=False).feed(
        proto.encode_video_frame(b"x", pts=-5, keyframe=False)
    )
    assert packet.pts == -5


def test_parser_handles_data_split_at_every_byte() -> None:
    wire = proto.encode_video_config(CONFIG) + proto.encode_video_frame(b"frame" * 50, pts=7, keyframe=True)
    parser = PacketParser()
    got = [packet for i in range(len(wire)) for packet in parser.feed(wire[i : i + 1])]
    assert [p.type for p in got] == [PacketType.VIDEO_CONFIG, PacketType.VIDEO_FRAME]
    assert got[1].payload == b"frame" * 50
    assert parser.pending_bytes == 0


def test_parser_keeps_an_incomplete_packet_buffered() -> None:
    wire = proto.encode_control("ping", t=1)
    parser = PacketParser()
    assert parser.feed(wire[:-1]) == []
    assert parser.pending_bytes == len(wire) - 1
    assert len(parser.feed(wire[-1:])) == 1


def test_empty_control_payload_is_parsed_then_rejected_as_control() -> None:
    (packet,) = PacketParser().feed(proto.encode_packet(PacketType.CONTROL, b""))
    with pytest.raises(ProtocolError):
        proto.decode_control(packet.payload)


def test_encode_rejects_oversized_payload() -> None:
    with pytest.raises(ValueError):
        proto.encode_packet(PacketType.VIDEO_FRAME, bytes(proto.MAX_PAYLOAD + 1))


# --------------------------------------------------------------------- malformed


def test_rejects_unknown_packet_type() -> None:
    with pytest.raises(ProtocolError, match="unknown packet type 9"):
        PacketParser().feed(proto.HEADER.pack(9, 0, 0, 0))


def test_rejects_oversized_length_before_reading_the_payload() -> None:
    header = proto.HEADER.pack(PacketType.VIDEO_CONFIG, 0, 0, proto.MAX_PAYLOAD + 1)
    with pytest.raises(ProtocolError, match="exceeds"):
        PacketParser().feed(header)


def test_accepts_payload_of_exactly_the_maximum_size() -> None:
    wire = proto.encode_packet(PacketType.VIDEO_CONFIG, bytes(proto.MAX_PAYLOAD))
    (packet,) = PacketParser().feed(wire)
    assert len(packet.payload) == proto.MAX_PAYLOAD


@pytest.mark.parametrize("packet_type", [PacketType.VIDEO_CONFIG, PacketType.VIDEO_FRAME])
def test_rejects_empty_video_packets(packet_type: PacketType) -> None:
    parser = PacketParser(require_config=False)
    with pytest.raises(ProtocolError, match="empty payload"):
        parser.feed(proto.HEADER.pack(packet_type, 0, 0, 0))


def test_rejects_frame_before_config() -> None:
    with pytest.raises(ProtocolError, match="before any VIDEO_CONFIG"):
        PacketParser().feed(proto.encode_video_frame(b"x", pts=0, keyframe=True))


@pytest.mark.parametrize(
    "payload",
    [b"\xff\xfe", b"{not json", b"[1,2]", b'"text"', b"{}", b'{"cmd":5}', b'{"command":"ping"}'],
)
def test_rejects_malformed_control(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        proto.decode_control(payload)


# --------------------------------------------------------------------- handshake


def test_handshake_round_trip() -> None:
    wire = proto.encode_handshake(HELLO)
    length = proto.decode_handshake_length(wire[:4])
    assert length == len(wire) - 4 == struct.unpack(">I", wire[:4])[0]
    hello = proto.ClientHello.from_dict(proto.decode_handshake_body(wire[4:]))
    assert hello.to_dict() == HELLO


def test_hello_ignores_unknown_fields() -> None:
    hello = proto.ClientHello.from_dict({**HELLO, "token": "abc", "future": [1]})
    assert hello.device == "Pixel 7"


def test_server_replies() -> None:
    assert proto.server_reply_ok("PhoneMirror-Desktop") == {
        "ok": True, "server": "PhoneMirror-Desktop", "version": 1,
    }
    assert proto.server_reply_error("nope") == {"ok": False, "error": "nope"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"version": 2}, "unsupported protocol version 2"),
        ({"version": "1"}, "version"),
        ({"version": True}, "version"),
        ({"codec": "hevc"}, "unsupported codec"),
        ({"device": ""}, "device name"),
        ({"device": "x" * 65}, "device name"),
        ({"width": 0}, "width"),
        ({"height": 9000}, "height"),
        ({"fps": 0}, "fps"),
        ({"bitrate": -1}, "bitrate"),
        ({"audio": "no"}, "audio"),
        ({"width": 1080.0}, "width"),
    ],
)
def test_hello_validation(change: dict, message: str) -> None:
    with pytest.raises(ProtocolError, match=message):
        proto.ClientHello.from_dict({**HELLO, **change})


@pytest.mark.parametrize("missing", list(HELLO))
def test_hello_requires_every_field(missing: str) -> None:
    data = {k: v for k, v in HELLO.items() if k != missing}
    with pytest.raises(ProtocolError, match=missing):
        proto.ClientHello.from_dict(data)


@pytest.mark.parametrize("length", [0, proto.MAX_HANDSHAKE + 1, 0xFFFFFFFF])
def test_rejects_bad_handshake_length(length: int) -> None:
    with pytest.raises(ProtocolError):
        proto.decode_handshake_length(struct.pack(">I", length))


@pytest.mark.parametrize("body", [b"\xff", b"{", json.dumps([HELLO]).encode(), b"null"])
def test_rejects_bad_handshake_body(body: bytes) -> None:
    with pytest.raises(ProtocolError):
        proto.decode_handshake_body(body)

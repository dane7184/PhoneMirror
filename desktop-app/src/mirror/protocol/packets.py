"""Encoding and decoding of the PhoneMirror wire protocol (docs/PROTOCOL.md).

Pure Python: no sockets, no threads, no Qt. Everything that reads bytes from
the network goes through :class:`PacketParser` or the handshake helpers here,
so malformed input is rejected in exactly one place.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

PROTOCOL_VERSION = 1

#: ``type uint8 | flags uint8 | pts int64 | length uint32``, big-endian.
HEADER = struct.Struct(">BBqI")
HEADER_SIZE = HEADER.size  # 14

MAX_PAYLOAD = 8 * 1024 * 1024
MAX_HANDSHAKE = 65536
HANDSHAKE_LENGTH = struct.Struct(">I")

FLAG_KEYFRAME = 0x01


class ProtocolError(Exception):
    """The peer sent data that violates the protocol. The connection must be closed."""


class PacketType(IntEnum):
    """Packet type byte."""

    VIDEO_CONFIG = 0
    VIDEO_FRAME = 1
    AUDIO_FRAME = 2
    CONTROL = 3


@dataclass(frozen=True, slots=True)
class Packet:
    """One decoded packet."""

    type: PacketType
    flags: int
    pts: int
    payload: bytes

    @property
    def is_keyframe(self) -> bool:
        """True when the keyframe flag (bit 0) is set."""
        return bool(self.flags & FLAG_KEYFRAME)


# --------------------------------------------------------------------------- packets


def encode_packet(packet_type: PacketType, payload: bytes, *, pts: int = 0, flags: int = 0) -> bytes:
    """Return the wire bytes (header + payload) for one packet."""
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload of {len(payload)} bytes exceeds the {MAX_PAYLOAD} byte limit")
    return HEADER.pack(int(packet_type), flags & 0xFF, pts, len(payload)) + payload


def encode_video_config(config: bytes) -> bytes:
    """Encode a VIDEO_CONFIG packet (SPS + PPS, Annex-B)."""
    return encode_packet(PacketType.VIDEO_CONFIG, config)


def encode_video_frame(data: bytes, *, pts: int, keyframe: bool) -> bytes:
    """Encode a VIDEO_FRAME packet (one Annex-B access unit)."""
    return encode_packet(
        PacketType.VIDEO_FRAME, data, pts=pts, flags=FLAG_KEYFRAME if keyframe else 0
    )


def encode_control(cmd: str, **fields: Any) -> bytes:
    """Encode a CONTROL packet such as ``encode_control("ping", t=123)``."""
    body = json.dumps({"cmd": cmd, **fields}, separators=(",", ":")).encode("utf-8")
    return encode_packet(PacketType.CONTROL, body)


def decode_control(payload: bytes) -> dict[str, Any]:
    """Parse a CONTROL payload. Raises :class:`ProtocolError` when it is malformed."""
    message = _decode_json_object(payload, "CONTROL payload")
    if not isinstance(message.get("cmd"), str):
        raise ProtocolError('CONTROL payload has no string "cmd"')
    return message


class PacketParser:
    """Incremental packet parser.

    Feed it whatever ``recv`` returned; it returns the packets completed so far
    and keeps the remainder. Any protocol violation raises :class:`ProtocolError`,
    after which the parser must not be used again.
    """

    def __init__(self, *, require_config: bool = True) -> None:
        """Create a parser.

        :param require_config: reject a VIDEO_FRAME that arrives before any
            VIDEO_CONFIG (true for the phone → laptop direction).
        """
        self._buffer = bytearray()
        self._require_config = require_config
        self._seen_config = False

    def feed(self, data: bytes) -> list[Packet]:
        """Add received bytes and return every packet that is now complete."""
        self._buffer += data
        packets: list[Packet] = []
        offset = 0
        available = len(self._buffer)
        while available - offset >= HEADER_SIZE:
            type_byte, flags, pts, length = HEADER.unpack_from(self._buffer, offset)
            packet_type = self._check_header(type_byte, length)
            end = offset + HEADER_SIZE + length
            if end > available:
                break
            payload = bytes(self._buffer[offset + HEADER_SIZE : end])
            packets.append(Packet(packet_type, flags, pts, payload))
            offset = end
        if offset:
            del self._buffer[:offset]
        return packets

    @property
    def pending_bytes(self) -> int:
        """Number of buffered bytes that do not yet form a complete packet."""
        return len(self._buffer)

    def _check_header(self, type_byte: int, length: int) -> PacketType:
        try:
            packet_type = PacketType(type_byte)
        except ValueError:
            raise ProtocolError(f"unknown packet type {type_byte}") from None
        if length > MAX_PAYLOAD:
            raise ProtocolError(f"payload length {length} exceeds the {MAX_PAYLOAD} byte limit")
        if packet_type in (PacketType.VIDEO_CONFIG, PacketType.VIDEO_FRAME) and length == 0:
            raise ProtocolError(f"{packet_type.name} with empty payload")
        if packet_type is PacketType.VIDEO_CONFIG:
            self._seen_config = True
        elif packet_type is PacketType.VIDEO_FRAME and self._require_config and not self._seen_config:
            raise ProtocolError("VIDEO_FRAME before any VIDEO_CONFIG")
        return packet_type


# ------------------------------------------------------------------------- handshake


@dataclass(frozen=True, slots=True)
class ClientHello:
    """The handshake message the phone sends first."""

    device: str
    width: int
    height: int
    fps: int
    bitrate: int
    codec: str = "h264"
    audio: bool = False
    version: int = PROTOCOL_VERSION

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready dictionary, in the field order of the protocol doc."""
        return {
            "version": self.version,
            "device": self.device,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "bitrate": self.bitrate,
            "codec": self.codec,
            "audio": self.audio,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClientHello:
        """Validate a decoded hello. Raises :class:`ProtocolError` with a readable reason."""
        version = _field(data, "version", int)
        if version != PROTOCOL_VERSION:
            raise ProtocolError(f"unsupported protocol version {version}")
        codec = _field(data, "codec", str)
        if codec != "h264":
            raise ProtocolError(f"unsupported codec {codec!r}")
        device = _field(data, "device", str).strip()
        if not 1 <= len(device) <= 64:
            raise ProtocolError("device name must be 1 to 64 characters")
        return cls(
            device=device,
            width=_ranged(data, "width", 16, 8192),
            height=_ranged(data, "height", 16, 8192),
            fps=_ranged(data, "fps", 1, 240),
            bitrate=_ranged(data, "bitrate", 1, 2**31 - 1),
            codec=codec,
            audio=_field(data, "audio", bool),
            version=version,
        )


def encode_handshake(message: dict[str, Any]) -> bytes:
    """Return ``uint32 length`` + UTF-8 JSON for one handshake message."""
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    if not 1 <= len(body) <= MAX_HANDSHAKE:
        raise ValueError(f"handshake of {len(body)} bytes is outside 1..{MAX_HANDSHAKE}")
    return HANDSHAKE_LENGTH.pack(len(body)) + body


def decode_handshake_length(prefix: bytes) -> int:
    """Validate the 4-byte length prefix of a handshake message and return the length."""
    if len(prefix) != HANDSHAKE_LENGTH.size:
        raise ProtocolError("truncated handshake length")
    (length,) = HANDSHAKE_LENGTH.unpack(prefix)
    if not 1 <= length <= MAX_HANDSHAKE:
        raise ProtocolError(f"handshake length {length} is outside 1..{MAX_HANDSHAKE}")
    return length


def decode_handshake_body(body: bytes) -> dict[str, Any]:
    """Parse the JSON body of a handshake message into a dictionary."""
    return _decode_json_object(body, "handshake")


def server_reply_ok(server_name: str) -> dict[str, Any]:
    """Build the reply that accepts a client."""
    return {"ok": True, "server": server_name, "version": PROTOCOL_VERSION}


def server_reply_error(error: str) -> dict[str, Any]:
    """Build the reply that rejects a client."""
    return {"ok": False, "error": error}


# --------------------------------------------------------------------------- helpers


def _decode_json_object(data: bytes, what: str) -> dict[str, Any]:
    try:
        value = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise ProtocolError(f"{what} is not valid UTF-8") from None
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"{what} is not valid JSON: {exc.msg}") from None
    if not isinstance(value, dict):
        raise ProtocolError(f"{what} is not a JSON object")
    return value


def _field(data: dict[str, Any], name: str, kind: type) -> Any:
    if name not in data:
        raise ProtocolError(f'handshake is missing "{name}"')
    value = data[name]
    # bool is a subclass of int in Python; do not accept true/false as a number.
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ProtocolError(f'handshake field "{name}" must be {kind.__name__}')
    return value


def _ranged(data: dict[str, Any], name: str, low: int, high: int) -> int:
    value: int = _field(data, name, int)
    if not low <= value <= high:
        raise ProtocolError(f'handshake field "{name}"={value} is outside {low}..{high}')
    return value

# PhoneMirror wire protocol, version 1

This file is the single source of truth. The Android app, the desktop app and
`tools/fake_sender.py` must all follow it. Change this file first, then the code.

## 1. Transport

| Item | Value |
|---|---|
| Transport | TCP, one connection per streaming session |
| Server | Laptop, listening on `0.0.0.0` |
| Client | Phone (or `fake_sender.py`) |
| Default port | **47800** (configurable on both sides) |
| Byte order | All integers are **big-endian** |
| Socket options | `TCP_NODELAY` on both sides |

USB mode uses the same protocol: `adb reverse tcp:47800 tcp:47800`, then the
phone connects to `127.0.0.1:47800`.

Pairing QR codes contain `phonemirror://<ip>:<port>`.

## 2. Handshake

Each side sends exactly one handshake message: a `uint32` byte length followed
by that many bytes of UTF-8 JSON (one JSON object, no trailing data).

```
+----------------+----------------------+
| length  uint32 | JSON  (length bytes) |
+----------------+----------------------+
```

Limits: `1 <= length <= 65536`. The server closes the connection if the client
handshake has not fully arrived within **5 seconds**.

### 2.1 Client hello (phone → laptop)

```json
{"version":1,"device":"Pixel 7","width":1080,"height":2400,"fps":30,"bitrate":8000000,"codec":"h264","audio":false}
```

| Field | Type | Rules |
|---|---|---|
| `version` | int | Protocol version. Must be `1`. |
| `device` | string | Display name, 1–64 characters. Used in recording file names. |
| `width`, `height` | int | Encoded size in pixels at session start, each 16–8192. |
| `fps` | int | Target frame rate, 1–240. |
| `bitrate` | int | Target bitrate in bits per second, > 0. |
| `codec` | string | Must be `"h264"`. |
| `audio` | bool | `false` in version 1. |

Unknown fields are ignored, so later versions can add optional fields.

`width` and `height` describe the stream at session start only. The SPS inside
`VIDEO_CONFIG` is authoritative, and the size may change mid-session (rotation).

### 2.2 Server reply (laptop → phone)

Accepted:

```json
{"ok":true,"server":"PhoneMirror-Desktop","version":1}
```

Rejected (the server closes the connection right after sending):

```json
{"ok":false,"error":"unsupported protocol version 2"}
```

The server rejects a hello when it is not a JSON object, a required field is
missing or has the wrong type or range, `version` is not `1`, `codec` is not
`"h264"`, or the server is already busy with another phone (version 1 accepts
one phone at a time). If the handshake framing itself is broken (bad length,
invalid UTF-8, invalid JSON) the server may close without replying.

The client must not send packets until it has received `"ok":true`.

## 3. Packets

After a successful handshake both directions carry a sequence of packets.
Every packet has a 14-byte header:

```
 offset  size  field
 0       1     type     uint8
 1       1     flags    uint8
 2       8     pts      int64   presentation time in microseconds
 10      4     length   uint32  payload size in bytes
 14      n     payload
```

`length` must be `<= 8388608` (8 MiB).

### 3.1 Packet types

| Type | Name | Direction | Payload |
|---|---|---|---|
| `0` | `VIDEO_CONFIG` | phone → laptop | SPS + PPS, Annex-B |
| `1` | `VIDEO_FRAME` | phone → laptop | One H.264 access unit, Annex-B |
| `2` | `AUDIO_FRAME` | phone → laptop | AAC. Reserved for version 2. |
| `3` | `CONTROL` | both | UTF-8 JSON object |

### 3.2 `VIDEO_CONFIG` (type 0)

- Payload: the SPS and PPS NAL units, each with an Annex-B start code
  (`00 00 00 01` or `00 00 01`). On Android this is the MediaCodec output buffer
  flagged `BUFFER_FLAG_CODEC_CONFIG`, sent unchanged.
- `flags` = 0, `pts` = 0, `length` > 0.
- Sent once before the first frame, and **again after every encoder restart**
  (rotation, resolution change).
- The first `VIDEO_FRAME` after a `VIDEO_CONFIG` must be a keyframe. The
  receiver drops non-key frames until it has seen one.

### 3.3 `VIDEO_FRAME` (type 1)

- Payload: exactly one complete access unit in Annex-B format. `length` > 0.
- `flags` bit 0 (`0x01`) = **keyframe** (IDR). Other bits are reserved.
- Keyframes are not required to repeat SPS/PPS in-band. The receiver keeps the
  latest `VIDEO_CONFIG` and supplies it to the decoder and the recorder.
- A `VIDEO_FRAME` before any `VIDEO_CONFIG` is a protocol error.
- The sender may drop non-key frames when its send queue is full. It must never
  drop a `VIDEO_CONFIG`, and after dropping a keyframe it must send another one
  before any further non-key frames.

### 3.4 Timestamps

- `pts` is in microseconds, from one monotonic clock on the sender, with an
  arbitrary origin. Receivers rebase it (for example so a recording starts at 0).
- `pts` never decreases within a session and **does not reset** when the
  encoder restarts.
- Version 1 has no B-frames, so decode order equals presentation order and
  dts = pts.

### 3.5 `AUDIO_FRAME` (type 2)

Reserved. A version 1 sender never sends it. A version 1 receiver validates the
header, then skips the payload.

### 3.6 `CONTROL` (type 3)

- Payload: one UTF-8 JSON object with a string field `"cmd"`. Keep it under
  64 KiB. `flags` = 0, `pts` = 0.
- A receiver ignores (and logs) a `cmd` it does not know, and ignores unknown
  extra fields.

| `cmd` | Direction | Fields | Meaning |
|---|---|---|---|
| `request_keyframe` | laptop → phone | none | Produce a keyframe as soon as possible. |
| `rotate` | phone → laptop | `width`, `height` (int), `rotation` (0, 90, 180, 270) | The encoder is restarting at a new size. Sent just before the new `VIDEO_CONFIG`. Informational: the SPS stays authoritative. |
| `stop` | both | `reason` (string, optional) | The sender is ending the session and will close the socket. |
| `ping` | both | `t` (int, sender's clock in ms) | Liveness probe. |
| `pong` | both | `t` (echoed from the `ping`) | Reply to `ping`. |

Examples:

```json
{"cmd":"request_keyframe"}
{"cmd":"rotate","width":2400,"height":1088,"rotation":90}
{"cmd":"stop","reason":"user"}
{"cmd":"ping","t":123456}
{"cmd":"pong","t":123456}
```

Worked example, `request_keyframe` on the wire (14-byte header + 26-byte payload):

```
03 00  00 00 00 00 00 00 00 00  00 00 00 1A  7B 22 63 6D 64 22 3A ...
type flags          pts            length    {  "  c  m  d  "  :
```

## 4. Liveness

- The laptop sends `ping` every 2 seconds. The phone answers each with `pong`.
- Either side closes the connection when it has received **no bytes for
  10 seconds**.
- A still screen keeps producing frames (the encoder repeats the previous
  frame), so video normally keeps the link alive by itself.

## 5. Errors and closing

Any of the following is malformed data. The receiver logs it and **closes the
connection** without trying to resynchronise:

- unknown packet `type`
- `length` greater than 8 MiB
- `VIDEO_CONFIG` or `VIDEO_FRAME` with `length` 0
- `VIDEO_FRAME` before the first `VIDEO_CONFIG`
- `CONTROL` payload that is not valid UTF-8, not valid JSON, not a JSON object,
  or has no string `"cmd"`
- a video or audio packet sent laptop → phone

Normal end of session: either side may send `CONTROL stop` and then closes the
socket. A plain TCP close (including one that cuts a packet short) is treated
as a disconnect, not as a protocol error. In every case the laptop finalizes a
running recording.

## 6. Versioning

- `version` in the handshake is a single integer. A server that does not
  support the client's version replies `"ok":false`.
- Adding an optional handshake field or a new `CONTROL` command does not need a
  version bump (unknown ones are ignored).
- Adding a packet type, changing the header, or changing the meaning of an
  existing field needs a new version.

Planned for version 2: `AUDIO_FRAME` payload format and the `"audio":true`
handshake, mDNS service type for discovery.

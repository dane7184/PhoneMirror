# Architecture

Two programs and one protocol (`docs/PROTOCOL.md`). Video flows one way, phone
to laptop. Control messages flow both ways on the same TCP connection.

```
 Android phone                                   Windows laptop
 ─────────────                                   ──────────────
 MediaProjection                                 StreamServer (accept thread)
   └ VirtualDisplay                                └ Session (reader thread, one per phone)
       └ Surface ─► MediaCodec H.264                   ├─► Decoder thread ─► newest QImage ─► MainWindow
                      └ PacketWriter                   ├─► Recorder (stream copy) ─► .mkv ─► .mp4
                          └ bounded queue              └─► Stats (fps, bitrate)
                              └ StreamClient ══ TCP 47800 ══►
                                             ◄══ CONTROL (request_keyframe, ping, stop)
```

## Android app (`android-app/`)

| Class | Responsibility |
|---|---|
| `ui/MainActivity` | Address field, settings, Start/Stop, status line. Asks for capture consent each session. |
| `ui/QrScanActivity` | Scans `phonemirror://ip:port` (Phase 4). |
| `capture/ScreenCaptureService` | Foreground service (type `mediaProjection`). Owns the session lifecycle: notification, projection, encoder, client. |
| `capture/VideoEncoder` | MediaCodec H.264 with an input Surface. Emits config and frame buffers, handles keyframe requests and restarts. |
| `network/StreamClient` | Connect, handshake, send loop on a coroutine, receive loop for CONTROL. |
| `protocol/PacketWriter` | Pure Kotlin encoding of handshake and packets. No Android types, so it is unit-testable on the JVM. |
| `settings/StreamSettings` | Resolution, bitrate, fps, last address. Persisted in SharedPreferences. |

Rules that shape the design:

- **Android 14+ order of operations:** consent result → start foreground service
  with the notification → `getMediaProjection` → register
  `MediaProjection.Callback` → `createVirtualDisplay`.
- **Backpressure:** the encoder callback never blocks on the network. It offers
  packets to a bounded queue. When the queue is full, non-key frames are dropped,
  then a keyframe is requested so the picture recovers within one frame.
- **Rotation:** the service watches display changes, sends `CONTROL rotate`,
  restarts the encoder at the new size, and the new `VIDEO_CONFIG` follows.
- **One shutdown path:** Stop button, notification action, projection revoked
  and socket error all call the same `stopSession(reason)`.

## Desktop app (`desktop-app/src/mirror/`)

| Module | Responsibility |
|---|---|
| `main.py` | Logging setup, config load, Qt application start. |
| `config.py` | Paths, constants, `config.json` load and save. |
| `protocol/packets.py` | Pure encode/decode of handshake and packets, incremental parser. No sockets, no Qt. |
| `network/server.py` | `StreamServer` (listen and accept) and `Session` (one connected phone). No Qt. |
| `network/netinfo.py` | Lists the laptop's LAN addresses, Wi-Fi/default-route address first. |
| `media/decoder.py` | PyAV H.264 decode on a worker thread, produces `QImage` frames. |
| `media/recorder.py` | Stream-copy to `.mkv`, remux to `.mp4` on stop, disk-space checks (Phase 2). |
| `ui/session_bridge.py` | The server's listener. Attaches a decoder to each session and turns events into Qt signals. Keeps only the newest frame. |
| `ui/main_window.py` | Switches between pairing page and preview, status bar stats. |
| `ui/pairing_panel.py`, `ui/qr.py` | Addresses, port and the pairing QR code. |
| `ui/preview_widget.py` | Paints the newest frame, aspect ratio kept. |
| `ui/settings_dialog.py` | Save folder and port (Phase 2). |

### Threads

| Thread | Does | Talks to others by |
|---|---|---|
| Qt main | UI only. Never touches sockets or codecs. | Qt signals (queued) |
| Accept | `accept()` loop, starts one connection thread per phone. | |
| Connection (one per phone) | Handshake, then reads the socket, parses packets, answers pings, fans video out to sinks. | `ServerListener` and `VideoSink` callbacks |
| Decoder (one per session) | Decodes, converts to `QImage`. | single-slot "latest frame" in the bridge + one coalesced signal |

The session reader hands each video packet to a list of **sinks** (decoder,
recorder, stats). A sink must return quickly: the decoder sink only enqueues,
the recorder sink writes one already-encoded packet to disk.

### Latency rules

- `TCP_NODELAY` on both ends, no buffering layer between socket and parser.
- The decoder decodes every packet but converts a frame to an image only when
  no newer packet is waiting. If the backlog still passes 60 packets it is cut
  back to its newest keyframe, or cleared and a keyframe requested.
- The UI paints the newest decoded frame only. Older undisplayed frames are
  discarded.
- Recording never waits on the preview and the preview never waits on disk.

Measured in Phase 1 on the development laptop, 1088x2400 from `fake_sender` in a
separate process over loopback: packet arrival to painted frame is about 15 ms
median, 25 ms at the 95th percentile. Network and phone-side encode time come on
top of that and are measured in Phase 3.

### Recording

1. Record pressed: check free space, send `request_keyframe`, arm the recorder.
2. First keyframe arrives: open `<device>_<timestamp>.mkv`, write the stream
   header from the latest `VIDEO_CONFIG`, start copying packets. Timestamps are
   rebased so the file starts at 0.
3. Stop pressed, disconnect, or low disk: close the MKV, remux to MP4 with
   faststart, delete the MKV only if the remux succeeded.

How the stream-copy output stream is created (checked in Phase 0 with PyAV
19.0.2, 90 frames in, 90 frames and 3.0 s out, in both MKV and MP4):

- Probe `VIDEO_CONFIG + first keyframe` with
  `av.open(io.BytesIO(data), format="h264")` and pass that stream to
  `output.add_stream_from_template(...)`. This carries the phone's real SPS/PPS
  into the file header.
- Do **not** use `output.add_stream("h264")`: it opens an x264 encoder and
  writes that encoder's own SPS/PPS into the header, so the file is produced
  without errors but most frames fail to decode.
- `output.add_mux_stream("h264")` cannot take extradata, and the MKV muxer
  refuses to write a header without it.

MKV is used while recording because it stays readable after a crash or power
loss. An MP4 without its final index is not.

## Kept open for later

| Later feature | What the current design already allows |
|---|---|
| Multiple phones | `StreamServer` creates independent `Session` objects. Only the "busy" check and the single preview widget assume one. |
| Audio | Packet type 2 is reserved, the `audio` handshake flag exists, the recorder writes through a container that can take a second stream. |
| mDNS discovery | `network/discovery.py` on both sides, started next to the server. No protocol change. |
| Auto-reconnect | The session ends cleanly and the server keeps listening, so the phone can reconnect at any time. |
| Recordings library | The recorder emits a `recording_finished(path, duration, size)` event that a SQLite library can subscribe to. |
| Pause/resume, split by time or size | Recorder owns timestamp rebasing and file rotation in one place. |
| Screenshots, OCR, subtitles | They consume decoded frames or finished files and need no change to capture or transport. |
| Remote control | `CONTROL` is already bidirectional JSON. |

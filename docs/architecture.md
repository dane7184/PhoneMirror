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
| `ui/MainActivity` | Address field, settings, Start/Stop, status line. Asks for capture consent each session. Observes `SessionStatus`. |
| `ui/QrScanActivity` | Camera screen that scans `phonemirror://ip:port` (zxing-android-embedded). The result fills the address field. |
| `capture/ScreenCaptureService` | Foreground service (type `mediaProjection`). Owns the session lifecycle: notification, projection, encoder, client. |
| `capture/VideoEncoder` | MediaCodec H.264 with an input Surface, on its own thread. Emits config and frame buffers, handles keyframe requests and restarts. |
| `capture/SessionStatus` | The session state (`Idle`, `Connecting`, `Streaming`, `Stopped`) as a `StateFlow` from the service to the UI. |
| `network/StreamClient` | Connect, handshake, a send thread fed by a bounded queue, a receive thread for CONTROL. |
| `protocol/PacketWriter`, `protocol/PacketReader` | Encoding of handshake and packets; decoding of the laptop's reply and CONTROL packets. |
| `settings/StreamSettings` | Resolution, bitrate, fps, laptop address; address parsing and the video-size rule. |
| `settings/SettingsStore` | Persists `StreamSettings` in SharedPreferences. |

`protocol/`, `network/` and `settings/StreamSettings` use no Android types (only
`org.json`), so they are unit-tested on the JVM (`app/src/test`), including
`StreamClient` against a fake laptop on loopback.

Rules that shape the design:

- **Android 14+ order of operations:** consent result → start foreground service
  with the notification → `getMediaProjection` → register
  `MediaProjection.Callback` → `createVirtualDisplay`. The last step waits for
  the laptop to accept the handshake, so nothing is captured if it cannot be
  reached. On Android 14+ the consent dialog offers the whole screen only.
- **Backpressure:** the encoder callback never blocks on the network. It offers
  packets to a bounded queue (60 frames). When the queue is full the frame is
  dropped and a keyframe is requested. Every frame up to that keyframe is
  dropped too, because frames after a gap cannot be decoded. The keyframe then
  replaces whatever is still queued, so the picture returns to live.
  `VIDEO_CONFIG` and `CONTROL` are never dropped.
- **Video size:** the screen size, scaled so the short side is at most the
  chosen cap, each side rounded to a multiple of 16 (1080x2400 → 1088x2400).
- **Still screens:** the encoder repeats the last frame after 100 ms, so the
  stream never goes silent.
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
| `media/recorder.py` | Stream-copy to `.mkv`, remux to `.mp4` on stop, disk-space checks. No Qt. |
| `ui/session_bridge.py` | The server's listener. Attaches a decoder to each session, owns the recorder, and turns their events into Qt signals. Keeps only the newest frame. |
| `ui/main_window.py` | Switches between pairing page and preview, Record button, status bar stats, applies settings. Turns the window when the frames change orientation. |
| `ui/pairing_panel.py`, `ui/qr.py` | Addresses, port and the pairing QR code. |
| `ui/preview_widget.py` | Paints the newest frame, aspect ratio kept. |
| `ui/settings_dialog.py` | Save folder and port. |

### Threads

| Thread | Does | Talks to others by |
|---|---|---|
| Qt main | UI only. Never touches sockets or codecs. | Qt signals (queued) |
| Accept | `accept()` loop, starts one connection thread per phone. | |
| Connection (one per phone) | Handshake, then reads the socket, parses packets, answers pings, fans video out to sinks. | `ServerListener` and `VideoSink` callbacks |
| Decoder (one per session) | Decodes, converts to `QImage`. | single-slot "latest frame" in the bridge + one coalesced signal |
| Remux (one per finished file) | Converts the closed `.mkv` to `.mp4`. Not a daemon thread, so the app cannot exit mid-conversion. | `Recorder` callback → Qt signal |

`build_exe.ps1` packages the app with PyInstaller as a folder build
(`dist\PhoneMirror\PhoneMirror.exe`), windowed, so there is no console and
logging goes to the log file only.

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

1. Record pressed: create the folder, check free space (refuse below 500 MB,
   warn below 2 GB), send `request_keyframe`, arm the recorder.
2. First keyframe arrives: open `<device>_<date>_<time>.mkv`, write the stream
   header from the latest `VIDEO_CONFIG`, start copying packets. Timestamps are
   rebased so the file starts at 0. Free space is re-checked once a second.
3. Stop pressed, disconnect, write error, or free space below 500 MB: close
   the MKV, then on a remux thread convert it to MP4 with faststart and check
   that the MP4 holds every packet. The MKV is deleted only if that succeeded;
   otherwise the MKV is kept and the user is told.
4. Closing the window waits for running conversions.

A different `VIDEO_CONFIG` during a recording (rotation, resolution change)
closes the current file as in step 3 and opens `..._part2.mkv` at the next
keyframe. One stream-copied file can only describe one video format, and
re-encoding to hide the change would cost CPU and quality.

The conversion needs free space for a second copy of the file. When there is
not enough, it is skipped and the MKV is kept.

`Recorder` reports through plain callbacks (`on_file_started`, `on_stopped`,
`on_file_finished`, `on_warning`), which `SessionBridge` re-emits as Qt signals.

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
| Recordings library | The recorder reports each finished file as a `RecordingResult` (path, duration, size, frames) that a SQLite library can subscribe to. |
| Pause/resume, split by time or size | Recorder owns timestamp rebasing and file rotation in one place. |
| Screenshots, OCR, subtitles | They consume decoded frames or finished files and need no change to capture or transport. |
| Remote control | `CONTROL` is already bidirectional JSON. |

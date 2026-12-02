# PhoneMirror

Mirror an Android phone's screen to a Windows laptop and record it to local MP4
files. Everything stays on your own network: video travels phone → laptop over
Wi-Fi (or USB), and recordings are stored on the laptop's disk. No cloud, no
accounts, no telemetry.

**Status:** Phase 2. The desktop app receives, shows and records a stream; the
Android app comes next. See [Roadmap](#roadmap).

- [`docs/PROTOCOL.md`](docs/PROTOCOL.md): the wire protocol (single source of truth)
- [`docs/architecture.md`](docs/architecture.md): how the two apps are built

## Repository layout

```
android-app/    Android app (Kotlin): captures and streams the screen
desktop-app/    Windows app (Python, PySide6, PyAV): live preview and recording
tools/          fake_sender.py: test the desktop app without a phone
docs/           protocol and architecture
```

## Requirements

- Windows 11, Python 3.11 or newer, Git
- Android Studio with an Android SDK (API 36 platform), phone on Android 10+
- Phone and laptop on the same Wi-Fi network, or a USB cable

## Desktop app

### Install

```powershell
cd desktop-app
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### Run

```powershell
.\.venv\Scripts\python.exe -m mirror.main
```

The window shows the laptop's address, the port and a pairing QR code
(`phonemirror://<ip>:<port>`). When a phone connects it switches to the live
preview; the status bar shows resolution, frame rate, bitrate and ping.

Options: `--port 47800` (listen port for this run; without it the port from
Settings is used), `--host 0.0.0.0` (listen address), `--debug` (verbose log).

### Record

While a phone is connected, click **Record** (or press Ctrl+R). The status bar
shows `● REC`, the elapsed time and the size. Click **Stop recording** to save.
Disconnecting the phone or closing the window also saves the recording.

- Files are named `<device>_<date>_<time>.mp4` and go to
  `%USERPROFILE%\Videos\PhoneMirror\`. **Open folder** opens it.
- The video is saved exactly as the phone sent it (no re-encoding), so
  recording costs almost no CPU.
- While recording, the file is an `.mkv`. It becomes an `.mp4` when you stop,
  which takes a moment for long recordings. If the app or the laptop crashes,
  the `.mkv` is still playable (VLC plays it).
- Rotating the phone during a recording starts a new file (`..._part2.mp4`).
- Recording will not start with less than 500 MB free, warns below 2 GB, and
  stops by itself at 500 MB. Converting to `.mp4` needs room for a second copy
  of the file; without it the recording is kept as `.mkv`.

**Settings…** changes the recordings folder and the port. The port can only be
changed while no phone is connected; remember to use the same port on the
phone and in the firewall rule.

### Test

```powershell
.\.venv\Scripts\python.exe -m pytest
```

### Test without a phone

`tools/fake_sender.py` streams a generated test pattern using the real protocol
(handshake, config, keyframe flags, ping/pong). Start the desktop app, then in a
second terminal:

```powershell
cd desktop-app
.\.venv\Scripts\python.exe ..\tools\fake_sender.py
```

Colour bands with a white bar sweeping left to right and a bouncing orange box
appear in the preview. Press Ctrl+C to stop. Useful options: `--seconds 10`,
`--fps 60`, `--width 1088 --height 2400` (multiples of 16), `--device "Pixel 7"`,
`--file clip.h264` (send a raw Annex-B H.264 file instead), `--host`, `--port`.

The pattern is encoded in Python, so at full phone resolution the sender itself
tops out near 50 fps. Use a smaller size to test 60 fps.

## Android app

Open the `android-app` folder in Android Studio and press Run, or build from a
terminal (needs JDK 17 or 21 as `JAVA_HOME` and an Android SDK):

```powershell
cd android-app
.\gradlew.bat assembleDebug
# APK: app\build\outputs\apk\debug\app-debug.apk
```

## Windows firewall

The desktop app listens on TCP port **47800**. Windows blocks incoming
connections by default, so allow the port on **Private** networks. Run this
once in an **Administrator** PowerShell:

```powershell
netsh advfirewall firewall add rule name="PhoneMirror" dir=in action=allow protocol=TCP localport=47800 profile=private
```

Remove it again with:

```powershell
netsh advfirewall firewall delete rule name="PhoneMirror"
```

The rule only applies when your Wi-Fi is marked as a Private network. Check and
change it (Administrator PowerShell):

```powershell
Get-NetConnectionProfile
Set-NetConnectionProfile -InterfaceAlias "Wi-Fi" -NetworkCategory Private
```

Do not mark public Wi-Fi (cafés, airports) as Private. Use USB mode there.

## USB mode

No Wi-Fi and no firewall rule needed. Enable USB debugging on the phone, plug
it in, then:

```powershell
adb reverse tcp:47800 tcp:47800
```

In the phone app, connect to `127.0.0.1:47800`.

## Where files go

| What | Location |
|---|---|
| Recordings | `%USERPROFILE%\Videos\PhoneMirror\` (changeable in settings) |
| Settings | `%APPDATA%\PhoneMirror\config.json` |
| Logs | `%APPDATA%\PhoneMirror\logs\` |

## Troubleshooting

_Filled in during Phases 3 and 4._

## Roadmap

| Phase | Scope | State |
|---|---|---|
| 0 | Scaffold, protocol, architecture | done |
| 1 | Desktop receiver, fake sender, live preview, tests | done |
| 2 | Recording (MKV → MP4), disk-space check, settings | done |
| 3 | Android app: capture, encode, stream | next |
| 4 | QR pairing, rotation, error messages, stats, PyInstaller build | |

Later: phone audio, mDNS discovery, auto-reconnect, screenshots, recordings
library, pause/resume, split files, remote control, subtitles, OCR search,
multiple phones.

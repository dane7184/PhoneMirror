# PhoneMirror

Mirror an Android phone's screen to a Windows laptop and record it to local MP4
files. Everything stays on your own network: video travels phone → laptop over
Wi-Fi (or USB), and recordings are stored on the laptop's disk. No cloud, no
accounts, no telemetry.

**Status:** Phase 4, the last planned phase. The desktop app receives, shows
and records a stream, the Android app captures and sends the screen, pairing
works by QR code, and the desktop app can be built as a standalone `.exe`.
See [Roadmap](#roadmap).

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

The window turns to landscape or portrait with the phone (unless you maximized
it). Besides size, frame rate, bitrate and ping, the status bar shows how many
frames were skipped and how long the phone has been connected. If a phone is
turned away (for example a second phone while one is mirroring), the status bar
says why.

### Test

```powershell
.\.venv\Scripts\python.exe -m pytest
```

### Build a standalone .exe

```powershell
.\build_exe.ps1
```

This installs PyInstaller into the `.venv` and creates the folder
`dist\PhoneMirror\` (about 210 MB) with `PhoneMirror.exe` inside. Copy the
whole folder to another Windows PC; Python is not needed there. The firewall
rule below is still needed on that PC. If PowerShell refuses to run the script,
use `powershell -ExecutionPolicy Bypass -File .\build_exe.ps1`.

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

### Build and install

Open the `android-app` folder in Android Studio and press Run, or build from a
terminal. That needs an Android SDK (platform API 36) and JDK 17 or 21 as
`JAVA_HOME`. Gradle 8.14 does not run on JDK 25.

```powershell
cd android-app
$env:JAVA_HOME = "C:\Program Files\Java\jdk-17"
.\gradlew.bat assembleDebug
# APK: app\build\outputs\apk\debug\app-debug.apk
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

### Use

1. Start the desktop app. It shows a QR code and the laptop's address, e.g.
   `192.168.1.20:47800`.
2. In the phone app, tap **Scan the code on the laptop** and point the camera
   at the QR code (the app asks for camera access the first time), or type the
   address (the port can be left out when it is 47800). Pick resolution,
   quality and frame rate.
3. Tap **Start mirroring** and allow the screen capture. Android asks every
   time; this cannot be remembered.
4. Stop with the **Stop** button in the app or in the notification.

Mirroring keeps running when you leave the app. Rotating the phone restarts
the video at the new size. If the network is too slow the app skips frames
instead of falling behind, and says so in the status line.

| Setting | Choices | Default |
|---|---|---|
| Resolution | full screen resolution, 1080p, 720p (the short side) | 1080p |
| Quality | 2, 4, 8 Mbps | 8 Mbps |
| Frame rate | 30, 60 fps | 30 fps |

### Test

```powershell
.\gradlew.bat testDebugUnitTest
```

The tests cover the protocol encoding, address parsing, the video-size rule and
the network client (against a fake laptop on loopback). Capture and encoding
need a real phone.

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

**The phone says "Cannot reach the laptop".**
Check, in this order: the desktop app is running and shows "Listening on port
47800"; the firewall rule from [Windows firewall](#windows-firewall) exists; the
laptop's Wi-Fi is marked Private (`Get-NetConnectionProfile`); phone and laptop
are on the same Wi-Fi. Guest networks and some routers block devices from
talking to each other ("AP isolation" or "client isolation"); use
[USB mode](#usb-mode) there. If the laptop has several addresses, pick the Wi-Fi
one in the drop-down under the QR code.

**The desktop app says "Cannot listen on port 47800".**
PhoneMirror is already running, or another program uses the port. Close the
other copy, or choose another port in Settings and use it on the phone and in
the firewall rule too.

**The status bar says "Refused a connection from …".**
`busy: already mirroring …` means another phone is connected; only one at a
time is supported. `unsupported protocol version` means the phone app and the
desktop app are from different versions; update both.

**The picture is choppy, or the phone shows "frames skipped (slow network)".**
The network cannot carry the chosen quality. Lower Quality to 4 or 2 Mbps or
Resolution to 720p, move closer to the router, use 5 GHz Wi-Fi, or use USB mode.

**The picture is black in some apps.**
Banking apps, password fields and DRM video block screen capture. Android
sends a black picture for them; no app can change that.

**Android asks for permission every time.**
Android requires the screen-capture question before every session.

**The recording is an .mkv instead of an .mp4.**
Converting to `.mp4` failed, usually because the disk had no room for a second
copy. The `.mkv` is complete and plays in VLC. Free some space and convert it
with `ffmpeg -i file.mkv -c copy file.mp4` if you need an `.mp4`.

**A recording was split into `_part2`, `_part3` files.**
The phone was rotated during the recording. Each orientation is its own file.

**The Android build fails right away, before compiling.**
Gradle 8.14 does not run on JDK 25. Set `JAVA_HOME` to JDK 17 or 21 (see
[Build and install](#build-and-install)).

**Something else went wrong.**
The desktop log is in `%APPDATA%\PhoneMirror\logs\phonemirror.log`; start with
`--debug` for more detail. On the phone, `adb logcat -s ScreenCaptureService VideoEncoder`
shows the app's messages.

## Roadmap

| Phase | Scope | State |
|---|---|---|
| 0 | Scaffold, protocol, architecture | done |
| 1 | Desktop receiver, fake sender, live preview, tests | done |
| 2 | Recording (MKV → MP4), disk-space check, settings | done |
| 3 | Android app: capture, encode, stream | done |
| 4 | QR pairing, rotation, error messages, stats, PyInstaller build | done |

Later: phone audio, mDNS discovery, auto-reconnect, screenshots, recordings
library, pause/resume, split files, remote control, subtitles, OCR search,
multiple phones.

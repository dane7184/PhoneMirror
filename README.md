# PhoneMirror

Mirror an Android phone's screen to a Windows laptop and record it to local MP4
files. Everything stays on your own network: video travels phone → laptop over
Wi-Fi (or USB), and recordings are stored on the laptop's disk. No cloud, no
accounts, no telemetry.

**Status:** Phase 0 (scaffold). See [Roadmap](#roadmap).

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

### Test

```powershell
.\.venv\Scripts\python.exe -m pytest
```

### Test without a phone

_Phase 1:_ `tools/fake_sender.py` streams a generated test pattern to the
desktop app using the real protocol.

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
| 1 | Desktop receiver, fake sender, live preview, tests | next |
| 2 | Recording (MKV → MP4), disk-space check, settings | |
| 3 | Android app: capture, encode, stream | |
| 4 | QR pairing, rotation, error messages, stats, PyInstaller build | |

Later: phone audio, mDNS discovery, auto-reconnect, screenshots, recordings
library, pause/resume, split files, remote control, subtitles, OCR search,
multiple phones.

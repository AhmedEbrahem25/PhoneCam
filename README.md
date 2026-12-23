<div align="center">

<img src="assets/icon.png" alt="PhoneCam" width="96">

# PhoneCam

**Turn your phone into a webcam and microphone for Windows. No phone app required.**

Scan a QR code, allow the camera, and your phone shows up in Zoom, Google Meet, Microsoft Teams,
Discord, and OBS like any other webcam and mic.

[![Release](https://img.shields.io/github/v/release/AhmedEbrahem25/PhoneCam?label=release)](https://github.com/AhmedEbrahem25/PhoneCam/releases/latest)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Transport](https://img.shields.io/badge/transport-WebRTC-333)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[**Download the installer**](https://github.com/AhmedEbrahem25/PhoneCam/releases/latest) ·
[Quick start](#quick-start) ·
[How it works](#how-it-works) ·
[Build from source](#build-from-source) ·
[Troubleshooting](#troubleshooting)

</div>

---

## Why PhoneCam

Most phone-as-webcam tools need a companion app on the phone, add watermarks, or lock HD behind a
paywall. PhoneCam uses only the phone's browser:

- **Nothing to install on the phone.** Works with Chrome on Android and Safari on iPhone.
- **WebRTC streaming.** H.264 video from the phone's hardware encoder and Opus audio, at a
  fraction of the bandwidth of image-based streaming.
- **Camera and microphone.** Video goes to a virtual camera, audio to a virtual microphone.
- **Up to 1080p, no watermark, no ads.**
- **Remote control from the PC.** Switch cameras, toggle the torch, zoom, change quality, and
  mirror the image without touching the phone.
- **Native desktop app.** Control panel window, tray icon, start with Windows, and a per-user
  installer that doesn't need admin rights.

## Features

| | |
|---|---|
| **Connection** | Wi-Fi via QR code, or USB for Android (`adb reverse`, opens the page on the phone automatically) |
| **Video** | WebRTC with H.264 preferred (VP8 fallback); 480p / 720p / 1080p; automatic fallback to JPEG over WebSocket when WebRTC can't connect |
| **Audio** | Phone microphone with echo cancellation, noise suppression, and auto gain, delivered to a virtual audio cable |
| **Camera controls** | Front/back switch, torch, zoom, mirror; available on the phone and in the PC control panel |
| **Framing** | Portrait video placed in a 16:9 frame with a blurred background, black bars, or crop-to-fill |
| **Preview** | The control panel shows exactly what call apps receive |
| **Desktop** | Single instance, close to tray, start with Windows, optional automatic default-microphone switching (restored on exit) |
| **Phone** | Keeps the screen awake, battery-saver dim mode, battery level reported to the PC |

## Requirements

| Component | Why | Get it |
|---|---|---|
| Windows 10 or 11 | Desktop app and virtual devices | — |
| [OBS Studio](https://obsproject.com/) | Provides the virtual camera driver (OBS does **not** need to be running) | Free |
| [VB-CABLE](https://vb-audio.com/Cable/) | Provides the virtual microphone (only needed for audio) | Free |
| A phone with a modern browser | Chrome on Android or Safari on iOS, on the same network as the PC | — |

PhoneCam detects a missing VB-CABLE and links to the download from the control panel.

## Quick start

1. Download and run **`PhoneCam-Setup.exe`** from the
   [latest release](https://github.com/AhmedEbrahem25/PhoneCam/releases/latest).
2. Launch PhoneCam. On first launch, allow it through **Windows Firewall** (private networks).
3. Scan the QR code in the PhoneCam window with your phone's camera.
4. The phone warns about the certificate the first time. Tap **Advanced → Proceed**.
   PhoneCam generates its own certificate because browsers only allow camera access over HTTPS.
5. Allow camera access. Tap the **microphone** button if you want audio too.
6. In your call app, select:
   - **Camera:** `OBS Virtual Camera`
   - **Microphone:** `CABLE Output (VB-Audio Virtual Cable)`

Closing the window keeps PhoneCam running in the system tray. Quit from the tray icon or with the
quit button in the control panel's settings card.

> **Note:** the phone page and the control panel are currently in Arabic. The tray menu is in English.

## How it works

```mermaid
flowchart LR
    subgraph Phone["Phone browser"]
        CAM[Camera] --> PC1[RTCPeerConnection]
        MIC[Microphone] --> PC1
    end

    subgraph PC["PhoneCam on Windows"]
        SIG[HTTPS + WebSocket<br/>signalling :8443]
        RTC[aiortc<br/>H.264 / Opus decode]
        VC[Frame composer<br/>PyAV / swscale]
        AS[Audio sink<br/>PortAudio]
        UI[Control panel<br/>127.0.0.1:8080]
    end

    PC1 -- offer / answer --> SIG
    PC1 == WebRTC over UDP ==> RTC
    RTC --> VC --> OBS[OBS Virtual Camera]
    RTC --> AS --> CABLE[VB-CABLE]
    VC -. preview .-> UI
    OBS --> APPS[Zoom · Meet · Teams · Discord]
    CABLE --> APPS
```

1. **Pairing.** PhoneCam serves the phone page over HTTPS on the local network. The QR code
   contains the URL plus a random per-install key; connections without the key are rejected.
2. **Signalling.** The phone opens a WebSocket, sends a WebRTC offer, and receives an answer.
   No STUN or TURN servers are used; everything stays on your LAN.
3. **Media.** Video (H.264 preferred) and audio (Opus) flow over UDP. If WebRTC doesn't connect
   within 8 seconds (for example, when UDP is blocked), the phone falls back to JPEG frames and
   PCM audio over the WebSocket.
4. **Output.** Frames are scaled, framed, and mirrored into a fixed 16:9 output and sent to the
   OBS virtual camera at a steady frame rate. Audio is resampled to 48 kHz and played into
   VB-CABLE with a small jitter buffer.

## Privacy and security

- **Local only.** Video and audio never leave your network, and PhoneCam contacts no external
  servers.
- **Pairing key.** Each install generates a random key; the phone page and media endpoints
  require it.
- **Locked-down control panel.** The panel listens on `127.0.0.1` only and rejects WebSocket
  connections from any other origin, so websites open in your browser can't read the preview or
  send commands.
- **Self-signed certificate.** Generated locally and stored with the settings; it is never
  shared.

Settings, the certificate, and the log file are stored in `%LOCALAPPDATA%\PhoneCam`.

## Build from source

Requires Python 3.10+ on Windows.

```bat
git clone https://github.com/AhmedEbrahem25/PhoneCam.git
cd PhoneCam
build.bat
```

`build.bat` creates a virtual environment, installs dependencies, and produces:

| Output | Description |
|---|---|
| `dist\PhoneCam\PhoneCam.exe` | Portable app (PyInstaller) |
| `dist\PhoneCam-Setup.exe` | Per-user installer, built only if [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed |

To run from source with a console window for logs:

```bat
start.bat
```

### Command-line options

| Option | Description |
|---|---|
| `--size 1920x1080` | Virtual camera resolution (default `1280x720`) |
| `--fps 30` | Virtual camera frame rate (default `30`) |
| `--minimized` | Start in the tray (used by *Start with Windows*) |
| `--browser` | Open the control panel in the default browser instead of a window |
| `--headless` | Run without any control panel |
| `--backend obs` | pyvirtualcam backend: `obs` or `unitycapture` |

### Testing without a phone

Open the phone page on the PC with `test=1` to stream a synthetic camera and a quiet test tone:

```
http://127.0.0.1:8080/phone?k=<pairing-key>&test=1
```

Add `&rtc=0` to force the JPEG fallback. The pairing key is in the QR link shown in the app.

## Project structure

```
PhoneCam/
├── app.py            # Entry point: web server, signalling, shared state, CLI
├── rtc.py            # WebRTC receiver (aiortc): offer/answer, H.264-first, track pumps
├── video.py          # Frame composition (PyAV) and the virtual camera loop
├── audio.py          # Virtual microphone output (PortAudio) with jitter buffer
├── winaudio.py       # Default recording-device switching (Core Audio via ctypes)
├── desktop.py        # Native window (pywebview), tray icon, single instance, autostart
├── static/
│   ├── phone.html    # Phone page: camera, mic, WebRTC with JPEG fallback
│   └── dashboard.html# Control panel UI
├── assets/           # Icon and idle placeholder image
├── installer.iss     # Inno Setup script
├── build.bat         # Build the exe and the installer
└── start.bat         # Run from source
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| The phone can't open the page | Make sure both devices are on the same Wi-Fi, PhoneCam is allowed through Windows Firewall, and the network profile is **Private**. |
| The control panel shows **JPEG (fallback)** | WebRTC couldn't connect, usually because UDP is blocked by the firewall. Streaming still works at lower efficiency. |
| **Virtual camera stopped** | Install OBS Studio. If OBS is open, stop its own *Start Virtual Camera*, since only one app can feed it. |
| No audio in the call app | Install VB-CABLE, then pick `CABLE Output` as the microphone in the call app. |
| The picture freezes when the phone screen turns off | Browsers pause the camera when the page is hidden. Use the battery-saver (moon) button on the phone instead of locking it. |
| "Already running" message | PhoneCam is in the tray. Click its icon next to the clock. |

## License

Released under the [MIT License](LICENSE).

## Acknowledgements

Built on [aiortc](https://github.com/aiortc/aiortc), [PyAV](https://github.com/PyAV-Org/PyAV),
[pyvirtualcam](https://github.com/letmaik/pyvirtualcam),
[python-sounddevice](https://github.com/spatialaudio/python-sounddevice),
[pywebview](https://github.com/r0x0r/pywebview), [pystray](https://github.com/moses-palmer/pystray),
[aiohttp](https://github.com/aio-libs/aiohttp), and [simplejpeg](https://gitlab.com/jfolz/simplejpeg).
The virtual camera uses the [OBS Studio](https://obsproject.com/) driver and the virtual microphone
uses [VB-CABLE](https://vb-audio.com/Cable/).

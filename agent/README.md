# KirraNVR Desktop Agent

**KirraSyncAU's own unique integration:** the webcam on your desktop or
laptop (or any camera connected to it) becomes a KirraNVR camera — live
view, snapshot and recording to your NAS — with a token, after you
confirm on that desktop.

Concept, idea and project management — **Rasel Mahmud** (founder).
Developed by Ashi and Arizrah, KirraSyncAU team.
Copyright contact: KirraSyncAU@gmail.com · MIT licence.

## How it works (privacy first)

1. In KirraNVR: **Settings → 💻 Desktop Agent → Create token**. Copy the
   token — it is shown once; KirraNVR stores only its hash. (KirraNAS
   does not mint these tokens; KirraNVR generates its own.)
2. Run the Desktop Agent on the computer whose camera you want to add.
3. Paste the KirraNVR address + token, **Detect cameras**, pick one,
   and confirm. Only then does it register in KirraNVR and stream.
4. **Pause/Stop** on the desktop stops capture instantly and KirraNVR
   drops the last frame. A clear **● CAMERA LIVE** indicator shows
   while streaming. Revoke the token in KirraNVR any time to cut that
   computer off completely.

Nothing streams without the token + your confirmation + the camera
enabled in KirraNVR. The token travels in an `Authorization` header,
never in a URL, and is never printed. TLS is verified by default; a
self-signed KirraNVR certificate needs the explicit
`--insecure`/checkbox opt-in (with a warning) — prefer HTTPS with a
real certificate or Tailscale.

## Windows (EXE / MSI)

Releases: Rasel builds and uploads the EXE/MSI — no binaries are
published from this repo automatically.

Build it yourself on Windows:

```powershell
cd agent
.\build-windows.ps1        # creates dist\KirraNVRAgent.exe (PyInstaller)
```

MSI (optional, needs WiX Toolset v4):

```powershell
wix build installer\KirraNVRAgent.wxs -o dist\KirraNVRAgent.msi
```

The agent detects cameras via DirectShow (ffmpeg `-list_devices`) with
an OpenCV/MediaFoundation probing fallback. Install ffmpeg and put it
on `PATH`, or `pip install opencv-python` for capture without ffmpeg.

## Linux

```bash
sudo apt install ffmpeg python3-tk   # v4l2-utils optional for nicer names
python3 agent/kirranvr_agent.py --list
python3 agent/kirranvr_agent.py --gui
# or headless:
python3 agent/kirranvr_agent.py --run --server https://nas:8448 \
  --token knvr_agent_... --name "Study PC" --location Study --record
# it asks for confirmation; add --yes only when you mean it
```

Cameras are detected from `/dev/video*` (V4L2).

## macOS

```bash
brew install ffmpeg python-tk
python3 agent/kirranvr_agent.py --list   # AVFoundation devices
python3 agent/kirranvr_agent.py --gui
```

macOS will ask for camera permission for your terminal/Python — allow
it, or no frames will arrive.

## Options

`--list` · `--gui` · `--run` · `--server` · `--token` · `--device` ·
`--name` · `--location` · `--record` / `--no-record` · `--fps` ·
`--insecure` · `--yes` · `--config`

Config (including the token) is saved to `~/.kirranvr-agent.json`
(owner-only permissions where the OS supports it). Delete that file
and revoke the token in KirraNVR to fully disconnect a computer.

Optional extras: `pip install opencv-python` (capture fallback),
`pip install pystray pillow` (system-tray icon; the GUI works without).

## Honest limits

- Frame-push design (JPEG frames over HTTPS, default 5 fps): great for
  a desk/room webcam, not a replacement for a wired RTSP camera's
  full frame rate or audio (no audio in this version).
- Recording re-encodes agent frames to H.264 MP4 segments on the NAS
  (same retention/playback as other cameras).
- Real webcam + Windows EXE/MSI proof is per-machine: if detection
  finds nothing, check the camera isn't in use by another app and
  ffmpeg is installed, then run `--list`.

# KirraNVR Desktop Agent

**KirraSyncAU's own unique integration:** the webcam on your desktop or
laptop (or any camera connected to it) becomes a KirraNVR camera — live
view, snapshot and recording to your NAS — with a token, after you
confirm on that desktop.

Concept, idea and project management — **Rasel Mahmud** (founder).
Developed by Ashi and Arizrah, KirraSyncAU team.
Copyright contact: KirraSyncAU@gmail.com · MIT licence.

## How it works (privacy first)

Configure opens a **loopback browser page** like the Backup app:
**http://127.0.0.1:8771/** on that desktop only (tray → Configure,
Start Menu, or `--configure`). Pair/collect token or paste existing
token, Test connection, Detect cameras, confirm, Pause/Resume/Stop,
Help → About. The token is masked there and never displayed.

1. In KirraNVR: **Settings → 💻 Desktop Agent → Pair new desktop (collect token)** for a one-time code (10 min), or Create token / Show existing + Copy. (KirraNAS does not mint these tokens; KirraNVR generates its own, encrypted at rest.)
2. Run the Desktop Agent on the computer whose camera you want to add.
3. Paste the KirraNVR address + token, **Detect cameras**, pick one,
   and confirm. Only then does it register in KirraNVR and stream.
4. **Pause/Stop** on the desktop stops capture instantly and KirraNVR
   drops the last frame. A clear **● CAMERA LIVE** indicator shows
   while streaming. Revoke the token in KirraNVR any time to cut that
   computer off completely.

## Same PC again (reconnect — no duplicate camera)

- **Connection lost** (network/NAS restart): nothing to do — the agent
  auto-reconnects with its saved token.
- **Uninstalled, kept data** (default): reinstall; it resumes with the
  same token and the same KirraNVR camera.
- **Deleted data / Windows reinstalled:** in KirraNVR Settings →
  💻 Desktop Agent, on that desktop's card press
  **🔁 Reconnect this PC**, then enter the one-time code in this
  agent's Collect token box. It collects that desktop's existing
  token (legacy tokens are rotated on the same record), and the
  camera/recordings/layout are preserved — never a duplicate. Or
  Show existing in KirraNVR and paste that token here.
- **Generate NEW** only if the token is compromised.
- Pairing the same PC as a *new* desktop is refused ("already belongs
  to desktop …") while its old token is active; revoke the old token
  first for a replacement PC and the camera is reassigned, recordings
  kept.

Nothing streams without the token + your confirmation + the camera
enabled in KirraNVR. The token travels in an `Authorization` header,
never in a URL, and is never printed. TLS is verified by default; a
self-signed KirraNVR certificate needs the explicit
`--insecure`/checkbox opt-in (with a warning) — prefer HTTPS with a
real certificate or Tailscale.

## Windows (EXE / MSI)

**Users:** download the ready Setup EXE / MSI from KirraNVR itself
(Sources → 💻 Desktop Agents → ⬇️ Download Windows agent) — EXE/MSI
only, no build kit download from the app.

**Developers (building the EXE/MSI):** Rasel builds/uploads releases —
no binaries auto-published. Unzip
**`KirraNVRAgent-BuildKit-0.3.7.zip`** anywhere and double-click
**`Build-All.cmd`**. Missing dependencies install automatically via
**winget** (Python 3.12, Inno Setup 6, .NET SDK 8, WiX 5.0.2 pinned —
never WiX 7 fee EULA — and FFmpeg). Outputs, verified with size +
SHA256 printed:

- `agent\windows-installer\Output\KirraNVRAgent-Setup-0.3.7.exe`
- `agent\windows-installer\Output\KirraNVRAgent-0.3.7.msi`

Install as admin (Program Files; config/token/logs in
`C:\ProgramData\KirraNVRAgent`, upgrade keeps them, uninstall asks
about deleting data). Post-install ticks checked by default:
Configure + tray icon. Scheduled task **KirraNVR Agent** at logon
(only streams if configured + confirmed + enabled); native tray with
Status / Open KirraNVR / Configure (browser page) / Pause-Resume (privacy) /
Logs / Update check / Restart / Uninstall / Exit. Outbound to
KirraNVR only (LAN/Tailscale), no inbound firewall rule.

Full steps: [README-BUILD-KIT.md](README-BUILD-KIT.md) and
[windows-installer/README-BUILD-WINDOWS.md](windows-installer/README-BUILD-WINDOWS.md).
Rebuild the kit zip with `agent/make-build-kit.sh`.

The agent detects cameras via DirectShow (ffmpeg `-list_devices`,
bundled `ffmpeg.exe` when found) with an OpenCV/MediaFoundation
probing fallback.

## Linux

```bash
sudo apt install ffmpeg python3-tk   # v4l2-utils optional for nicer names
python3 agent/kirranvr_agent.py --list
python3 agent/kirranvr_agent.py --gui
# or headless:
python3 agent/kirranvr_agent.py --run --server https://nas:8448 \
  --token <token-from-kirranvr> --name "Study PC" --location Study --record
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
`--insecure` · `--yes` · `--config` · `--version` · `--status` ·
`--pause` / `--resume` (pause file, privacy) · `--configure`

Config (including the token) is saved to
`C:\ProgramData\KirraNVRAgent\kirranvr-agent.json` on Windows
(`~/.kirranvr-agent.json` elsewhere; owner-only where the OS supports
it), with `kirranvr-agent-paused.json` / `-status.json` beside it for
the tray (status never contains the token). Delete the config and
revoke the token in KirraNVR to fully disconnect a computer.

Windows tray is the native PowerShell tray in the installer (no
pystray needed). Optional: `pip install pystray pillow` for a GUI
tray on Linux/macOS.

## Honest limits

- Frame-push design (JPEG frames over HTTPS, default 5 fps): great for
  a desk/room webcam, not a replacement for a wired RTSP camera's
  full frame rate or audio (no audio in this version).
- Recording re-encodes agent frames to H.264 MP4 segments on the NAS
  (same retention/playback as other cameras).
- Real webcam + Windows EXE/MSI proof is per-machine: if detection
  finds nothing, check the camera isn't in use by another app and
  ffmpeg is installed, then run `--list`.

**Upgrade:** installer detects the installed agent version and upgrades in place (EXE: Upgrade/Repair/Uninstall choice; MSI: major upgrade), keeping `C:\ProgramData\KirraNVRAgent` config/token/camera — no re-pair. Downgrade blocked. Silent: EXE `/VERYSILENT`, MSI `msiexec /i <msi> /qn`. Uninstall keeps data by default.

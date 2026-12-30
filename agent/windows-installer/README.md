# KirraNVR Desktop Agent — Windows MSI / EXE installer

Same build-kit structure as KirraBackup / KirraWatch, adapted for
KirraNVR. **Honest status: the .exe/.msi binaries are built on Rasel's
Windows desktop** (PyInstaller/Inno/WiX don't cross-build from Linux).
No binaries are published from this repo automatically.

Concept, idea and project management — **Rasel Mahmud** (founder).
Developed by Ashi and Arizrah, KirraSyncAU team.
Copyright contact: KirraSyncAU@gmail.com · MIT licence.

## Build (one double-click)

Unzip `KirraNVRAgent-BuildKit-0.3.6.zip` anywhere and double-click
**`Build-All.cmd`**, or in this folder double-click
**`Build-KirraNVRAgent.cmd`**. Missing dependencies install
automatically via **winget**: Python 3.12, Inno Setup 6, .NET SDK 8,
WiX 5.0.2 pinned (never WiX 7 — fee EULA), FFmpeg. Outputs, verified
with size + SHA256 printed:

- `Output\KirraNVRAgent-Setup-0.3.6.exe` — Inno Setup wizard
- `Output\KirraNVRAgent-0.3.6.msi` — WiX, Group Policy/Intune friendly

See `README-BUILD-WINDOWS.md` for the full build + test steps.

## What the installers do

- Admin install to `C:\Program Files\KirraNVRAgent`
  (`KirraNVRAgent.exe`, bundled `ffmpeg.exe` when found, tray script,
  icon). FFmpeg is LGPL/GPL (source https://ffmpeg.org; Gyan build
  https://www.gyan.dev/ffmpeg/builds/); without it the agent uses
  OpenCV capture.
- Config/token/pause/status/logs in `C:\ProgramData\KirraNVRAgent`
  (writable by standard users, never Program Files). Upgrade keeps
  config/token/confirmed camera. Uninstall asks about deleting data
  (default keep; MSI `KIRRA_DELETE_DATA=1` deletes).
- Wizard page / silent params for KirraNVR address + token
  (`/SERVER= /TOKEN=` EXE, `SERVER= TOKEN=` MSI). The camera only
  streams after **Configure (browser) → collect/paste token → Detect → confirm** on that desktop.
- Scheduled task **"KirraNVR Agent"** at logon (interactive user
  session — a webcam needs it, not SYSTEM), headless `--run` with the
  ProgramData config; only streams if configured + confirmed +
  enabled in KirraNVR. Pause file honoured instantly (privacy).
- Native PowerShell **system tray** (`KirraNVRAgentTray.ps1`,
  ASCII-only, single-instance, balloon on start, log in ProgramData,
  periodic re-assert): Status / Open KirraNVR / Configure (browser page) /
  Pause-Resume camera / Logs / Update check / Restart agent /
  Uninstall / Exit tray. Auto-start via common Startup shortcut +
  HKLM Run; post-install ticks checked by default. Exiting the tray
  does not stop the agent.
- Start Menu shortcuts: Configure, Status, Tray, Uninstall.
- **Firewall: no inbound rule needed** — outbound to KirraNVR only
  (LAN/Tailscale). No port forwarding.

## Code signing — important

Unsigned builds trigger **Windows SmartScreen "Unknown publisher"**
warnings and some antivirus false positives (common for PyInstaller).
For Rasel's own machines: More info → Run anyway, only for a build you
just made. `build-windows.ps1` signs automatically when
`KIRRA_SIGN_CERT`/`KIRRA_SIGN_PASS` are set (never commit a .pfx).

## Files

`Build-KirraNVRAgent.cmd` one-click wrapper · `build-windows.ps1`
winget deps + PyInstaller + Inno + WiX + verify · `kirranvr-agent.spec`
PyInstaller · `KirraNVRAgent.iss` Inno · `KirraNVRAgent.wxs` WiX MSI ·
`KirraNVRAgentTray.ps1` tray · `make-icon.py` generates `kirranvr.ico`
(binary, generated at build/kit time) · `version.txt` exe metadata.

**Upgrade:** installer detects the installed agent version and upgrades in place (EXE: Upgrade/Repair/Uninstall choice; MSI: major upgrade), keeping `C:\ProgramData\KirraNVRAgent` config/token/camera — no re-pair. Downgrade blocked. Silent: EXE `/VERYSILENT`, MSI `msiexec /i <msi> /qn`. Uninstall keeps data by default.

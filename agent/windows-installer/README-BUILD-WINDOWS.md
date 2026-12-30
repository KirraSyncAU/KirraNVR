# Build KirraNVR Desktop Agent EXE + MSI on your Windows desktop (0.3.4)

One command, same build-kit structure as KirraBackup / KirraWatch.
No token or password in any build script — never add one.

Concept, idea and project management — **Rasel Mahmud** (founder).
Developed by Ashi and Arizrah, KirraSyncAU team.
Copyright contact: KirraSyncAU@gmail.com · MIT licence.

## The one command

Unzip the BuildKit (or clone the repo), then either **double-click
`Build-All.cmd`** at the kit root, or in `agent\windows-installer`
double-click **`Build-KirraNVRAgent.cmd`**, or run in PowerShell:

```powershell
cd agent\windows-installer
.\Build-KirraNVRAgent.cmd
```

The wrapper runs `build-windows.ps1` with `-ExecutionPolicy Bypass`
**for that run only** (it does not change your system policy).

## What it does automatically

1. Checks for, and installs via **winget** if missing:
   Python 3.12 (`Python.Python.3.12`), Inno Setup 6
   (`JRSoftware.InnoSetup`), .NET SDK 8 (`Microsoft.DotNet.SDK.8`),
   **WiX 5.0.2 pinned** via dotnet tool (WiX 7 is avoided — it has an
   Open Source Maintenance Fee EULA), and **FFmpeg** (`Gyan.FFmpeg`)
   for camera detection/capture. PATH is refreshed in the window.
   Use `-SkipDependencies` to build with only what is installed.
2. Generates `kirranvr.ico` if missing (`make-icon.py`), installs
   PyInstaller + `agent\requirements.txt` (OpenCV headless + Pillow),
   builds `KirraNVRAgent.exe` (GUI + CLI), and bundles `ffmpeg.exe`
   beside it when found (FFmpeg is LGPL/GPL — source https://ffmpeg.org,
   Gyan build https://www.gyan.dev/ffmpeg/builds/). If FFmpeg cannot be
   installed the build warns clearly and the agent falls back to
   OpenCV capture.
3. Builds the installers and **verifies both exist**, printing full
   path, size in bytes and SHA256 for each:
   - `Output\KirraNVRAgent-Setup-0.3.4.exe` (Inno Setup)
   - `Output\KirraNVRAgent-0.3.4.msi` (WiX 5)
4. Prints install / upgrade / uninstall test steps. If either installer
   is missing it fails loudly and says which dependency to fix.

First run can take a few minutes (downloads). Later runs are fast.
Run from a **normal (non-admin)** window if you can; Inno Setup may pop
a UAC prompt to install itself.

## Install / upgrade / uninstall test

1. **Install/upgrade:** run `KirraNVRAgent-Setup-0.3.4.exe` (or the MSI)
   as admin. It installs to `C:\Program Files\KirraNVRAgent`; config,
   token, pause/status and logs live in `C:\ProgramData\KirraNVRAgent`
   (writable, never Program Files). The installer **detects the installed version** first: EXE shows
   *found version → Upgrade / Repair / Uninstall*, MSI major-upgrades in
   place (same-version run = Repair/Remove), downgrade is blocked with a
   plain message, and there is never a duplicate Programs entry. Agent,
   tray and scheduled task are stopped cleanly, files replaced, tray/agent
   restarted. Upgrading **keeps your existing server + token + confirmed
   camera + pause/logs** in ProgramData — no re-pair, no paste again.
   Silent upgrade: `KirraNVRAgent-Setup-0.3.4.exe /VERYSILENT` or
   `msiexec /i KirraNVRAgent-0.3.4.msi /qn`.
   Fresh install asks for KirraNVR address + token (KirraNVR →
   Sources → 💻 Desktop Agents → Pair new desktop (collect token) or Create token / Show existing), or leave
   blank and configure after install.
2. **Post-install ticks (checked by default):** Configure now +
   "Start KirraNVR Agent tray icon". In Configure (browser page), collect/paste token, Detect cameras,
   pick your webcam and **confirm** — nothing streams before that.
3. **SmartScreen:** the build is unsigned, so Windows may warn
   "Windows protected your PC". For this trusted build you just made:
   **More info → Run anyway**. Never do that for a file from elsewhere.
4. **Verify:** KirraNVR shows your desktop webcam as a live tile;
   scheduled task **KirraNVR Agent** exists (logon, interactive user —
   only streams if configured + confirmed + enabled in KirraNVR);
   tray icon is present (see tray test in `README-BUILD-KIT.md`).
   Outbound connection to KirraNVR only (LAN/Tailscale) — no inbound
   firewall rule, no port forwarding.
5. **Privacy:** tray → Pause camera stops capture instantly and
   KirraNVR drops the last frame. Exiting the tray does not stop the
   agent; Pause does.
6. **Uninstall:** Settings → Apps → KirraNVR Agent → Uninstall.
   It asks whether to delete settings/token: **Yes** = complete
   removal, **No** (default) = keep for clean reinstall/upgrade.
   MSI silent complete removal:
   `msiexec /x KirraNVRAgent-0.3.4.msi /qn KIRRA_DELETE_DATA=1`
   Silent install:
   `msiexec /i KirraNVRAgent-0.3.4.msi /qn SERVER=https://nas:8448 TOKEN=<paste-token>`

## If the build fails

- **Execution policy blocked:** use the `.cmd` wrapper (Bypass for that
  run only), or `powershell -ExecutionPolicy Bypass -File .\build-windows.ps1`.
- **winget not found:** install **App Installer** from the Microsoft Store.
- **WiX wrong version / WIX7015:** the script replaces it with pinned
  5.0.2; manual fix is printed in the build output.
- **Python Store stub:** the script rejects `WindowsApps\python.exe` and
  installs real Python 3.12 via winget.
- **No camera detected after install:** check the webcam isn't in use
  by another app, then tray → Configure (browser page http://127.0.0.1:8771/), or run
  `KirraNVRAgent.exe --list` from a terminal.

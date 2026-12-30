# KirraNVRAgent BuildKit 0.3.3 — standalone Windows build

Concept, idea and project management — **Rasel Mahmud** (founder).
Developed by Ashi and Arizrah, KirraSyncAU team. MIT.
Copyright contact: KirraSyncAU@gmail.com

Same build-kit structure as KirraBackup / KirraWatch, for the
KirraNVR Desktop Agent (your webcam in KirraNVR — our unique
integration). This kit is **standalone**: `Build-All.cmd` +
`README-BUILD-KIT.md` sit at the kit root beside `agent\`. Do not move
folders out of the kit before building.

## Build everything (one double-click)

1. Unzip the whole kit, e.g. to `C:\KirraNVRAgent-BuildKit-0.3.3\`.
2. Double-click **`Build-All.cmd`** (normal window, not admin).
   Security warning → **Run** (unsigned script from your own kit).
3. Missing dependencies install automatically via **winget**:
   Python 3.12, Inno Setup 6, .NET SDK 8, WiX 5.0.2 pinned
   (WiX 7 is not used — fee EULA), FFmpeg. First run can take a few
   minutes.
4. Outputs (verified by the scripts, size + SHA256 printed):
   - `agent\windows-installer\Output\KirraNVRAgent-Setup-0.3.3.exe`
   - `agent\windows-installer\Output\KirraNVRAgent-0.3.3.msi`

Build directly instead: `agent\windows-installer\Build-KirraNVRAgent.cmd`.

## Test install

1. Run Setup (or MSI) as admin on the test PC. Fresh install asks for
   KirraNVR address + token (KirraNVR → Sources → 💻 Desktop Agents →
   Pair new desktop (collect token) or Create token / Show existing) — or leave blank and configure after.
   Upgrade keeps config/token/confirmed camera.
2. Keep both post-install ticks (checked by default): **Configure**
   + **Start KirraNVR Agent tray icon**. In Configure (browser page http://127.0.0.1:8771/): collect/paste token, Detect
   cameras → pick webcam → confirm. Nothing streams before confirm.
3. KirraNVR should show your desktop webcam as a live tile; let it
   record, check Playback. Scheduled task **KirraNVR Agent** runs it
   at logon (only if configured + confirmed + enabled in KirraNVR).
4. Uninstall asks about deleting data (default keep).

## Tray test (same pattern as KirraBackup / KirraWatch tray)

1. Install Setup over the old one (keep both post-install ticks).
   A balloon "KirraNVR Agent - Tray icon running" should appear.
2. Click the **^ arrow** near the clock: KirraNVR Agent icon should be
   there (Windows 11 hides new icons in overflow) — drag it out to pin.
3. Right-click icon: Status / Open KirraNVR / Configure (browser page) /
   Pause camera (privacy) / Logs / Update check / Restart agent /
   Uninstall / Exit tray. Pause → KirraNVR tile shows paused, no
   frozen frame. Resume → live again.
4. Exit tray, then Start menu → KirraNVR → KirraNVR Agent Tray: icon
   comes back (agent kept running). Log off/on: icon returns by itself.
5. If still missing, check the log (new line each start, with script +
   icon path; "already running" = old tray still holding the mutex):
   `C:\ProgramData\KirraNVRAgent\kirranvr-agent-tray.log`
   Send Arizrah the last 5 lines — that says exactly where it stopped.

- SmartScreen warns because builds are unsigned: **More info → Run
  anyway**, only for a build you just made from this kit.
- Outbound to KirraNVR only (LAN/Tailscale): no inbound firewall rule,
  no port forwarding. Config/token/logs in
  `C:\ProgramData\KirraNVRAgent`, never Program Files.

No token or password is in this kit — never add one.

**Upgrade:** installer detects the installed agent version and upgrades in place (EXE: Upgrade/Repair/Uninstall choice; MSI: major upgrade), keeping `C:\ProgramData\KirraNVRAgent` config/token/camera — no re-pair. Downgrade blocked. Silent: EXE `/VERYSILENT`, MSI `msiexec /i <msi> /qn`. Uninstall keeps data by default.

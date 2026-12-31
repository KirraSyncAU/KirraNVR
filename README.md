<p align="center"><img src="assets/icon.svg" width="96" alt="KirraNVR icon"></p>

# KirraNVR — cameras made easy

**Auto-discover your cameras, one-click add, record to your NAS — open
source, no limitations, no subscription.**

KirraNVR is the camera/NVR app from
[KirraNAS OS](https://github.com/KirraSyncAU/KirraNAS), also standalone on
any Linux server. Other NVRs make you hunt for RTSP paths and edit YAML.
KirraNVR finds your cameras for you and suggests exactly how to add them.


<!-- kirra-e8-security -->
## 🛡 Security first — Essential Eight aligned

![Security first](https://img.shields.io/badge/Security-first-6d28d9) ![Essential Eight aligned](https://img.shields.io/badge/Essential%20Eight-aligned-0f766e) ![Password recovery](https://img.shields.io/badge/Password-recovery%20added-16a34a) ![No backdoor](https://img.shields.io/badge/No-backdoor%20%2F%20no%20default%20password-b91c1c)

**KirraNVR is built security-first, following the Australian Cyber Security Centre (ACSC) Essential Eight.** Security is not an add-on: it is part of the KirraSyncAU Build SOP applied to every project — secure sign-in, least-privilege access, patching, backups, audit logging, and plain-English guidance for normal users. *(Essential Eight aligned/followed — this is a design and build standard, not a formal ACSC certification.)*

- **Secure sign-in by default** — password show/hide (👁) on every password field, live password-strength meter, confirm-password on setup/reset, and an Essential Eight recommendation card on the login and setup screens.
- **Password recovery added** — one-use recovery codes shown once at setup in an in-app modal (copy / download / print, with a “saved securely” tick before you continue), TOTP two-factor authentication with backup codes, KirraNAS SSO admin reset where connected, and local console/SSH or timed one-use USB/share reset-file recovery for the owner. **No backdoor and no default/master password.**
- **Account protection** — failed-login lockout, sessions cleared on reset, and every recovery attempt audit-logged in the Log Viewer / Agent Actions journal.
- **Essential Eight in practice** — application control and patching guidance, restricted admin privileges, multi-factor authentication, regular backups with restore testing, and hardening defaults are built into setup, Pre-Install/Post-Install and Help guidance across KirraSyncAU apps.

![KirraNVR secure sign-in — password eye, strength meter, Essential Eight card and password recovery](docs/screenshots/login-essential-eight.svg)

📖 Full guide: [docs/ACCOUNT-RECOVERY.md](docs/ACCOUNT-RECOVERY.md) — recovery codes, 2FA, SSO/console reset, and what to do if you are locked out.
<!-- /kirra-e8-security -->

## Screenshots (demo data)

![Live view](docs/screenshots/02-live.svg)
![Add camera](docs/screenshots/03-add-camera.svg)
![Other NVRs](docs/screenshots/04-other-nvrs.svg)
![Playback](docs/screenshots/05-playback.svg)
![Alerts](docs/screenshots/06-alerts.svg)
![Settings](docs/screenshots/07-settings.svg)
![Desktop Agent token panel](docs/screenshots/08-desktop-agent.svg)
![Help → About](docs/screenshots/09-help-about.svg)
![First-run setup wizard](docs/screenshots/10-setup-wizard.svg)
![Login](docs/screenshots/01-login.svg)

## First-run setup wizard

Open KirraNVR after installing: a fresh install lands on the **setup
wizard** (`/setup`, also linked from the login screen). Choose how to
sign in:

- **🏠 Continue with KirraNAS** — SSO, one login for everything (only
  shown when KirraNAS configured it; skips the wizard).
- **👤 Create my KirraNVR admin account** — your own KirraNVR
  username/password, no KirraNAS or Linux account needed.
- **🐧 Use my Linux account** — standalone installs, PAM login.

Already have cameras/settings and want your own account? Sign in with
KirraNAS/Linux first, then open `/setup` — this stops a stranger on the
LAN claiming admin on an existing install.

## Features

- **✏️ Edit camera** — every live tile and Settings card has Edit: name,
  brand, host/IP, RTSP port, username, password change (blank keeps the
  current one — never shown), main/sub stream + snapshot URLs, ONVIF,
  location/room, enabled on/off, record mode/quality/retention. Host/port
  changes rewrite stream URLs (paths kept); Test connection shows a live
  preview before you save (Save anyway if the camera is offline right
  now). Recordings, history and identity survive edits and renames.
- **💻 Desktop Agent (unique Kirra integration)** — add your computer's
  webcam (or any connected camera) to KirraNVR: **Pair new desktop**
  in **Sources → 💻 Desktop Agents** for a one-time code, then collect the
  token in the agent's loopback browser page (**http://127.0.0.1:8771/**,
  tray → Configure — like the Backup app), or paste that desktop's own existing token
  (token panel: Agent URL, Show existing with admin password, Copy/Hide,
  Generate NEW replaces). Run the agent on that Windows/Mac/Linux
  computer, confirm there, and it becomes a normal KirraNVR camera —
  live, snapshot and recording to your NAS. **Search / scan network
  for agents** finds desktops by mDNS `_kirranvr-agent._tcp` identity
  (hostname/IP/agent id/camera, unpaired/pending/paired; token never
  broadcast — pairing proves ownership, you approve in KirraNVR and
  confirm on the desktop). The agent page has a **live preview**
  (picture + resolution, pause) so you can check the camera works
  before confirming. Pause/Stop on the desktop
  is instant privacy; revoke the token any time. Same PC again:
  connection lost auto-reconnects; uninstall keep-data (default)
  resumes same token/camera; delete-data/Windows reinstall uses
  **🔁 Reconnect this PC** on that desktop's card (collects its
  existing token, same camera/recordings, no duplicate) or Show
  existing + paste — Generate NEW only if compromised. Pairing that
  PC as new is refused with a plain conflict message (revoke the old
  token first for a replacement PC, then its camera is reassigned,
  recordings kept). See
  [agent/README.md](agent/README.md). Windows: ready Setup EXE / MSI
  download from KirraNVR itself (Sources → 💻 Desktop Agents) with
  native system tray, logon task and ProgramData config. Honest limits: JPEG frame-push
  (default 5 fps, no audio); Windows EXE/MSI are built by Rasel on
  his desktop for releases.

- **❓ Help → ⭐ About** — Getting started / User guide / Troubleshooting / About (version, GitHub, releases, credit, licence, copy system info with no secrets); version in header/footer opens About. Kirra standard across all Kirra apps.
- **↻ Refresh + IP-change recovery** — live tiles show make/model/serial/MAC (ONVIF); if a camera's IP changes, Refresh finds the same camera by serial/MAC/UUID, updates its address and brings it back online (asks first if identity isn't known yet, never guesses between identical cameras). Identity is learned automatically while cameras are reachable, view-only cameras are probed periodically, and other-brand NVRs (Dahua/Hikvision) get the same ↻ Refresh / find new IP recovery for the whole box and all its channels. A DHCP reservation on the router is still the tidy fix.
- **🔍 Auto-discovery** — ONVIF WS-Discovery, mDNS and network scan find
  cameras on your LAN automatically.
- **💡 Adding suggestions** — brand/model recognised (Hikvision,
  Dahua/Amcrest, Reolink, Axis, Tapo/VIGI, UniFi, Foscam, generic ONVIF)
  with main/sub stream URLs, confidence score and setup notes.
- **➕ One-click add** — pick a suggestion, enter camera username/password,
  Test stream, done. No YAML, no RTSP path hunting.
- **📺 Live view wall** — drag tiles to arrange, 1×1–8×8 plus 6×4, 8×4 and custom columns×rows layouts with paging (saved), snapshots + live MJPEG, PTZ controls ready (ONVIF PTZ phase 2).
- **📡 Sources → 🗄️ Other NVRs** — already own a Dahua/Amcrest, Hikvision, Reolink,
  Uniview or generic RTSP NVR (e.g. at your parents' house)? Add it under
  Sources: brand, reachable host/IP/DDNS, RTSP port, username/password and
  channel count, with Test connection + live preview. Every channel becomes
  a KirraNVR camera — live view, recording, retention and playback included,
  record-all/view-only per device. Note: a device QR/serial identifies the
  box for the vendor app but cannot stream by itself; the NVR must be
  reachable from KirraNAS (same LAN, VPN/Tailscale — recommended — or a
  forwarded RTSP port) with RTSP enabled. No vendor cloud is used; an
  optional serial note is stored privately and shown masked.
- **🧭 Wizard UX** — Live / Add camera / 📡 Sources (Other NVRs + 💻 Desktop Agents) / Playback / Alerts / Settings tabs; 4-step add wizard with brand search and camera preview thumbnails.
- **🎞️ Playback timeline + 🔔 Alerts panel** — recording bars by hour, time slider, motion/person/offline alert list.
- **▶ Full-day playback + ⚡ Quick summary** — play the whole day continuously across segments (gaps skipped, moving playhead + day clock), or make a timelapse summary of the recorded day in ~24 min (60×), ~5 min (300×) or ~1½ min (900×) and export it as MP4.
- **🔴 Recording** — to your pool/share, always or on a tap-the-hours
  schedule, 10-minute MP4 segments, automatic retention cleanup.
  Per-camera quality: **Original copy** (default, ~15–25 GB/day),
  **H.265 compressed** full resolution (~6–14 GB/day), or **Web 720p**
  H.264 (~3–7 GB/day, plays in every browser) — dropdown in Settings
  explains each with a storage estimate; changing quality restarts
  that camera's recording.
- **♻️ Storage loop guard + 🟢🟡🔴 HDD banner** — dashboard banner shows
  disk total/used/free, recordings size, estimated days left and keep-days
  retention (yellow dismissible for the day, red persistent). Settings →
  Recording sets minimum free GB (default 5), warn-below GB (default 15)
  and maximum recordings GB (0 = no cap); oldest finished segments delete
  first, the current recording is never touched, cleanups log to Alerts.
- **🖥️ System tab** — mode (KirraNAS pool/share vs standalone local vs
  container-labelled), host/version/uptime, CPU/memory/disk graphs,
  recorder status and warnings.
- **☁️ Cloud & Shares (rclone)** — same GUI experience as KirraBackup &
  Sync: left submenu + Connected Remotes tree (Test/Browse/Configure/
  Edit/Delete per remote and per share), right Cloud remotes form
  (SMB/SFTP/WebDAV/S3/B2/Drive/OneDrive/Dropbox/Box/pCloud, Test
  connection → Add remote → Refresh). Browse a share and Configure
  selects it as the recording destination; Sync keeps a local cache
  fallback (recording never stops if the remote is down), Mount records
  straight to the mountpoint. Credentials only in rclone's config file
  (0600, obscured/masked). Destination picker also test/switches local
  or mounted SMB/NFS folders, preserving old recordings.
- **⚙️ Graphical configuration** — storage, retention slider, per-camera
  record mode and detection toggles, alerts webhook/email.
- **🔐 KirraNAS login** — "Continue with KirraNAS" SSO / gatekeeper when
  integrated; PAM host login standalone.
- **🧠 AI roadmap** — local motion/person/vehicle detection (phase 2),
  zones, camera-VLAN wizard (phase 3). See
  [docs/DESIGN.md](docs/DESIGN.md).

## Users & roles
Settings → **👥 Users** (admin only): create own KirraNVR users with **admin** (everything),
**operator** (watch/playback/PTZ/record/summary) or **viewer** (read-only) roles, disable/delete,
reset passwords — every change audit-logged. Usernames are case-insensitive, passwords
case-sensitive. Installed/accessed via **KirraNAS SSO/Gatekeeper**, the KirraNAS user applies
automatically (identity, role and per-app ACL; ACL-deny is refused) and appears as
**KirraNAS-managed** — manage that password/role/access in KirraNAS. Own users keep working
when SSO is not used. Every user row carries a **Source** badge so SSO and app-only accounts are
never confused: **KirraNAS SSO** (managed in KirraNAS, not editable here), **App-only**
(KirraNVR-only login, editable here) or **Host-PAM** (host Linux account) — with per-source
counts and a filter; the same username may appear once per source.

**Password health** (same standard as every Kirra app): wherever a KirraNVR
password is set/changed — setup wizard create admin, Settings → Users create
and reset password — a live local strength meter (bar + Weak/Fair/Strong/
Excellent + score, length/mix/common/username/repeat-sequence issues),
Essential Eight tips (14+ passphrase, unique/never reuse, MFA/passkey,
password manager, never share), confirm-match and show/hide eye apply. Very
weak passwords are blocked in the browser and on the server with a plain
reason (under 8, common incl. leet/trailing variants, same as the username,
all the same character, Weak overall); Fair is warned but allowed. Checking
is local only — never sent anywhere, logged, or stored in plain text. Login,
token-reveal and camera password fields get no meter.

## Installation

Same pattern as every Kirra app — pick how you run it, then the
first-run wizard, token connect (Desktop Agent), update and uninstall
work the same way everywhere, including Windows.

| Type | How | Best for |
|---|---|---|
| 🏠 KirraNAS App Store | Install KirraNVR from the App Store / dock, open through Gatekeeper with KirraNAS SSO | KirraNAS users (recommended) |
| 🐧 Native (Debian/Ubuntu) | `curl -fsSL https://raw.githubusercontent.com/KirraSyncAU/KirraNVR/main/install.sh \| sudo bash` then open `http://<server-ip>:8770/` | Any Linux server / NAS |
| 🐳 Docker | `docker build -t kirranvr . && docker run -d --name kirranvr --network host -v kirranvr-data:/data kirranvr` | Docker hosts |
| 📦 LXC (Proxmox) | Create a Debian 12 LXC (unprivileged + nesting, onboot), then run the native curl install inside it | Proxmox test/production CT |
| 🪟 Windows Desktop Agent EXE/MSI | Download the ready Setup EXE (or MSI) from KirraNVR: Sources → 💻 Desktop Agents; run it, tray → Configure opens `http://127.0.0.1:8771/` | Adding a Windows PC webcam — see [agent/README.md](agent/README.md) |

![First-run setup wizard](docs/screenshots/10-setup-wizard.svg)

**First run:** fresh install lands on the setup wizard — Continue with
KirraNAS SSO, create your own KirraNVR admin, or use your Linux account.

![Desktop Agent token panel](docs/screenshots/08-desktop-agent.svg)

**Download Windows agent (EXE / MSI only):** Sources → 💻 Desktop Agents →
**⬇️ Download Windows agent (EXE / MSI 0.3.7)** serves the ready
`KirraNVRAgent-Setup-0.3.7.exe` (144,779,265 bytes, SHA256
`8d24045473342fcdc6ebcdc8dd368ff7a347c2ed9a558c15652105ea27d323b9`) and
`KirraNVRAgent-0.3.7.msi` (155,279,360 bytes, SHA256
`98fecf4d28fde3ab30ffe49617472aed33f436ce345e8166aac697c4d3ba1aef`)
from this KirraNVR (admin-only, hash verified, resume supported) — no
build kit download, nothing to build on the Windows PC. The large
installers are not in git: an admin places them in the server downloads
folder (`/opt/kirranvr/downloads`, `/srv/kirranvr/downloads`, or
`$KIRRANVR_DOWNLOADS_DIR` — see [downloads/README.md](downloads/README.md));
until then the card says plainly they are not hosted yet. Run the EXE
(or MSI), then tray → Configure (`http://127.0.0.1:8771/`), Pair
new desktop for the one-time code, Detect cameras, check the live
preview and Confirm. No Windows server download is offered — the
KirraNVR server runs on Linux/KirraNAS/Docker/LXC.

**Desktop Agent token:** Sources → 💻 Desktop Agents — unique token per
desktop, always-visible panel (Agent URL, hostname/IP/port/status),
Show existing with admin re-entry, Copy/Hide, auto-hide 60s, Generate
NEW replaces only that desktop; or Pair new desktop with a one-time
code the agent collects on its loopback page `http://127.0.0.1:8771/`.
Same PC again: Reconnect this PC — no duplicate camera.

**Update:** re-run the same install command (native/LXC), pull/rebuild
the image (Docker), or install the newer EXE/MSI over the top
(Windows) — cameras, recordings and tokens are preserved.
**Uninstall:** remove the app/service/container; recordings and
`config.json` stay until you delete them yourself. Desktop Agent:
uninstall keeps its data by default so reinstall resumes the same
camera; delete-data uses Reconnect this PC.

## Try the demo (no cameras needed)

```bash
python3 app.py --demo --port 8770
# open http://127.0.0.1:8770/  login demo / demo
# press Discover — simulated Hikvision/Reolink/Tapo cameras appear
```

## Safety & privacy

Only record cameras you own or have permission to monitor. Put cameras on
a separate VLAN with no internet access where possible, change default
camera passwords, and use KirraNAS Remote Access (Tailscale/Cloudflare)
instead of port-forwarding. Camera passwords and Desktop Agent tokens (encrypted + hash) are stored only in
`config.json` (mode 600); passwords are never shown in the UI/API and
agent tokens are encrypted at rest and only shown after admin re-entry (auto-hide 60s); pairing codes are one-time, 10 minutes. Only confirm a Desktop Agent
camera on a computer you own — Pause/Stop there stops streaming
instantly, and revoking its token cuts it off completely.

## Credit & licence

KirraSyncAU builds open, secure, subscription-free software. KirraNVR is
led by founder Rasel Mahmud — concept, product vision and project
management — with development executed by Ashi and Arizrah as part of the
KirraSyncAU team.

MIT licensed. KirraNVR is KirraSyncAU's own clean-room creation —
original implementation, no third-party code or branding copied;
see docs/DESIGN.md and
[COPYRIGHT.md](COPYRIGHT.md). Copyright contact: KirraSyncAU@gmail.com

**🎙 Desktop microphone (opt-in, default OFF):** in the agent Configure page, Detect, pick a microphone and tick **Record microphone** only if you want sound. MIC LIVE shows in agent + KirraNVR, mute/pause closes the mic instantly, recordings get synced AAC audio and Live view has live listen. Unticked = microphone never opened.

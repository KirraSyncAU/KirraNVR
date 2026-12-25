# Changelog
## 0.2.8 — 25 Dec 2026
Live refresh + camera identity / IP-change recovery (Rasel): ↻ Refresh on every live tile and ↻ Refresh all. KirraNVR learns each camera's make, model, serial number, firmware and MAC via ONVIF GetDeviceInformation (WS-Security digest), WS-Discovery UUID and the ARP table — shown on the tile and in the Discover wizard, stored when a camera is added or refreshed. If a camera stops answering (or a different camera takes its old IP), Refresh scans (ONVIF/mDNS first, then the camera's old network + LAN) and, on a unique strong identity match (serial/MAC/UUID — never make/model alone), rewrites the stream/snapshot URLs to the new IP, restarts recording and brings it back online. With no stored identity yet it lists likely candidates for one-tap confirmation instead of guessing. A failing recorder also triggers this recovery automatically (at most every 10 minutes).
## 0.2.7 — 25 Dec 2026
First-run setup wizard (Rasel): fresh installs land on /setup from the login screen — Continue with KirraNAS (SSO, skips wizard), create your own KirraNVR admin account (pbkdf2-hashed, no KirraNAS/Linux account needed), or use a Linux account. Existing installs: sign in with KirraNAS/Linux first, then /setup creates the own account (a LAN stranger cannot claim admin). Own-account login added; PAM conversation replies now malloc'd (failed Linux login could crash the process).
## 0.2.6 — 25 Dec 2026
IP-change sign-in fix: KirraNAS-managed OIDC settings from the environment now always override the copy persisted in config.json (a stale old-IP issuer in config.json bounced "Continue with KirraNAS" to the dead old address even after KirraNAS repaired the container env), and the OIDC redirect_uri is built from X-Forwarded-Proto/Host behind the KirraNAS HTTPS proxy instead of http://127.0.0.1:8770.

## 0.2.5 — 25 Dec 2026
No browser popups: every status message (Saved, recording start/stop, PTZ, settings, folder pick) now shows as an in-app floating toast (green success / red error / blue info, auto-dismiss, ✕ to close), and Remove camera uses an in-app floating confirmation dialog (Esc / click outside cancels). No alert/confirm/prompt anywhere in the UI.

## 0.2.4 — 25 Dec 2026
KirraNAS module sync: cameras/settings changed in the KirraNAS KirraNVR module (quality, mode, retention, storage) sync into the bundle config, and the recorder restarts a camera within a minute when its quality changed externally. Settings: 📁 Browse picker for Record-to folder (pools/mounts/homes), top keep-days slider clarified as default for new cameras with explicit Apply-to-all (per-camera Keep days overrides). Reinstalling the bundle from KirraNAS now rebuilds the image so updates land (data/config kept).
## 0.2.3 — 25 Dec 2026
Full-day playback: ▶ Play full day plays continuously across all segments (gaps skipped with notice), 24h timeline with moving playhead + day clock, coverage/gap summary, speeds to 16×. ⚡ Quick summary: timelapse of the whole recorded day at 60× (~24 min), 300× (~5 min, default) or 900× (~1½ min) — keyframe-only decode so it is fast on a NAS, progress bar, cached, plays in the preview window and exports as MP4. Motion-only highlights arrive with AI detection (phase 2).
## 0.2.2 — 25 Dec 2026
Per-camera recording quality: Original copy (default, stream copied), H.265 compressed (CRF 28, max 1.5 Mbps, hvc1), Web 720p H.264 (CRF 26, max 0.8 Mbps), with storage estimates in the Settings dropdown, quality badge on live tile, recorder restart on change, clear error if ffmpeg lacks the encoder.
## 0.2.1 — 25 Dec 2026
Playback preview window (camera/date selectors, clickable timeline, prev/next, speed, download, Range seeking). Recording fix: camera audio MP4 cannot copy (e.g. Tapo pcm_alaw) is transcoded to AAC instead of ffmpeg dying and leaving 0-byte segments every minute; fragmented MP4 segments, recorder health + error on the camera tile, retry backoff, empty-segment cleanup.
## 0.2.0 — 24 Dec 2026
User-friendly UX refresh (reference-inspired, clean-room): Live/Add/Playback/Alerts/Settings tabs, draggable camera grid with saved 1x1-4x4 layout, 4-step add wizard with brand search + discovered-camera thumbnails, PTZ control placeholder (ONVIF PTZ phase 2), playback timeline bar, alerts panel, settings tabs. Screenshots refreshed (demo data).
## 0.1.0 — 24 Dec 2026
Phase 1: ONVIF/mDNS/subnet auto-discovery with brand suggestions and
one-click add, live view grid (snapshot + MJPEG proxy), recording to
pool/share with schedule + retention, graphical config, PAM + KirraNAS
OIDC login, demo mode with simulated cameras.

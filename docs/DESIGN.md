# KirraNVR — design

KirraNVR is a KirraSyncAU product, conceived and led by Rasel Mahmud
(Founder — concept, vision, project direction) and developed by the
KirraSyncAU engineering team (Ashi and Arizrah, AI development assistants).

## Why

Existing NVRs are powerful but hard to set up: Frigate needs YAML editing
and knowing each camera's RTSP path; iSpy/Agent DVR has a huge camera
database but remote access/AI are subscription features; OpenNVR is an
AI platform first. Rasel's brief (24 Dec 2026): **user ease and graphical
configuration, auto-discover cameras, adding suggestions** — a normal
user should plug in a camera, press Discover, pick the suggestion, type
the camera password, and be recording. No YAML, no RTSP path hunting.

## Reference projects (ideas only — clean-room, no code/branding copied)

| Project | Licence | What we learned | What we do differently |
|---|---|---|---|
| iSpy / Agent DVR (ispysoftware/ispy) | Proprietary; free local personal use, subscription for remote/AI/business | Huge per-brand camera database, network camera wizard, ONVIF available-list | Open source MIT, no subscription, brand profiles built-in, KirraNAS SSO |
| Frigate (blakeblackshear/frigate) | MIT code; "Frigate" trademark reserved | Motion-gated local AI object detection, sub-stream detect / main-stream record, retention by event, low-latency live | Graphical setup instead of YAML; discovery + suggestions; AI is phase 2, optional accelerator |
| OpenNVR (open-nvr/open-nvr) | AGPL-3.0 core, Apache-2.0 SDKs | Any-camera/any-model contract, camera network isolation, audit trail, app catalog | Simpler home/small-site focus; camera VLAN guidance; no AGPL code used |

Upstream projects are credited here as inspiration. KirraNVR contains no
code, assets or branding from them and does not fork them. Optional future
integration (e.g. running Frigate as a KirraNAS bundle behind the
gatekeeper, credited upstream) remains possible under its MIT licence.

## Phase 1 (built)

- **Discovery**: ONVIF WS-Discovery (multicast probe, parse ProbeMatches
  scopes/name/hardware), mDNS (`_rtsp._tcp`/`_onvif._tcp` via avahi when
  present), subnet scan (TCP probe of camera ports 554/8554/80/443/8000/
  8080/37777/2020/88/7447, HTTP title/server banner, RTSP OPTIONS).
- **Suggestions**: brand profiles (Hikvision, Dahua/Amcrest, Reolink, Axis,
  Tapo/VIGI, UniFi, Foscam, generic ONVIF/RTSP) with main/sub RTSP
  templates, snapshot URL, setup notes and a confidence score + reason
  ("port 37777 open", "ONVIF reply", "brand identified").
- **One-click add wizard**: Discover → suggestion card → name/username/
  password → Test stream (ffprobe codec/resolution) → Add.
- **Live view grid**: snapshot refresh + MJPEG live proxy (ffmpeg,
  sub-stream, 5 fps) so browsers need no RTSP support and cameras see one
  connection.
- **Recording**: ffmpeg segment recorder (10-minute MP4, stream copy, no
  re-encode) to a pool/share folder, per-camera mode
  always/schedule (tap-the-hours grid)/motion/off, retention days with
  automatic cleanup, scheduler loop enforcing schedule + retention.
- **Graphical config**: storage path, retention slider, per-camera
  record mode/hours/detect toggles, alerts webhook/email fields.
- **Auth**: PAM host login standalone; KirraNAS OIDC ("Continue with
  KirraNAS") when issuer configured; KirraNAS gatekeeper front door when
  installed as a bundle. Camera passwords stored only in config.json
  (mode 600), masked in every API/UI response.
- **Demo mode**: simulated discovery (Hikvision/Reolink/Tapo) + demo
  cameras, no hardware needed.

## 0.3.0 (built)

- **Edit camera**: full in-app edit form (live tile + Settings) over the
  same camera record — id, identity, source NVR/channel, layout and the
  pinned recordings folder survive renames/host changes; host/port edits
  rewrite stream/snapshot URLs preserving paths; password blank = keep,
  never returned; duplicate-stream check excludes self; enabled=false
  stops recording and is respected by scheduler/live, re-enable resumes
  per schedule; stream/credential/quality changes restart the recorder;
  audit log records field names only.
- **Desktop Agent**: KirraNVR-issued tokens, **unique per desktop/agent**
  (never one shared token; each pairing-code collect creates that
  desktop's own token, labelled by desktop/hostname; cameras, heartbeat,
  frame-rate, revoke and rotate are scoped to that token_id; Generate
  NEW replaces only that desktop's token). Token panel always visible
  (Agent URL, hostname/LAN IP/port/endpoint/count/last used/status,
  Show existing with admin re-entry + auto-hide 60s, Copy/Hide);
  tokens encrypted at rest (encrypt-then-MAC, server secret in config
  0600) with SHA-256 hash authenticating, constant-time compare, audit.
  Pairing codes: one-time XXXX-XXXX, 10 min, hashed, rate-limited,
  redeemed at POST /api/agent/pair. KirraNAS does not mint tokens.
  Token-authenticated register/heartbeat/state/frame
  API (header auth, size/rate limits, JPEG validation, no token logging).
  Registration requires desktop-side confirmation and is idempotent by
  reconnect identity (token+device, then agent install+device, then
  cameras bound by a Reconnect-this-PC code), creating a normal camera.
  Reconnect codes are bound to an existing token record and return that
  desktop's token (legacy hash-only records rotate in place, cameras
  keep token_id); same hostname+device under another active token is a
  plain 409 conflict (use Reconnect, or revoke first for a replacement
  PC — then the camera is reassigned preserving id/recordings).
  (`source_type=desktop_agent`). Live/snapshot serve the latest pushed
  frame with live/paused/stale/offline states; privacy pause drops the
  frame server-side. Recording pipes agent MJPEG frames through ffmpeg
  (libx264) into the existing segment/retention/playback machinery.
  Agent client (`agent/`): Windows DirectShow/MediaFoundation, macOS
  AVFoundation, Linux V4L2 detection; OpenCV or ffmpeg capture; Tkinter
  loopback browser config http://127.0.0.1:8771/ like the Backup app (loopback bind only, one-time local code → HttpOnly SameSite cookie, CSRF, Host check, token masked; tray/Start Menu/post-install Configure opens it, headless task serves it), Tkinter GUI fallback + CLI, native Windows tray, reconnect backoff, TLS verified by default.

## Roadmap

- **Phase 2 — motion/AI (Frigate-style)**: motion gating on sub-stream,
  local object detection (person/vehicle/animal; CPU/OpenVINO/Coral
  optional), zones/masks drawn in UI, event clips + snapshots, alerts
  (webhook/email/push), retention by event type, timeline playback.
- **Phase 3**: ONVIF PTZ control + presets, two-way audio where supported,
  ONVIF event subscription, camera VLAN wizard (isolate cameras, no
  internet route — OpenNVR-style), Home Assistant MQTT discovery,
  face/plate recognition opt-in, mobile PWA push, multi-site.
- **Essential Eight**: 2FA/passkeys via KirraNAS SSO, audit log, camera
  credential vaulting in KirraVault, offline/immutable recording copy via
  KirraBackup & Sync.

## Security notes

- Only record cameras you own or have permission to monitor.
- Put cameras on a separate VLAN with no internet access where possible;
  KirraNVR is then the only way in (remote access via KirraNAS Tailscale/
  Cloudflare wizard, never port-forward cameras).
- Change default camera passwords; use a dedicated viewer account.

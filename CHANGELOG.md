# Changelog
## 0.2.1 — 25 Dec 2026
Playback preview window (camera/date selectors, clickable timeline, prev/next, speed, download, Range seeking). Recording fix: camera audio MP4 cannot copy (e.g. Tapo pcm_alaw) is transcoded to AAC instead of ffmpeg dying and leaving 0-byte segments every minute; fragmented MP4 segments, recorder health + error on the camera tile, retry backoff, empty-segment cleanup.
## 0.2.0 — 24 Dec 2026
User-friendly UX refresh (reference-inspired, clean-room): Live/Add/Playback/Alerts/Settings tabs, draggable camera grid with saved 1x1-4x4 layout, 4-step add wizard with brand search + discovered-camera thumbnails, PTZ control placeholder (ONVIF PTZ phase 2), playback timeline bar, alerts panel, settings tabs. Screenshots refreshed (demo data).
## 0.1.0 — 24 Dec 2026
Phase 1: ONVIF/mDNS/subnet auto-discovery with brand suggestions and
one-click add, live view grid (snapshot + MJPEG proxy), recording to
pool/share with schedule + retention, graphical config, PAM + KirraNAS
OIDC login, demo mode with simulated cameras.

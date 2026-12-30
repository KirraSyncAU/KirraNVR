#!/usr/bin/env bash
# KirraNVR installer — Debian/Ubuntu, Fedora/RHEL, Arch. Run as root.
set -euo pipefail
if [ "${1:-}" = "--uninstall" ]; then
  systemctl disable --now kirranvr 2>/dev/null || true
  rm -f /etc/systemd/system/kirranvr.service; systemctl daemon-reload
  echo "KirraNVR service removed. Data kept in /opt/kirranvr."
  exit 0
fi
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
if command -v apt-get >/dev/null; then
  apt-get update -qq && apt-get install -y -qq python3 ffmpeg avahi-utils libpam0g rclone || apt-get install -y -qq python3 ffmpeg avahi-utils libpam0g >/dev/null
elif command -v dnf >/dev/null; then
  dnf install -y -q python3 ffmpeg avahi-tools pam || dnf install -y -q python3 ffmpeg pam
elif command -v pacman >/dev/null; then
  pacman -Sy --noconfirm python ffmpeg avahi pam
fi
mkdir -p /opt/kirranvr
SRC="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$SRC/app.py" ]; then cp "$SRC/app.py" /opt/kirranvr/app.py;
else curl -fsSL https://raw.githubusercontent.com/KirraSyncAU/KirraNVR/main/app.py -o /opt/kirranvr/app.py; fi
# Bundled Windows Desktop Agent BuildKit zip (Sources -> Desktop Agents
# download). Best-effort: the app falls back to GitHub main without it.
mkdir -p /opt/kirranvr/downloads
if [ -d "$SRC/downloads" ]; then cp -f "$SRC"/downloads/* /opt/kirranvr/downloads/ 2>/dev/null || true;
else curl -fsSL https://raw.githubusercontent.com/KirraSyncAU/KirraNVR/main/downloads/KirraNVRAgent-BuildKit-0.3.7.zip.b64 \
       -o /opt/kirranvr/downloads/KirraNVRAgent-BuildKit-0.3.7.zip.b64 || true; fi
cat > /etc/pam.d/kirranvr <<'PAM'
auth required pam_unix.so
account required pam_unix.so
PAM
cat > /etc/systemd/system/kirranvr.service <<'UNIT'
[Unit]
Description=KirraNVR — easy cameras for KirraNAS
After=network-online.target
[Service]
ExecStart=/usr/bin/python3 /opt/kirranvr/app.py --port 8770
WorkingDirectory=/opt/kirranvr
Environment=KIRRANVR_HOME=/opt/kirranvr
Restart=on-failure
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable kirranvr && systemctl restart kirranvr
IP=$(hostname -I | awk '{print $1}')
echo "KirraNVR installed: http://${IP}:8770/  (login with your Linux account)"

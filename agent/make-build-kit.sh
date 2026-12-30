#!/usr/bin/env bash
# Make standalone KirraNVRAgent BuildKit zip: Build-All.cmd +
# README-BUILD-KIT.md at kit root beside agent/ so Rasel can unzip
# anywhere on his desktop and double-click Build-All.cmd.
# Same structure/guards as Ashi's KirraBackup/KirraWatch kits.
set -euo pipefail
cd "$(dirname "$0")"   # agent/
VER="${1:-0.3.7}"
OUT="${2:-$HOME/workspace/your_files/kirranvr/KirraNVRAgent-BuildKit-$VER.zip}"
STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
ROOT="$STAGE/KirraNVRAgent-BuildKit-$VER"; mkdir -p "$ROOT/agent"
cp Build-All.cmd README-BUILD-KIT.md "$ROOT/"
# agent/ payload (no build outputs, caches or local config)
cp kirranvr_agent.py requirements.txt README.md Build-All.cmd \
   README-BUILD-KIT.md make-build-kit.sh "$ROOT/agent/"
mkdir -p "$ROOT/agent/windows-installer"
cp windows-installer/Build-KirraNVRAgent.cmd \
   windows-installer/build-windows.ps1 \
   windows-installer/KirraNVRAgent.iss \
   windows-installer/KirraNVRAgent.wxs \
   windows-installer/KirraNVRAgentTray.ps1 \
   windows-installer/README-BUILD-WINDOWS.md \
   windows-installer/README.md \
   windows-installer/version.txt \
   windows-installer/kirranvr-agent.spec \
   windows-installer/make-icon.py \
   "$ROOT/agent/windows-installer/"
# Icon is binary: generated, not committed (build script regenerates too)
python3 "$ROOT/agent/windows-installer/make-icon.py" \
        "$ROOT/agent/windows-installer/kirranvr.ico"
find "$ROOT" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$ROOT" -name '*.pyc' -delete
# Windows line endings for scripts the desktop runs
python3 - "$ROOT" <<'PY'
import pathlib, sys
for p in pathlib.Path(sys.argv[1]).rglob("*"):
    if p.suffix.lower() in (".cmd", ".ps1", ".iss"):
        data = p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        p.write_bytes(data)
PY
# Verify required paths before zipping
for p in Build-All.cmd README-BUILD-KIT.md \
  agent/kirranvr_agent.py agent/requirements.txt \
  agent/windows-installer/Build-KirraNVRAgent.cmd \
  agent/windows-installer/build-windows.ps1 \
  agent/windows-installer/KirraNVRAgent.iss \
  agent/windows-installer/KirraNVRAgent.wxs \
  agent/windows-installer/KirraNVRAgentTray.ps1 \
  agent/windows-installer/README-BUILD-WINDOWS.md \
  agent/windows-installer/README.md \
  agent/windows-installer/version.txt \
  agent/windows-installer/kirranvr-agent.spec \
  agent/windows-installer/kirranvr.ico; do
  test -e "$ROOT/$p" || { echo "MISSING in kit: $p" >&2; exit 1; }
done
grep -q "$VER" "$ROOT/agent/windows-installer/Build-KirraNVRAgent.cmd"
grep -q 'winget' "$ROOT/agent/windows-installer/build-windows.ps1"
grep -q 'Gyan.FFmpeg' "$ROOT/agent/windows-installer/build-windows.ps1"
grep -q 'Python.Python.3.12' "$ROOT/agent/windows-installer/build-windows.ps1"
grep -q 'JRSoftware.InnoSetup' "$ROOT/agent/windows-installer/build-windows.ps1"
grep -q 'Microsoft.DotNet.SDK.8' "$ROOT/agent/windows-installer/build-windows.ps1"
grep -q '5.0.2' "$ROOT/agent/windows-installer/build-windows.ps1"
# WiX v5 schema guard: .wxs must be well-formed XML with no <Condition>
# child element (WIX0005 broke agent MSI 28 Dec)
python3 - "$ROOT/agent/windows-installer/KirraNVRAgent.wxs" <<'PY'
import sys, xml.etree.ElementTree as ET
for f in sys.argv[1:]:
    root = ET.parse(f).getroot()
    bad = [e.tag for e in root.iter() if e.tag.endswith('}Condition')]
    assert not bad, f"{f}: <Condition> child element not allowed in WiX v5"
    print("wxs OK:", f)
PY
# Inno guard: UninstallSilent raises during Setup; must be IsUninstaller-guarded
ISS="$ROOT/agent/windows-installer/KirraNVRAgent.iss"
grep -q 'if not IsUninstaller' "$ISS" || { echo "UNGUARDED UninstallSilent: $ISS" >&2; exit 1; }
grep -q 'PrepareToInstall' "$ISS" || { echo "NO PrepareToInstall: $ISS" >&2; exit 1; }
# Inno guard: no nested brace inside a { } Pascal comment (0.3.3 _is1 abort)
python3 - "$ISS" <<'PYEOF'
import sys
code=open(sys.argv[1]).read().split("[Code]",1)[1]; i=0
while i < len(code):
    if code[i]=="'":
        i+=1
        while i < len(code):
            if code[i]=="'":
                if i+1 < len(code) and code[i+1]=="'": i+=2; continue
                break
            i+=1
    elif code.startswith("(*",i):
        i=code.index("*)",i)+2; continue
    elif code[i]=="{":
        j=code.index("}",i)
        assert "{" not in code[i+1:j], "nested brace in Inno comment: "+code[i:j+1]
        i=j
    i+=1
print("iss comment OK:", sys.argv[1])
PYEOF
# ProgramData config + visible tray guard (28 Dec Permission denied / no tray)
grep -q 'ProgramData' "$ROOT/agent/kirranvr_agent.py" || { echo "agent config not ProgramData" >&2; exit 1; }
grep -q 'commonappdata' "$ISS" || { echo "installer data not ProgramData" >&2; exit 1; }
grep -q 'commonstartup' "$ISS" || { echo "no tray startup shortcut" >&2; exit 1; }
grep -q 'Root: HKLM' "$ISS" || { echo "tray Run not HKLM" >&2; exit 1; }
if grep -q 'skipifsilent unchecked' "$ISS"; then echo "tray postinstall unchecked" >&2; exit 1; fi
grep -q 'Start KirraNVR Agent tray icon' "$ISS" || { echo "no tray postinstall tick" >&2; exit 1; }
# Tray + build scripts ASCII-only (PowerShell 5.1 misreads UTF-8 no BOM)
python3 - "$ROOT/agent/windows-installer/KirraNVRAgentTray.ps1" \
          "$ROOT/agent/windows-installer/build-windows.ps1" <<'PY'
import sys
for f in sys.argv[1:]:
    data = open(f, "rb").read()
    assert all(b < 128 for b in data), f"{f}: not ASCII-only"
    print("ascii OK:", f)
PY
# No secrets in the kit
if grep -RInE 'knvr_agent_[A-Za-z0-9_-]{8,}' "$ROOT" >/dev/null; then
  echo "TOKEN-LIKE STRING IN KIT" >&2; exit 1
fi
mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"
(cd "$STAGE" && zip -qr "$OUT" "KirraNVRAgent-BuildKit-$VER")
unzip -l "$OUT"
sha256sum "$OUT" | tee "$OUT.sha256.txt"
ls -l "$OUT"

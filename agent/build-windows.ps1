# Build KirraNVRAgent.exe on Windows (Rasel builds/uploads releases).
# Requires Python 3.11+; ffmpeg on PATH at runtime for DirectShow capture
# (or bundle opencv-python by uncommenting it in requirements.txt).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
python -m pip install --upgrade pyinstaller
# Optional: python -m pip install opencv-python pystray pillow
python -m PyInstaller --noconfirm kirranvr-agent.spec
Write-Host "Built dist\KirraNVRAgent.exe"
Write-Host "Optional MSI (WiX v4): wix build installer\KirraNVRAgent.wxs -o dist\KirraNVRAgent.msi"

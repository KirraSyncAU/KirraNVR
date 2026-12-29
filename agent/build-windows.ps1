# KirraNVR Desktop Agent - build moved to windows-installer (BuildKit).
# Double-click Build-All.cmd (kit root) or windows-installer\Build-KirraNVRAgent.cmd.
# Dependencies auto-install via winget; outputs EXE + MSI with SHA256.
$ErrorActionPreference = "Stop"
& "$PSScriptRoot\windows-installer\build-windows.ps1" @args
exit $LASTEXITCODE

@echo off
rem KirraNVRAgent BuildKit 0.3.3 - build Desktop Agent EXE + MSI in one go.
rem Standalone kit: Build-All.cmd + README-BUILD-KIT.md sit beside agent\
rem (in the repo this file lives in agent\ - the kit root copy is the
rem one to double-click after unzipping).
rem Dependencies auto-install via winget (Python 3.12, Inno Setup 6,
rem .NET SDK 8, WiX 5.0.2 pinned, FFmpeg). Normal (non-admin) window.
rem No token or password is in this script - never add one.
setlocal
cd /d "%~dp0"
set KIRRA_NO_PAUSE=1
echo ============================================================
echo  KirraNVRAgent BuildKit 0.3.3 - Desktop Agent EXE + MSI
echo  Dependencies install automatically via winget if missing.
echo ============================================================
if exist "%~dp0agent\windows-installer\Build-KirraNVRAgent.cmd" (
  set "BUILDCMD=%~dp0agent\windows-installer\Build-KirraNVRAgent.cmd"
  set "OUTDIR=%~dp0agent\windows-installer\Output"
) else if exist "%~dp0windows-installer\Build-KirraNVRAgent.cmd" (
  set "BUILDCMD=%~dp0windows-installer\Build-KirraNVRAgent.cmd"
  set "OUTDIR=%~dp0windows-installer\Output"
) else (
  echo BUILD FAILED: windows-installer\Build-KirraNVRAgent.cmd missing - unzip the FULL kit.
  pause
  exit /b 1
)
echo.
echo Building KirraNVR Desktop Agent 0.3.3 ...
call "%BUILDCMD%"
if errorlevel 1 (
  echo BUILD FAILED - read message above, fix that one thing, run Build-All again.
  pause
  exit /b 1
)
echo.
echo ============================================================
echo  BUILD ALL OK - 2 installers:
echo    %OUTDIR%\KirraNVRAgent-Setup-0.3.3.exe
echo    %OUTDIR%\KirraNVRAgent-0.3.3.msi
echo  SmartScreen may warn (unsigned): More info -^> Run anyway,
echo  only for this trusted build you just made.
echo  Next: install, keep both post-install ticks, Configure +
echo  confirm your webcam, check the tray icon (click ^ arrow).
echo ============================================================
pause
exit /b 0

# KirraNVR Desktop Agent tray icon - native Windows, no extra deps.
# Menu: Status / Open KirraNVR / Configure (browser page) /
#       Pause-Resume camera / Logs / Update check / About / Restart agent /
#       Uninstall / Exit tray.
# Auto-start at logon (HKLM Run + common Startup shortcut, set by
# installer; checked by default after install). Agent itself runs as
# scheduled task "KirraNVR Agent" - exiting tray does not stop it.
# Pause writes the pause file: capture stops instantly (privacy) and
# KirraNVR drops the last frame. Token is never read or shown here.
param(
  [string]$InstallDir = "",
  [string]$DataDir = "$env:ProgramData\KirraNVRAgent",
  [string]$Config = ""
)
# Same proven pattern as KirraBackup/KirraWatch tray (works for Rasel):
# ASCII-only script (Windows PowerShell 5.1 misreads UTF-8 without BOM),
# icon beside this script (never an assumed Program Files path),
# periodic re-assert, single-instance mutex, log in ProgramData.
if (-not $InstallDir) { $InstallDir = Split-Path $PSCommandPath -Parent }
New-Item -ItemType Directory -Force $DataDir | Out-Null
$logFile = Join-Path $DataDir "kirranvr-agent-tray.log"
trap { "$(Get-Date -Format o) $_" | Add-Content $logFile; continue }
$script:mutex = New-Object System.Threading.Mutex($false, "KirraNVRAgentTray")
if (-not $script:mutex.WaitOne(0)) {
  "$(Get-Date -Format o) tray already running, second launch exits user=$env:USERNAME" | Add-Content $logFile
  exit 0
}
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
if (-not $Config) { $Config = Join-Path $DataDir "kirranvr-agent.json" }
$exe = Join-Path $InstallDir "KirraNVRAgent.exe"
$pauseFile = Join-Path $DataDir "kirranvr-agent-paused.json"
$statusFile = Join-Path $DataDir "kirranvr-agent-status.json"
$iconPath = Join-Path $InstallDir "kirranvr.ico"
function Get-Server {
  try { $c = Get-Content $Config -Raw | ConvertFrom-Json; if ($c.server) { return $c.server } } catch {}
  return ""
}
function Test-Paused { return (Test-Path $pauseFile) }
function Get-KirraIcon {
  try {
    if (Test-Path $iconPath) { return New-Object System.Drawing.Icon($iconPath) }
  } catch {
    "$(Get-Date -Format o) icon load failed $iconPath : $_" | Add-Content $logFile
  }
  return [System.Drawing.SystemIcons]::Shield
}
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Icon = Get-KirraIcon
$notify.Text = "KirraNVR Agent"
$notify.Visible = $true
function Show-Msg($title, $text) {
  $notify.BalloonTipTitle = $title; $notify.BalloonTipText = $text
  $notify.ShowBalloonTip(6000)
}
function Get-Status {
  $state = "stopped"; $camera = ""; $host2 = ""
  try {
    $s = Get-Content $statusFile -Raw | ConvertFrom-Json
    if ($s.state) { $state = $s.state }
    $camera = $s.camera; $host2 = $s.server_host
  } catch {}
  if (Test-Paused) { $state = "paused (privacy - NOT streaming)" }
  $server = Get-Server
  if (-not $server) { return "Not configured yet. Use Configure (browser page), paste the KirraNVR address + token, and confirm your camera. Nothing streams until then." }
  try { $r = Invoke-WebRequest -Uri $server -UseBasicParsing -TimeoutSec 5
        return "Camera $state$(if ($camera) { " ($camera)" }). KirraNVR $host2 answering (HTTP $($r.StatusCode))." }
  catch { return "Camera $state. KirraNVR $server not answering: $($_.Exception.Message)" }
}
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$add = { param($label, $action) $i = $menu.Items.Add($label); $i.Add_Click($action); return $i }
& $add "Status" { Show-Msg "KirraNVR Agent status" (Get-Status) } | Out-Null
& $add "Open KirraNVR" {
  $server = Get-Server
  if ($server) { Start-Process $server }
  else { Show-Msg "KirraNVR Agent" "Not configured yet - use Configure (browser page) first." }
} | Out-Null
& $add "Configure (browser page)" {
  Start-Process $exe -WindowStyle Hidden -ArgumentList "--configure --config `"$Config`""
} | Out-Null
$pauseItem = & $add "Pause camera (privacy)" {
  if (Test-Paused) {
    Remove-Item $pauseFile -Force -ErrorAction SilentlyContinue
    Show-Msg "KirraNVR Agent" "Camera resumed - agent may stream again if configured and confirmed."
  } else {
    @{paused=$true; at=(Get-Date).ToString("o")} | ConvertTo-Json | Set-Content $pauseFile
    Show-Msg "KirraNVR Agent" "Camera paused - NOT streaming. KirraNVR drops the last frame."
  }
  $pauseItem.Text = if (Test-Paused) { "Resume camera" } else { "Pause camera (privacy)" }
}
if (Test-Paused) { $pauseItem.Text = "Resume camera" }
& $add "Logs" {
  if (Test-Path $logFile) { Start-Process notepad $logFile }
  else { Start-Process explorer.exe $DataDir }
} | Out-Null
& $add "Update check" {
  $v = try { & $exe --version } catch { "unknown" }
  Show-Msg "KirraNVR Agent update" "Installed: $v. Check GitHub KirraSyncAU/KirraNVR releases; run newer Setup to upgrade - config/token are kept."
  Start-Process "https://github.com/KirraSyncAU/KirraNVR/releases"
} | Out-Null
& $add "About KirraNVR Agent" {
  $v = try { & $exe --version } catch { "KirraNVR Desktop Agent" }
  Show-Msg "About" "$v - KirraSyncAU. Concept/project management: Rasel Mahmud (founder). Developers: Ashi + Arizrah. github.com/KirraSyncAU/KirraNVR - MIT - KirraSyncAU@gmail.com"
  Start-Process "https://github.com/KirraSyncAU/KirraNVR"
} | Out-Null
& $add "Restart agent" {
  Start-Process powershell -Verb RunAs -WindowStyle Hidden -ArgumentList "-NoProfile -WindowStyle Hidden -Command schtasks.exe /End /TN 'KirraNVR Agent'; schtasks.exe /Run /TN 'KirraNVR Agent'"
  Show-Msg "KirraNVR Agent" "Restart requested (admin prompt)."
} | Out-Null
& $add "Uninstall KirraNVR Agent" {
  Start-Process "appwiz.cpl"
  Show-Msg "KirraNVR Agent" "Choose KirraNVR Agent in Programs and Features to uninstall. Config is kept unless you choose delete-data."
} | Out-Null
& $add "Exit tray (agent keeps running)" {
  $notify.Visible = $false; $notify.Dispose()
  try { $script:mutex.ReleaseMutex() } catch {}
  [System.Windows.Forms.Application]::Exit()
} | Out-Null
$notify.ContextMenuStrip = $menu
$notify.Add_DoubleClick({
  $server = Get-Server
  if ($server) { Start-Process $server }
})
"$(Get-Date -Format o) tray started pid=$PID user=$env:USERNAME script=$PSCommandPath icon=$iconPath" | Add-Content $logFile
Show-Msg "KirraNVR Agent" "Tray icon running. If hidden, click the ^ arrow near the clock and drag KirraNVR Agent out."
# Re-assert like KirraBackup timer: if tray started before Explorer/taskbar
# was ready at logon (or Explorer restarted), icon is re-added within 15s.
$timer = New-Object System.Windows.Forms.Timer; $timer.Interval = 15000
$timer.Add_Tick({
  try {
    $notify.Icon = Get-KirraIcon; $notify.Visible = $true
    $notify.Text = if (Test-Paused) { "KirraNVR Agent - PAUSED" } else { "KirraNVR Agent" }
  } catch {}
})
$timer.Start()
[System.Windows.Forms.Application]::Run()

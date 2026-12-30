; KirraNVR Desktop Agent - Inno Setup script (EXE installer)
; Build: ISCC.exe KirraNVRAgent.iss   (after PyInstaller, dist\*.exe)
; Silent: KirraNVRAgent-Setup-0.3.5.exe /VERYSILENT /SERVER=https://nas:8448 /TOKEN=<token>
; Outbound only to KirraNVR (LAN/Tailscale) - no inbound firewall rule,
; no port forwarding. Camera streams only after desktop confirmation.
#define MyAppName "KirraNVR Agent"
#define MyAppVersion "0.3.5"
#define MyAppPublisher "KirraSync AU"

[Setup]
AppId={{8B1D266F-983F-5503-AF02-E1E77F9E3B81}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL=https://github.com/KirraSyncAU/KirraNVR
DefaultDirName={autopf}\KirraNVRAgent
DefaultGroupName=KirraNVR
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=Output
OutputBaseFilename=KirraNVRAgent-Setup-{#MyAppVersion}
SetupIconFile=kirranvr.ico
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\KirraNVRAgent.exe
; Code signing: uncomment + set SignTool in Inno IDE / ISCC /S"signtool=..."
; SignTool=signtool

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "dist\KirraNVRAgent.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\ffmpeg.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "kirranvr.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "KirraNVRAgentTray.ps1"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
; Config/token/state/pause/logs in ProgramData, writable by standard
; users (Program Files is read-only for them).
Name: "{commonappdata}\KirraNVRAgent"; Permissions: users-modify

[Icons]
Name: "{group}\KirraNVR Agent Configure"; Filename: "{app}\KirraNVRAgent.exe"; Parameters: "--configure --config ""{commonappdata}\KirraNVRAgent\kirranvr-agent.json"""; IconFilename: "{app}\kirranvr.ico"
Name: "{group}\KirraNVR Agent Status"; Filename: "{app}\KirraNVRAgent.exe"; Parameters: "--status --config ""{commonappdata}\KirraNVRAgent\kirranvr-agent.json"""
Name: "{group}\KirraNVR Agent Tray"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\KirraNVRAgentTray.ps1"""; IconFilename: "{app}\kirranvr.ico"
Name: "{group}\Uninstall KirraNVR Agent"; Filename: "{uninstallexe}"
; Visible autostart for every user at logon (plus HKLM Run below)
Name: "{commonstartup}\KirraNVR Agent Tray"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\KirraNVRAgentTray.ps1"""; IconFilename: "{app}\kirranvr.ico"

[Registry]
; Tray auto-start at logon (all users, per-machine install); removed on uninstall.
; HKCU was wrong here: admin installer wrote the admin's hive, tray never showed.
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "KirraNVRAgentTray"; ValueData: "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\KirraNVRAgentTray.ps1"""; Flags: uninsdeletevalue

[Run]
; Save wizard/silent server+token to ProgramData config (camera still
; needs Configure + confirm on this desktop before anything streams)
Filename: "{app}\KirraNVRAgent.exe"; Parameters: "--configure --server ""{code:GetServer}"" --token ""{code:GetToken}"" --config ""{commonappdata}\KirraNVRAgent\kirranvr-agent.json"""; Flags: runhidden waituntilterminated; Check: HasServerToken
; Logon task (interactive user session - webcam needs it, not SYSTEM).
; Only streams if configured + confirmed + enabled in KirraNVR.
Filename: "{app}\KirraNVRAgent.exe"; Parameters: "--install-task --config ""{commonappdata}\KirraNVRAgent\kirranvr-agent.json"""; Flags: runhidden waituntilterminated runasoriginaluser
; Fresh install, no params: open Configure after install (ticked by default)
Filename: "{app}\KirraNVRAgent.exe"; Parameters: "--configure --config ""{commonappdata}\KirraNVRAgent\kirranvr-agent.json"""; Description: "Configure KirraNVR Agent (browser page 127.0.0.1:8771, pair/collect token + confirm camera)"; Flags: postinstall nowait skipifsilent; Check: NoServerToken
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\KirraNVRAgentTray.ps1"""; Description: "Start KirraNVR Agent tray icon"; Flags: postinstall nowait skipifsilent runasoriginaluser
; Silent upgrade: restart tray + agent task (config/token preserved)
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\KirraNVRAgentTray.ps1"""; Flags: nowait runhidden; Check: IsSilentUpgrade
Filename: "schtasks.exe"; Parameters: "/Run /TN ""KirraNVR Agent"""; Flags: nowait runhidden; Check: IsSilentUpgrade

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/End /TN ""KirraNVR Agent"""; Flags: runhidden; RunOnceId: "StopTask"
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""KirraNVR Agent"" /F"; Flags: runhidden; RunOnceId: "DeleteTask"

; Config/token/state are NOT deleted automatically: uninstall asks
; (optional data delete, default keep). Silent uninstall keeps data
; unless /DELETEDATA=1.
[UninstallDelete]
Type: files; Name: "{commonappdata}\KirraNVRAgent\kirranvr-agent.json"; Check: DeleteData
Type: files; Name: "{commonappdata}\KirraNVRAgent\kirranvr-agent-paused.json"; Check: DeleteData
Type: files; Name: "{commonappdata}\KirraNVRAgent\kirranvr-agent-status.json"; Check: DeleteData
Type: files; Name: "{commonappdata}\KirraNVRAgent\kirranvr-agent-tray.log"; Check: DeleteData

[Code]
var ServerPage: TInputQueryWizardPage;
function ParamValue(Name: String): String;
var I: Integer; P: String;
begin
  Result := '';
  for I := 1 to ParamCount do begin
    P := ParamStr(I);
    if Pos('/' + Name + '=', UpperCase(P)) = 1 then
      Result := Copy(P, Length(Name) + 3, MaxInt);
  end;
end;
procedure InitializeWizardUpgrade; forward;
procedure InitializeWizard;
begin
  InitializeWizardUpgrade;
  ServerPage := CreateInputQueryPage(wpSelectDir, 'KirraNVR connection',
    'Where is your KirraNVR?',
    'KirraNVR address and agent token from KirraNVR -> Sources -> Desktop Agents -> Create token (shown once). Leave blank to configure later. The camera only streams after you confirm it on this desktop.');
  ServerPage.Add('KirraNVR address (e.g. https://nas:8448):', False);
  ServerPage.Add('Agent token:', True);
  ServerPage.Values[0] := ParamValue('SERVER');
  ServerPage.Values[1] := ParamValue('TOKEN');
end;
function GetServer(Param: String): String; begin Result := ServerPage.Values[0]; end;
function GetToken(Param: String): String; begin Result := ServerPage.Values[1]; end;
function HasServerToken: Boolean; begin Result := (GetServer('') <> '') and (GetToken('') <> ''); end;
function ConfigExists: Boolean;
begin
  Result := FileExists(ExpandConstant('{commonappdata}\KirraNVRAgent\kirranvr-agent.json'));
end;
{ Upgrade with existing config/token: do not re-open setup, keep settings. }
function IsSilentUpgrade: Boolean; begin Result := WizardSilent and ConfigExists; end;
function NoServerToken: Boolean; begin Result := (not HasServerToken) and (not ConfigExists); end;
var DeleteDataAsked: Boolean; DeleteDataAnswer: Boolean;
function DeleteData: Boolean;
begin
  { [UninstallDelete] Check is also evaluated during Setup, where
    UninstallSilent raises "Cannot call UninstallSilent during Setup".
    Guard with IsUninstaller; during Setup/upgrade always keep data. }
  if not IsUninstaller then Result := False
  else if DeleteDataAsked then Result := DeleteDataAnswer
  else begin
    DeleteDataAsked := True;
    if ParamValue('DELETEDATA') = '1' then DeleteDataAnswer := True
    else if UninstallSilent then DeleteDataAnswer := False
    else DeleteDataAnswer := MsgBox('Delete KirraNVR Agent settings/data as well?' + #13#10 +
      'Yes = complete removal. No = keep settings for a clean reinstall/upgrade.',
      mbConfirmation, MB_YESNO) = IDYES;
    Result := DeleteDataAnswer;
  end;
end;
function PrepareToInstall(var NeedsRestart: Boolean): String;
var ResultCode: Integer;
begin
  { Upgrade in place: stop running agent/tray so files can be replaced.
    Config/token/data in ProgramData are untouched and preserved. }
  Exec('schtasks.exe', '/End /TN "KirraNVR Agent"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('powershell.exe', '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process -Filter \"Name=''powershell.exe''\" | Where-Object { $_.CommandLine -like ''*KirraNVRAgentTray.ps1*'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/IM KirraNVRAgent.exe /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

{ --- Upgrade detection (stable AppId above; never change it) --- }
var InstalledVersion: String; InstalledUninstaller: String;
    UpgradePage: TInputOptionWizardPage;
function VersionPart(V: String; Idx: Integer): Integer;
var I, Start, Count: Integer; S: String;
begin
  Start := 1; Count := 0; S := '';
  for I := 1 to Length(V) + 1 do begin
    if (I > Length(V)) or (V[I] = '.') then begin
      if Count = Idx then S := Copy(V, Start, I - Start);
      Inc(Count); Start := I + 1;
    end;
  end;
  Result := StrToIntDef(S, 0);
end;
function CompareVersion(A, B: String): Integer;
var I, X, Y: Integer;
begin
  Result := 0;
  for I := 0 to 3 do begin
    X := VersionPart(A, I); Y := VersionPart(B, I);
    if X <> Y then begin if X > Y then Result := 1 else Result := -1; Exit; end;
  end;
end;
function DetectInstalled: Boolean;
var Key: String;
begin
  (* Inno uninstall key is AppId + '_is1' under HKLM (per-machine) or HKCU.
     NOTE: never put a brace inside a brace comment - Inno Pascal Script
     ends the comment at the first closing brace, leaving '_is1' as code
     (Unknown identifier '_is1', BuildKit 0.3.3 compile abort). *)
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
    '{8B1D266F-983F-5503-AF02-E1E77F9E3B81}_is1';
  Result := RegQueryStringValue(HKLM, Key, 'DisplayVersion', InstalledVersion);
  if Result then RegQueryStringValue(HKLM, Key, 'UninstallString', InstalledUninstaller)
  else begin
    Result := RegQueryStringValue(HKCU, Key, 'DisplayVersion', InstalledVersion);
    if Result then RegQueryStringValue(HKCU, Key, 'UninstallString', InstalledUninstaller);
  end;
end;
function InitializeSetup: Boolean;
begin
  Result := True;
  if DetectInstalled and (CompareVersion(InstalledVersion, '{#MyAppVersion}') > 0) then begin
    if not WizardSilent then
      MsgBox('A newer KirraNVR Agent (' + InstalledVersion + ') is already installed.' + #13#10 +
        'Downgrade to {#MyAppVersion} is blocked. Your settings and token are untouched.',
        mbError, MB_OK);
    Result := False;
  end;
end;
procedure InitializeWizardUpgrade;
begin
  if InstalledVersion = '' then Exit;
  UpgradePage := CreateInputOptionPage(wpWelcome,
    'KirraNVR Agent already installed',
    'Found version ' + InstalledVersion + ' - this installer is {#MyAppVersion}.',
    'Upgrade keeps your settings, token and camera in ' +
    'C:\ProgramData\KirraNVRAgent (no re-pair needed). ' +
    'Silent upgrade: run with /VERYSILENT (defaults to Upgrade).', True, False);
  if CompareVersion(InstalledVersion, '{#MyAppVersion}') = 0 then
    UpgradePage.Add('Repair / reinstall ' + InstalledVersion + ' (keep settings and token)')
  else
    UpgradePage.Add('Upgrade ' + InstalledVersion + ' to {#MyAppVersion} (keep settings and token)');
  UpgradePage.Add('Uninstall KirraNVR Agent instead (asks keep/delete data)');
  UpgradePage.SelectedValueIndex := 0;
end;
function NextButtonClick(CurPageID: Integer): Boolean;
var ResultCode: Integer; Exe: String;
begin
  Result := True;
  if (UpgradePage <> nil) and (CurPageID = UpgradePage.ID) and
     (UpgradePage.SelectedValueIndex = 1) then begin
    Exe := RemoveQuotes(InstalledUninstaller);
    if Exe <> '' then Exec(Exe, '', '', SW_SHOW, ewWaitUntilTerminated, ResultCode);
    Result := False;
    WizardForm.Close;
  end;
end;

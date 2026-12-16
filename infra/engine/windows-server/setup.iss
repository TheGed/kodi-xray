; Kodi X-Ray Server setup for Windows (Inno Setup 6).
; Built by infra/engine/build-windows-setup.ps1:
;   ISCC /DAppVersion=<n> /DEngineDir=<xray-engine folder> /DManagerExe=<XRayServer.exe path> /O<out> setup.iss
#ifndef AppVersion
  #define AppVersion "0"
#endif
#ifndef EngineDir
  #define EngineDir "..\..\..\build-windows\dist\xray-engine"
#endif
#ifndef ManagerExe
  #error ManagerExe must point to the native X-Ray Server manager.
#endif
#define AppName "Kodi X-Ray Server"

[Setup]
AppId={{5B7E0C4A-8F21-4D3B-9A6E-2C1F0D9E7A41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Kodi X-Ray
AppPublisherURL=https://github.com/TheGed/kodi-xray
AppSupportURL=https://github.com/TheGed/kodi-xray/blob/main/docs/troubleshooting.md
DefaultDirName={autopf}\{#AppName}
DisableDirPage=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=KodiXRayServerSetup
SetupIconFile=xray.ico
UninstallDisplayIcon={app}\xray.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
CloseApplications=no
SetupMutex=KodiXRayServerSetup
AppMutex=Global\KodiXRayManager

[Files]
Source: "server.ps1"; DestDir: "{code:PayloadDir}"; Flags: ignoreversion
Source: "{#EngineDir}\*"; DestDir: "{code:PayloadDir}\xray-engine"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#ManagerExe}"; DestDir: "{code:PayloadDir}"; DestName: "XRayServer.exe"; Flags: ignoreversion
Source: "xray.ico"; DestDir: "{app}"; Flags: ignoreversion

[UninstallDelete]
; Updates move staged files into place after Inno has logged the staging paths.
Type: filesandordirs; Name: "{app}\xray-engine"
Type: files; Name: "{app}\server.ps1"
Type: files; Name: "{app}\XRayServer.exe"
Type: files; Name: "{group}\{#AppName}.lnk"
Type: dirifempty; Name: "{group}"

[Run]
Filename: "{app}\XRayServer.exe"; Description: "Open Kodi X-Ray Server"; Flags: postinstall nowait skipifsilent; Check: ServerInstalled

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\server.ps1"" remove -Quiet"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveServer"

[Code]
const
  UninstallKey = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{5B7E0C4A-8F21-4D3B-9A6E-2C1F0D9E7A41}_is1';

var
  ServerFailed, Extracted, Upgrading: Boolean;
  Stage, PreviousVersion: String;

function PayloadDir(Param: String): String;
begin
  if Upgrading then Result := Stage else Result := ExpandConstant('{app}');
end;

function ServerInstalled: Boolean;
begin
  Result := not ServerFailed;
end;

function GetCustomSetupExitCode: Integer;
begin
  if ServerFailed then Result := 1 else Result := 0;
end;

function RunScript(Script, Args: String; var Output: TExecOutput): Boolean;
var
  Code: Integer;
begin
  Result := ExecAndCaptureOutput(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + Script + '" ' + Args +
    ' -Quiet -InstallDir "' + ExpandConstant('{app}') + '"', '',
    SW_HIDE, ewWaitUntilTerminated, Code, Output) and (Code = 0);
end;

function FailureReason(Output: TExecOutput): String;
var
  I, Prefix: Integer;
begin
  Result := 'See ' + ExpandConstant('{commonappdata}\{#AppName}\control.log') + ' and server.log next to it.';
  for I := 0 to GetArrayLength(Output.StdOut) - 1 do
  begin
    Prefix := Pos('Failed: ', Output.StdOut[I]);
    if Prefix > 0 then Result := Trim(Copy(Output.StdOut[I], Prefix + 8, MaxInt));
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Output: TExecOutput;
begin
  Result := '';
  if not Extracted then
  begin
    ExtractTemporaryFile('server.ps1');
    Extracted := True;
  end;
  // Check permissions before moving any installed program or stopping the task.
  Upgrading := FileExists(ExpandConstant('{app}\xray-engine\xray-engine.exe'));
  if not RunScript(ExpandConstant('{tmp}\server.ps1'), 'preflight', Output) then
  begin
    Result := FailureReason(Output);
    exit;
  end;
  if Upgrading then
  begin
    Stage := ExpandConstant('{app}\update-') + ExtractFileName(ExpandConstant('{tmp}'));
    if DirExists(Stage) or not RegQueryStringValue(HKLM64, UninstallKey, 'DisplayVersion', PreviousVersion) then
      Result := 'Could not prepare the server update.';
  end;
end;

procedure UpdateShortcuts;
var
  Group, App, OldLink: String;
  OldLinks: TArrayOfString;
  I: Integer;
begin
  Group := ExpandConstant('{group}');
  App := ExpandConstant('{app}');
  // Publish the single entry before retiring old commands. Never leave a
  // working installation without a launch target on a failed upgrade.
  if not FileExists(App + '\XRayServer.exe') then
    RaiseException('Kodi X-Ray Server is missing. Run Setup again.');
  if not ForceDirectories(Group) then
    RaiseException('Could not open the Start menu folder.');
  CreateShellLink(Group + '\{#AppName}.lnk', '{#AppName}', App + '\XRayServer.exe', '', App,
    App + '\xray.ico', 0, SW_SHOWNORMAL);
  if not FileExists(Group + '\{#AppName}.lnk') then
    RaiseException('Could not create the Kodi X-Ray Server shortcut.');
  OldLinks := [
    'Address and Token', 'Kodi X-Ray Server Address and Token', 'Start Server', 'Stop Server',
    'Server Log', 'Kodi X-Ray Server Address', 'Start Kodi X-Ray Server', 'Stop Kodi X-Ray Server',
    'Reset Kodi X-Ray Server Password', 'Check for Kodi X-Ray Server Updates', 'Kodi X-Ray Server Log',
    'Uninstall Kodi X-Ray Server'];
  for I := 0 to GetArrayLength(OldLinks) - 1 do
  begin
    OldLink := Group + '\' + OldLinks[I] + '.lnk';
    if FileExists(OldLink) and not DeleteFile(OldLink) then
      RaiseException('Could not remove the old Start menu shortcut: ' + OldLinks[I] + '. Run Setup again.');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Action: String;
  Output: TExecOutput;
begin
  if CurStep <> ssPostInstall then exit;
  if Upgrading then Action := 'upgrade' else Action := 'setup';
  WizardForm.StatusLabel.Caption := 'Preparing Kodi X-Ray Server...';
  ServerFailed := True;
  try
    ServerFailed := not RunScript(PayloadDir('') + '\server.ps1', Action, Output);
  finally
    if Upgrading then
    begin
      if ServerFailed and not RegWriteStringValue(HKLM64, UninstallKey, 'DisplayVersion', PreviousVersion) then
        Log('Could not restore the previous server version in the registry.');
      DelTree(Stage, True, True, True);
    end;
  end;
  if ServerFailed then
    SuppressibleMsgBox('Kodi X-Ray Server could not be installed.' + #13#10#13#10 + FailureReason(Output),
      mbError, MB_OK, IDOK)
  else
  begin
    UpdateShortcuts;
    DeleteFile(ExpandConstant('{app}\install.ps1'));
    DeleteFile(ExpandConstant('{app}\uninstall.ps1'));
    DeleteFile(ExpandConstant('{app}\Install X-Ray Server.cmd'));
    DeleteFile(ExpandConstant('{app}\Uninstall X-Ray Server.cmd'));
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and ServerFailed then
    WizardForm.FinishedLabel.Caption := 'Kodi X-Ray Server could not be installed. ' +
      'Run Setup again once the problem is fixed.';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: String;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  Data := ExpandConstant('{commonappdata}\{#AppName}');
  if DirExists(Data) and (SuppressibleMsgBox('Also delete the saved data (cast photos, database and keys in ' +
      Data + ')?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES) then
    DelTree(Data, True, True, True);
end;

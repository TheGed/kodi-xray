; Kodi X-Ray Server setup for Windows (Inno Setup 6).
; Built by infra/engine/build-windows-setup.ps1:
;   ISCC /DAppVersion=<n> /DEngineDir=<xray-engine folder> /O<out> setup.iss
#ifndef AppVersion
  #define AppVersion "0"
#endif
#ifndef EngineDir
  #define EngineDir "..\..\..\build-windows\dist\xray-engine"
#endif
#define AppName "Kodi X-Ray Server"
#define PS '-NoProfile -ExecutionPolicy Bypass -File ""{app}\server.ps1""'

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

[Files]
Source: "server.ps1"; DestDir: "{code:PayloadDir}"; Flags: ignoreversion
Source: "{#EngineDir}\*"; DestDir: "{code:PayloadDir}\xray-engine"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "xray.ico"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; Left by the earlier zip package, or by an engine version with other files.
Type: files; Name: "{app}\install.ps1"
Type: files; Name: "{app}\uninstall.ps1"
Type: files; Name: "{app}\Install X-Ray Server.cmd"
Type: files; Name: "{app}\Uninstall X-Ray Server.cmd"
; Shortcut names before they all said "Kodi X-Ray" (Windows search finds them by name).
Type: files; Name: "{group}\Address and Token.lnk"
Type: files; Name: "{group}\Kodi X-Ray Server Address and Token.lnk"
Type: files; Name: "{group}\Start Server.lnk"
Type: files; Name: "{group}\Stop Server.lnk"
Type: files; Name: "{group}\Server Log.lnk"

[UninstallDelete]
; Updates move staged files into place after Inno has logged the staging paths.
Type: filesandordirs; Name: "{app}\xray-engine"
Type: files; Name: "{app}\server.ps1"

[Icons]
Name: "{group}\Kodi X-Ray Server Address"; Filename: "powershell.exe"; Parameters: "{#PS} info"; IconFilename: "{app}\xray.ico"; Comment: "What to enter in Kodi"
Name: "{group}\Start Kodi X-Ray Server"; Filename: "powershell.exe"; Parameters: "{#PS} start"; IconFilename: "{app}\xray.ico"; Comment: "Start the server and start it with Windows"
Name: "{group}\Stop Kodi X-Ray Server"; Filename: "powershell.exe"; Parameters: "{#PS} stop"; IconFilename: "{app}\xray.ico"; Comment: "Stop the server until you start it again"
Name: "{group}\Reset Kodi X-Ray Server Password"; Filename: "powershell.exe"; Parameters: "-NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File ""{app}\server.ps1"" reset-password"; IconFilename: "{app}\xray.ico"; Comment: "Choose a new Server Setup password with Windows administrator approval"
Name: "{group}\Check for Kodi X-Ray Server Updates"; Filename: "powershell.exe"; Parameters: "{#PS} update"; IconFilename: "{app}\xray.ico"; Comment: "Download and install a new version, keeping your keys and data"
Name: "{group}\Kodi X-Ray Server Log"; Filename: "notepad.exe"; Parameters: """{commonappdata}\{#AppName}\server.log"""; Comment: "What the server did"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"

[Run]
Filename: "powershell.exe"; Parameters: "{#PS} info"; Description: "Show the server address for Kodi"; Flags: postinstall nowait skipifsilent; Check: ServerStarted

[UninstallRun]
Filename: "powershell.exe"; Parameters: "{#PS} remove -Quiet"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveServer"

[Code]
const
  EM_SETCUEBANNER = $1501;
  UninstallKey = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{5B7E0C4A-8F21-4D3B-9A6E-2C1F0D9E7A41}_is1';

function SendTextMessage(Wnd: HWND; Msg: Cardinal; WParam: Longint; LParam: String): Longint;
  external 'SendMessageW@user32.dll stdcall';

var
  KeyPage, PasswordPage: TInputQueryWizardPage;
  NeedPassword: Boolean;
  HasSavedKey: Boolean;
  ServerFailed, Extracted, Upgrading: Boolean;
  Stage, PreviousVersion, InputDir: String;

function PayloadDir(Param: String): String;
begin
  if Upgrading then Result := Stage else Result := ExpandConstant('{app}');
end;

function ServerStarted: Boolean;
begin
  Result := not ServerFailed;
end;

// A server that didn't start makes Setup end with an error code (1), not success.
function GetCustomSetupExitCode: Integer;
begin
  if ServerFailed then
    Result := 1
  else
    Result := 0;
end;

function EnvFile: String;
begin
  Result := ExpandConstant('{commonappdata}\{#AppName}\server.env');
end;

function SavedKeyExists: Boolean;
var
  Lines: TArrayOfString;
  I: Integer;
begin
  if FileExists(ExpandConstant('{commonappdata}\{#AppName}\private\tmdb.key')) then
  begin
    // A private value, including an explicit empty value, takes precedence.
    Result := True;
    exit;
  end;
  Result := False;
  if not LoadStringsFromFile(EnvFile, Lines) then
    Log('No saved keys read from ' + EnvFile)
  else
    for I := 0 to GetArrayLength(Lines) - 1 do
      if (Pos('XRAY_TMDB_TOKEN=', Lines[I]) = 1) and (Length(Trim(Lines[I])) > Length('XRAY_TMDB_TOKEN=')) then
        Result := True;
  Log('Saved TMDb key found: ' + IntToStr(Ord(Result)));
end;

procedure InitializeWizard;
begin
  NeedPassword := not FileExists(ExpandConstant('{commonappdata}\{#AppName}\private\server-admin.json'));
  PasswordPage := CreateInputQueryPage(wpWelcome, 'Server password', 'Who can connect to this server?',
    'Choose a password for Server Setup. Use it to approve your Kodi devices. You only need to do this once.');
  PasswordPage.Add('Server password:', True);
  PasswordPage.Add('Confirm password:', True);
  HasSavedKey := SavedKeyExists;
  KeyPage := CreateInputQueryPage(PasswordPage.ID, 'TMDb key (optional)', 'Where X-Ray gets cast lists and photos',
    'You can also enter your key later in Server Setup. Get a free key at ' +
    'https://www.themoviedb.org/settings/api (the API key or the read access token).');
  KeyPage.Add('TMDb key:', True);
  if HasSavedKey then
    // Grey text in the empty box (Windows' cue banner; wParam 1 keeps it while the box has focus).
    SendTextMessage(KeyPage.Edits[0].Handle, EM_SETCUEBANNER, 1, 'A key is saved: leave empty to keep it');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := ((PageID = PasswordPage.ID) and not NeedPassword) or
            ((PageID = KeyPage.ID) and HasSavedKey);
end;

function PasswordError: String;
begin
  Result := '';
  if NeedPassword then
    if (Trim(PasswordPage.Values[0]) = '') or (PasswordPage.Values[0] <> PasswordPage.Values[1]) then
      Result := 'Enter the same server password twice.'
    else if Length(UTF8Encode(PasswordPage.Values[0])) > 1024 then
      Result := 'Enter a server password of up to 1024 UTF-8 bytes.';
end;

function TmdbError: String;
var
  Key: String;
  I: Integer;
begin
  Result := '';
  Key := Trim(KeyPage.Values[0]);
  if Key = '' then exit;
  if (Length(Key) < 12) or (Length(Key) > 1024) then
    Result := 'Enter a TMDb API key or read access token, or leave it empty.'
  else
    for I := 1 to Length(Key) do
      if Pos(Key[I], 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.=-') = 0 then
        Result := 'Enter a TMDb API key or read access token, or leave it empty.';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  ErrorText: String;
begin
  ErrorText := '';
  if CurPageID = PasswordPage.ID then ErrorText := PasswordError;
  if CurPageID = KeyPage.ID then ErrorText := TmdbError;
  Result := ErrorText = '';
  if not Result then SuppressibleMsgBox(ErrorText, mbError, MB_OK, IDOK);
end;

function RunScript(Script, Args: String; var Output: TExecOutput): Boolean;
var
  Code: Integer;
begin
  Result := ExecAndCaptureOutput(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -File "' + Script + '" ' + Args +
    ' -Quiet -InstallDir "' + ExpandConstant('{app}') + '"', '',
    SW_HIDE, ewWaitUntilTerminated, Code, Output) and (Code = 0);
end;

function FailureReason(Output: TExecOutput): String;
var
  I: Integer;
begin
  Result := 'See ' + ExpandConstant('{commonappdata}\{#AppName}\control.log') + ' and server.log next to it.';
  for I := 0 to GetArrayLength(Output.StdOut) - 1 do
    if Pos('Failed: ', Output.StdOut[I]) > 0 then
      Result := Trim(Copy(Output.StdOut[I], Pos('Failed: ', Output.StdOut[I]) + 8, MaxInt));
end;

procedure DeleteInputs;
begin
  if InputDir = '' then exit;
  DeleteFile(InputDir + '\password');
  DeleteFile(InputDir + '\tmdb');
  RemoveDir(InputDir);
  InputDir := '';
end;

procedure DeinitializeSetup;
begin
  DeleteInputs;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  I: Integer;
  Output: TExecOutput;
begin
  if NeedPassword and WizardSilent then
  begin
    Result := 'This update needs a server password. Open Kodi X-Ray Server Setup without silent mode.';
    Log(Result);
    exit;
  end;
  Result := PasswordError;
  if Result = '' then Result := TmdbError;
  if Result <> '' then exit;
  if not Extracted then
  begin
    ExtractTemporaryFile('server.ps1');
    Extracted := True;
  end;
  // Never stop a running server while checking permissions or copying the new build.
  Upgrading := FileExists(ExpandConstant('{app}\xray-engine\xray-engine.exe'));
  if not RunScript(ExpandConstant('{tmp}\server.ps1'), 'preflight', Output) then
  begin
    Result := FailureReason(Output);
    exit;
  end;
  for I := 0 to GetArrayLength(Output.StdOut) - 1 do
    if Trim(Output.StdOut[I]) = 'No previous server task' then Upgrading := False;
  if Upgrading then
  begin
    Stage := ExpandConstant('{app}\update-') + ExtractFileName(ExpandConstant('{tmp}'));
    if DirExists(Stage) or not RegQueryStringValue(HKLM64, UninstallKey, 'DisplayVersion', PreviousVersion) then
    begin
      Result := 'Could not prepare the server update.';
      exit;
    end;
  end;
  if NeedPassword or (Trim(KeyPage.Values[0]) <> '') then
  begin
    DeleteInputs;
    if not RunScript(ExpandConstant('{tmp}\server.ps1'), 'prepare-input', Output) then
    begin
      Result := FailureReason(Output);
      exit;
    end;
    for I := 0 to GetArrayLength(Output.StdOut) - 1 do
      if Pos('Input directory: ', Output.StdOut[I]) = 1 then
        InputDir := Copy(Output.StdOut[I], Length('Input directory: ') + 1, MaxInt);
    if InputDir = '' then
    begin
      Result := 'Could not prepare protected setup input.';
      exit;
    end;
    if (NeedPassword and not SaveStringToFile(InputDir + '\password', UTF8Encode(PasswordPage.Values[0]), False)) or
       ((Trim(KeyPage.Values[0]) <> '') and not SaveStringToFile(InputDir + '\tmdb', Trim(KeyPage.Values[0]), False)) then
    begin
      DeleteInputs;
      Result := 'Could not save protected server setup input.';
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Action: String;
  Output: TExecOutput;
begin
  if CurStep <> ssPostInstall then exit;
  if Upgrading then Action := 'upgrade' else Action := 'setup';
  WizardForm.StatusLabel.Caption := 'Starting the X-Ray server...';
  ServerFailed := True;
  try
    if NeedPassword then Action := Action + ' -PasswordFile "' + InputDir + '\password"';
    if Trim(KeyPage.Values[0]) <> '' then Action := Action + ' -TmdbKeyFile "' + InputDir + '\tmdb"';
    ServerFailed := not RunScript(PayloadDir('') + '\server.ps1', Action, Output);
  finally
    DeleteInputs;
    PasswordPage.Values[0] := '';
    PasswordPage.Values[1] := '';
    KeyPage.Values[0] := '';
    if Upgrading then
    begin
      if ServerFailed and not RegWriteStringValue(HKLM64, UninstallKey, 'DisplayVersion', PreviousVersion) then
        Log('Could not restore the previous server version in the registry.');
      DelTree(Stage, True, True, True);
    end;
  end;
  if ServerFailed then
    SuppressibleMsgBox('The X-Ray server did not start.' + #13#10#13#10 + FailureReason(Output),
      mbError, MB_OK, IDOK);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and ServerFailed then
    WizardForm.FinishedLabel.Caption := 'The X-Ray server did not start. ' +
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

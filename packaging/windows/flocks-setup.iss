; Inno Setup 6 — install Inno Setup, then compile e.g.:
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\windows\flocks-setup.iss /DStagingRoot=C:\path\to\staging
; StagingRoot = output directory of packaging\windows\build-staging.ps1

#ifndef StagingRoot
  #define StagingRoot "dist\staging"
#endif

#ifndef AppVersion
  #define AppVersion "0.0.0-dev"
#endif

#define MyAppName "Flocks"
#define MyAppVersion AppVersion
#define MyAppPublisher "Flocks"

[Setup]
AppId={{A8C9E2F1-4B3D-5E6F-9A0B-1C2D3E4F5A6B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DisableProgramGroupPage=yes
OutputBaseFilename=FlocksSetup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ChangesEnvironment=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

; Remind the user to reopen their terminal so a fresh process picks up the
; HKCU\Environment entries (FLOCKS_INSTALL_ROOT / FLOCKS_NODE_HOME / PATH)
; written during install; cmd.exe doesn't respond to WM_SETTINGCHANGE, so
; any pre-existing shells keep stale env vars.
[Messages]
FinishedLabel=Setup has finished installing [name] on your computer.%n%nHow to start Flocks:%n- Use the desktop shortcut%n- Or open a NEW terminal in the install directory and run `flocks start`%n%nPlease open a NEW terminal window first, so the updated environment variables (PATH, FLOCKS_NODE_HOME, ...) take effect.%n%n安装已完成。启动方式：%n- 使用桌面快捷方式启动%n- 或在安装目录打开新的终端后执行 `flocks start`%n%n请重新打开终端窗口，以便新的环境变量（PATH、FLOCKS_NODE_HOME 等）生效。

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "{#StagingRoot}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "FLOCKS_INSTALL_ROOT"; ValueData: "{app}"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "FLOCKS_REPO_ROOT"; ValueData: "{app}\flocks"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Environment"; ValueType: string; ValueName: "FLOCKS_NODE_HOME"; ValueData: "{app}\tools\node"; Flags: uninsdeletevalue

; Installer-created launch shortcuts intentionally go through a tiny elevation
; helper first, then invoke the same `%USERPROFILE%\.local\bin\flocks.cmd`
; wrapper that `scripts\install.ps1` writes. This keeps the app entrypoint
; consistent while letting Windows prompt for UAC on shortcut launches.
[Icons]
Name: "{autoprograms}\{#MyAppName}\Start Flocks"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\flocks\packaging\windows\start-flocks-elevated.ps1"""; WorkingDir: "{%USERPROFILE}"
Name: "{autoprograms}\{#MyAppName}\Flocks repository"; Filename: "{app}\flocks"; WorkingDir: "{app}\flocks"
Name: "{userdesktop}\{#MyAppName}"; Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{app}\flocks\packaging\windows\start-flocks-elevated.ps1"""; WorkingDir: "{%USERPROFILE}"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\flocks\packaging\windows\bootstrap-windows.ps1"" -InstallRoot ""{app}"""; StatusMsg: "Setting up Python and JavaScript dependencies..."; Flags: runascurrentuser waituntilterminated

; Runs before [Files] are deleted: flocks stop (graceful), then taskkill fallback, PATH/env/flocks.cmd cleanup, bundled Chrome junction.
[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\flocks\packaging\windows\uninstall-flocks-user-state.ps1"" -InstallRoot ""{app}"""; RunOnceId: "FlocksUninstallCleanup"; Flags: runascurrentuser

; Explicit shortcut removal (desktop / Start menu). Targets outside {app} may not always be tracked by the default icon uninstall.
[UninstallDelete]
Type: files; Name: "{userdesktop}\{#MyAppName}.lnk"
Type: files; Name: "{autoprograms}\{#MyAppName}\Start Flocks.lnk"
Type: files; Name: "{autoprograms}\{#MyAppName}\Flocks repository.lnk"
Type: dirifempty; Name: "{autoprograms}\{#MyAppName}"
; Remove all installed code under {app}, then remove the install root directory.
Type: filesandordirs; Name: "{app}\*"
Type: dirifempty; Name: "{app}"

[Code]
{ The port this copy would be started on (flocks/cli/service_config.py build_service_config). }
function ConfiguredPort: string;
begin
  Result := GetEnv('FLOCKS_PORT');
  if Result = '' then Result := GetEnv('FLOCKS_PUBLIC_PORT');
  if Result = '' then Result := GetEnv('FLOCKS_WEBUI_PORT');
  if Result = '' then Result := GetEnv('FLOCKS_FRONTEND_PORT');
  if Result = '' then Result := GetEnv('FLOCKS_SERVER_PORT');
  if Result = '' then Result := GetEnv('FLOCKS_BACKEND_PORT');
  if Result = '' then Result := '5173';
end;

{ What follows Name in a declaration up to the next Stop, '' when Name is not in it. }
function JsonAfter(const Text, Name, Stop: string): string;
var
  At: Integer;
begin
  Result := '';
  At := Pos(Name, Text);
  if At = 0 then
    exit;
  Result := Copy(Text, At + Length(Name), Length(Text));
  At := Pos(Stop, Result);
  if At > 0 then
    Result := Copy(Result, 1, At - 1);
  Result := Trim(Result);
end;

{ A managed install on this machine (its own service manager runs it) declares itself under HKLM,
  see flocks/updater/deploy.py. Installed beside it on the same port, or on its data directory, this
  copy would take its port. A declaration whose program is gone counts for nothing. }
function ManagedInstallHere: string;
var
  Declaration: string;
  Command: string;
  Marker: string;
  Text: AnsiString;
begin
  Result := '';
  if IsWin64 then
    if RegQueryStringValue(HKLM64, 'SOFTWARE\Flocks\ManagedInstall', 'Declaration', Declaration) then
    begin
      Command := JsonAfter(JsonAfter(Declaration, '"command":', ']'), '"', '"');
      StringChangeEx(Command, '\\', '\', True);
      StringChangeEx(Declaration, #13, '', True);
      StringChangeEx(Declaration, #10, ',', True);
      StringChangeEx(Declaration, '}', ',', True);
      if (Command <> '') and FileExists(Command) and (JsonAfter(Declaration, '"port":', ',') = ConfiguredPort) then
      begin
        Result := ExtractFileDir(ExtractFileDir(Command));
        exit;
      end;
    end;
  Marker := GetEnv('FLOCKS_ROOT');
  if Marker = '' then
    Marker := GetEnv('USERPROFILE') + '\.flocks';
  Marker := Marker + '\config\deployment.json';
  if LoadStringFromFile(Marker, Text) then
    if Pos('"managed"', String(Text)) > 0 then
      Result := Marker;
end;

function InitializeSetup: Boolean;
var
  Found: string;
begin
  Result := True;
  if GetEnv('FLOCKS_ALLOW_BESIDE_MANAGED') = '1' then
    exit;
  Found := ManagedInstallHere;
  if Found = '' then
    exit;
  Result := False;
  SuppressibleMsgBox(
    '这台电脑已经装了 Flocks 企业版（' + Found + '），没有安装开源版：两份会抢同一个端口。' + #13#10 +
    '企业版打不开时，打开新的终端运行 flocks doctor，或者重新运行一次企业版安装包（同一个版本也行）。' + #13#10 +
    '企业版已经卸载、上面显示的是 deployment.json 的，把那个文件改个名再安装。' + #13#10 + #13#10 +
    'A managed Flocks install is already on this computer (' + Found + '), so nothing was installed: both would use the same port.' + #13#10 +
    'If it does not open, run flocks doctor in a new terminal, or run its installer again (the same version will do).' + #13#10 +
    'If it has been uninstalled and a deployment.json is shown above, rename that file and retry.',
    mbCriticalError,
    MB_OK,
    IDOK
  );
end;

procedure RemoveExistingFlocksRepoDir;
var
  ExistingRepoDir: string;
begin
  ExistingRepoDir := ExpandConstant('{app}\flocks');
  if not DirExists(ExistingRepoDir) then
    exit;

  WizardForm.StatusLabel.Caption := 'Removing previous Flocks installation...';
  if not DelTree(ExistingRepoDir, True, True, True) then
  begin
    RaiseException(
      'Failed to remove previous Flocks installation directory:' + #13#10 +
      ExistingRepoDir + #13#10 + #13#10 +
      'Please close any running Flocks process and retry.'
    );
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    RemoveExistingFlocksRepoDir;
end;

function IsUnderBaseDir(const CandidateDir, BaseDir: string): Boolean;
var
  NormalizedCandidate: string;
  NormalizedBase: string;
begin
  if BaseDir = '' then
  begin
    Result := False;
    exit;
  end;

  NormalizedCandidate := Lowercase(RemoveBackslashUnlessRoot(ExpandFileName(CandidateDir)));
  NormalizedBase := Lowercase(RemoveBackslashUnlessRoot(ExpandFileName(BaseDir)));

  Result :=
    (NormalizedCandidate = NormalizedBase) or
    (Pos(NormalizedBase + '\', NormalizedCandidate + '\') = 1);
end;

function IsProgramFilesPath(const TargetDir: string): Boolean;
var
  ProgramFilesDir: string;
  ProgramFilesX86Dir: string;
begin
  ProgramFilesDir := ExpandConstant('{%ProgramFiles}');
  ProgramFilesX86Dir := ExpandConstant('{%ProgramFiles(x86)}');

  Result :=
    IsUnderBaseDir(TargetDir, ProgramFilesDir) or
    IsUnderBaseDir(TargetDir, ProgramFilesX86Dir);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  SelectedDir: string;
begin
  Result := True;

  if CurPageID <> wpSelectDir then
    exit;

  SelectedDir := WizardDirValue;
  if IsProgramFilesPath(SelectedDir) then
  begin
    MsgBox(
      'Warning: Installing under "C:\Program Files" (or Program Files (x86)) may require Administrator privileges when running or updating Flocks.' + #13#10 + #13#10 +
      '警告：安装到“C:\Program Files”（或 Program Files (x86)）目录后，运行或更新 Flocks 可能需要管理员权限。',
      mbInformation,
      MB_OK
    );
  end;
end;

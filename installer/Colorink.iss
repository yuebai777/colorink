; Colorink — Inno Setup 6 Installer Script
; Built automatically by build_pyqt.py via ISCC.exe (Inno Setup 6.7+).
; Supports selectable install scope (current user without UAC, or all users
; with UAC), Windows 11 light/dark dynamic modern wizard, Simplified Chinese &
; English UI, clean upgrade/uninstall, and in-app silent update relaunch.

#ifndef MyAppVersion
  #define MyAppVersion "1.8.26"
#endif

#ifndef SourceDir
  #define SourceDir "..\dist\Onedir\Colorink"
#endif

#ifndef OutputDirPath
  #define OutputDirPath "..\dist\Installer"
#endif

#define MyAppName "Colorink"
#define MyAppPublisher "yuebai777"
#define MyAppURL "https://github.com/yuebai777/colorink"
#define MyAppExeName "Colorink.exe"
#define WatcherExe "_internal\watcher\ColorinkWatcher.exe"
#define WatcherHash "_internal\watcher\ColorinkWatcher.sha256"
#define MyAppId "{{8F7E3D5A-4B2C-4A91-9E12-6C5B4A8D3F1E}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
; Selectable install scope: default current-user (no UAC), user may pick all-users
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Native Windows 11 light/dark adaptive wizard + 200% DPI artwork
WizardStyle=modern dynamic
WizardImageFile=wizard_sidebar_light.png
WizardImageFileDynamicDark=wizard_sidebar_dark.png
WizardSmallImageFile=wizard_small_light.png
WizardSmallImageFileDynamicDark=wizard_small_dark.png
SetupIconFile=..\icons\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
; Output & compression (LZMA2 ultra64 keeps Setup smaller than PyInstaller Onefile)
OutputDir={#OutputDirPath}
OutputBaseFilename=Colorink-Setup
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
; Windows file version metadata (verified by tools/release/verify_bundle.py)
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}.0
VersionInfoDescription=Colorink Setup
VersionInfoCompany={#MyAppPublisher}
VersionInfoCopyright=Copyright (C) {#MyAppPublisher} (GPL-3.0)
; Clean process handoff (relaunch handled via [Run] runasoriginaluser so UAC upgrades never relaunch elevated)
CloseApplications=force
CloseApplicationsFilter=*.exe,*.dll
RestartApplications=no
ShowLanguageDialog=auto
UsePreviousAppDir=yes
UsePreviousTasks=yes
UsePreviousLanguage=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.CreateDesktopIcon=创建桌面快捷方式(&D)
english.CreateDesktopIcon=Create a &desktop shortcut
chinesesimplified.CloseColorink=请退出此目录下的 Colorink 和启动助手后再试。
english.CloseColorink=Please close Colorink and its startup helper in this installation and try again.
chinesesimplified.RemoveUserDataPrompt=卸载已完成。是否同时删除您的个人配置、色板与历史颜色记录？%n（位于 %APPDATA%\Colorink，选择「否」可在重装后保留所有设置）
english.RemoveUserDataPrompt=Uninstall is complete. Do you also want to delete your personal settings, palettes, and color history?%n(Stored in %APPDATA%\Colorink; choose No to keep them for future installs.)

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\{#WatcherExe}"; DestDir: "{app}\_internal\watcher"; Flags: ignoreversion
Source: "{#SourceDir}\{#WatcherHash}"; DestDir: "{app}\_internal\watcher"; Flags: ignoreversion
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "\{#WatcherExe},\{#WatcherHash}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; Interactive finish checkbox (always de-elevated to original user)
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent runasoriginaluser
; Silent in-app update auto-relaunch (only when /RESTARTCOLORINK=1 is passed by core/updater.py)
Filename: "{app}\{#MyAppExeName}"; Flags: nowait runasoriginaluser; Check: ShouldAutoRelaunchAfterSilentUpdate

[UninstallDelete]
Type: files; Name: "{app}\.colorink-install.json"

[Code]
const
  RUN_KEY_PATH = 'Software\Microsoft\Windows\CurrentVersion\Run';
  STARTUP_APPROVED_PATH = 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run';
  AUTOSTART_VALUE_NAME = 'Colorink';

function ShouldAutoRelaunchAfterSilentUpdate(): Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RESTARTCOLORINK|0}') = '1');
end;

function GetCurrentProcessId: DWORD;
  external 'GetCurrentProcessId@kernel32.dll stdcall';
function ProcessIdToSessionId(Pid: DWORD; var Session: DWORD): Boolean;
  external 'ProcessIdToSessionId@kernel32.dll stdcall';
function OpenProcess(Access: DWORD; Inherit: Boolean; Pid: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function QueryImage(Process: THandle; Flags: DWORD; Buffer: String; var Size: DWORD): Boolean;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';
function GetProcessId(Process: THandle): DWORD;
  external 'GetProcessId@kernel32.dll stdcall';

// PROCESSENTRY32W layout of the Inno Setup 6 (32-bit) engine.
type
  TProcessEntry = record
    Size, Usage, Pid, Heap, Module, Threads, Parent, Priority, Flags: DWORD;
    Exe: array[0..259] of Char;
  end;
function Snapshot(Flags, Pid: DWORD): THandle;
  external 'CreateToolhelp32Snapshot@kernel32.dll stdcall';
function ProcessFirst(Snap: THandle; var Entry: TProcessEntry): Boolean;
  external 'Process32FirstW@kernel32.dll stdcall';
function ProcessNext(Snap: THandle; var Entry: TProcessEntry): Boolean;
  external 'Process32NextW@kernel32.dll stdcall';

// Return an open, verified handle so PID reuse cannot redirect a stop.
function FindInstalledProcess(Expected: String; AllowTerminate: Boolean): THandle;
var
  Snap, Process: THandle;
  Entry: TProcessEntry;
  Image, Name: String;
  Access, Size, Session, ProcessSession: DWORD;
  I: Integer;
begin
  Result := 0;
  if not ProcessIdToSessionId(GetCurrentProcessId(), Session) then Exit;
  Access := $101000; // SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
  if AllowTerminate then Access := Access or 1;
  Snap := Snapshot(2, 0); // TH32CS_SNAPPROCESS
  if Snap = $FFFFFFFF then Exit; // INVALID_HANDLE_VALUE
  try
    Entry.Size := SizeOf(Entry);
    if not ProcessFirst(Snap, Entry) then Exit;
    repeat
      Name := '';
      for I := 0 to 259 do begin
        if Entry.Exe[I] = #0 then Break;
        Name := Name + Entry.Exe[I];
      end;
      if CompareText(Name, ExtractFileName(Expected)) <> 0 then Continue;
      Process := OpenProcess(Access, False, Entry.Pid);
      if Process = 0 then Continue;
      Size := 32768;
      SetLength(Image, Size);
      if ProcessIdToSessionId(Entry.Pid, ProcessSession) and (ProcessSession = Session)
        and QueryImage(Process, 0, Image, Size) and (CompareText(Copy(Image, 1, Size), Expected) = 0) then begin
        Result := Process;
        Exit;
      end;
      CloseHandle(Process);
    until not ProcessNext(Snap, Entry);
  finally
    CloseHandle(Snap);
  end;
end;

function OpenEvent(Access: DWORD; Inherit: Boolean; Name: String): THandle;
  external 'OpenEventW@kernel32.dll stdcall';
function SetEvent(Event: THandle): Boolean;
  external 'SetEvent@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Timeout: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function TerminateProcess(Process: THandle; ExitCode: DWORD): Boolean;
  external 'TerminateProcess@kernel32.dll stdcall';

function StopInstalledProcess(Expected: String; Watcher: Boolean): Boolean;
var
  Process, StopEvent: THandle;
begin
  Result := True;
  Process := FindInstalledProcess(Expected, not Watcher);
  if Process = 0 then Exit;
  try
    if Watcher then begin
      StopEvent := OpenEvent(2, False, 'Local\ColorinkWatcherStop_v1_' + IntToStr(GetProcessId(Process)));
      if StopEvent <> 0 then begin
        SetEvent(StopEvent);
        CloseHandle(StopEvent);
      end;
    end else
      // As before, the main app hides to the tray on WM_CLOSE.
      TerminateProcess(Process, 0);
    Result := WaitForSingleObject(Process, 5000) = 0;
  finally
    CloseHandle(Process);
  end;
end;

function StopRunningColorink(): Boolean;
begin
  Result := StopInstalledProcess(ExpandConstant('{app}\{#WatcherExe}'), True)
    and StopInstalledProcess(ExpandConstant('{app}\{#MyAppExeName}'), False);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if WizardSilent then Sleep(600);
  Result := '';
  if not StopRunningColorink() then Result := CustomMessage('CloseColorink');
end;

procedure WriteInstallMarker();
var
  Scope: String;
  Payload: String;
  MarkerPath: String;
begin
  if IsAdminInstallMode then
    Scope := 'allusers'
  else
    Scope := 'currentuser';
  Payload :=
    '{' + #13#10 +
    '  "flavor": "installer",' + #13#10 +
    '  "scope": "' + Scope + '",' + #13#10 +
    '  "version": "{#MyAppVersion}"' + #13#10 +
    '}' + #13#10;
  MarkerPath := ExpandConstant('{app}\.colorink-install.json');
  SaveStringToFile(MarkerPath, Payload, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    WriteInstallMarker();
end;

function StripQuotesAndLower(const S: String): String;
var
  T: String;
begin
  T := Trim(S);
  if (Length(T) >= 2) and (T[1] = '"') and (T[Length(T)] = '"') then
    T := Copy(T, 2, Length(T) - 2);
  Result := LowerCase(T);
end;

procedure CleanupAutostartIfPointingHere();
var
  RawVal, RegVal, ExeLower, WatcherLower: String;
begin
  if RegQueryStringValue(HKEY_CURRENT_USER, RUN_KEY_PATH, AUTOSTART_VALUE_NAME, RawVal) then
  begin
    RawVal := LowerCase(Trim(RawVal));
    RegVal := StripQuotesAndLower(RawVal);
    ExeLower := LowerCase(ExpandConstant('{app}\{#MyAppExeName}'));
    WatcherLower := LowerCase(ExpandConstant('{app}\{#WatcherExe}'));
    if (RegVal = ExeLower) or
       (RawVal = '"' + ExeLower + '" --autostart') or
       (RawVal = ExeLower + ' --autostart') or
       (RegVal = WatcherLower) then
    begin
      if RegDeleteValue(HKEY_CURRENT_USER, RUN_KEY_PATH, AUTOSTART_VALUE_NAME) then
        RegDeleteValue(HKEY_CURRENT_USER, STARTUP_APPROVED_PATH, AUTOSTART_VALUE_NAME);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    if not StopRunningColorink() then RaiseException(CustomMessage('CloseColorink'));
    CleanupAutostartIfPointingHere();
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    UserDataDir := ExpandConstant('{userappdata}\Colorink');
    if (not UninstallSilent) and DirExists(UserDataDir) then
    begin
      if MsgBox(ExpandConstant('{cm:RemoveUserDataPrompt}'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(UserDataDir, True, True, True);
    end;
  end;
end;

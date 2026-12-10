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
chinesesimplified.RemoveUserDataPrompt=卸载已完成。是否同时删除您的个人配置、色板与历史颜色记录？%n（位于 %APPDATA%\Colorink，选择「否」可在重装后保留所有设置）
english.RemoveUserDataPrompt=Uninstall is complete. Do you also want to delete your personal settings, palettes, and color history?%n(Stored in %APPDATA%\Colorink; choose No to keep them for future installs.)

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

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

procedure StopRunningColorink(GraceMs: Integer);
var
  ResultCode: Integer;
begin
  if GraceMs > 0 then
    Sleep(GraceMs);
  // Colorink hides to tray on WM_CLOSE; force-stop any lingering packaged instance
  // so file replacement during upgrade or uninstall never hits sharing violations.
  Exec(
    ExpandConstant('{sys}\taskkill.exe'),
    '/F /IM {#MyAppExeName}',
    '',
    SW_HIDE,
    ewWaitUntilTerminated,
    ResultCode
  );
  // Give the OS a brief moment to release file handles and shared-memory locks.
  Sleep(250);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if WizardSilent then
    StopRunningColorink(600)
  else
    StopRunningColorink(0);
  Result := '';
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
  RegVal: String;
  InstalledExe: String;
begin
  if RegQueryStringValue(HKEY_CURRENT_USER, RUN_KEY_PATH, AUTOSTART_VALUE_NAME, RegVal) then
  begin
    InstalledExe := LowerCase(ExpandConstant('{app}\{#MyAppExeName}'));
    if StripQuotesAndLower(RegVal) = InstalledExe then
    begin
      RegDeleteValue(HKEY_CURRENT_USER, RUN_KEY_PATH, AUTOSTART_VALUE_NAME);
      RegDeleteValue(HKEY_CURRENT_USER, STARTUP_APPROVED_PATH, AUTOSTART_VALUE_NAME);
    end;
  end;
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningColorink(0);
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  UserDataDir: String;
begin
  if CurUninstallStep = usUninstall then
  begin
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

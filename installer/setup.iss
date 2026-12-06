; Inno Setup 6 script - Multimedia Auto Tool (per-user, no admin).
;
; Normally compiled by scripts/build.ps1:
;   ISCC.exe installer\setup.iss /DAppVersion=<ver> /DAppVersionNum=<x.y.z> /DSourceDir=<pyinstaller dist>\MultimediaAutoTool /DEnginesDir=<repo>\build\engines
;            /DLicensesDir=<scripts\gen_notices.py output> /DOutputDir=<dir>
; Defaults below let it compile from the repo layout as well. The version comes from the repo-root VERSION file.
;
; Layout after install:
;   {localappdata}\Programs\Multimedia Auto Tool\MultimediaAutoTool.exe, _internal\...   (PyInstaller onedir)
;   {app}\licenses\   LICENSE, GPL-3.0.txt, LGPL-3.0.txt, yt-dlp-UNLICENSE.txt, deno-MIT.txt, THIRD-PARTY-NOTICES.md,
;                     python\*  (removed with the app). No portable.txt: that marker exists only in the portable zip.
;   {localappdata}\MultimediaAutoTool\bin\{yt-dlp,ffmpeg,ffprobe,deno}.exe, versions.json
;       The only copy of the engines on the machine. Installed only where missing (onlyifdoesntexist), so a
;       newer engine the user got through the in-app updater is never downgraded; versions.json is written
;       only when bin\ held no engine at all. Kept on uninstall (user data) unless the user answers Yes or /PURGE.
;
; Silent update (from the in-app updater):  Setup.exe /SILENT /SUPPRESSMSGBOXES /CLOSEAPPLICATIONS /NORESTART /RELAUNCH
;   /RELAUNCH is our own switch: start the app again after a silent install.
; Silent uninstall keeps user data unless /PURGE is given.

#define AppName "Multimedia Auto Tool"
#define AppExeName "MultimediaAutoTool.exe"
#define AppPublisher "dunx"
#define AppURL "https://github.com/duxcoded/multimedia-auto-tool"
#define AppDataFolder "MultimediaAutoTool"

#ifndef AppVersion
  #define VersionFile FileOpen(AddBackslash(SourcePath) + "..\VERSION")
  #define AppVersion Trim(FileRead(VersionFile))
  #expr FileClose(VersionFile)
#endif
#ifndef AppVersionNum
  ; Numeric x.y.z for the Windows version resource: "1.1.0-rc.1" / "1.1.0+build.5" -> "1.1.0"
  ; (VersionInfoVersion rejects anything but digits and dots). build.ps1 passes it explicitly.
  #define AppVersionNum AppVersion
  #if Pos("+", AppVersionNum) > 0
    #define AppVersionNum Copy(AppVersionNum, 1, Pos("+", AppVersionNum) - 1)
  #endif
  #if Pos("-", AppVersionNum) > 0
    #define AppVersionNum Copy(AppVersionNum, 1, Pos("-", AppVersionNum) - 1)
  #endif
#endif
#ifndef SourceDir
  #define SourceDir AddBackslash(SourcePath) + "..\build\pyinstaller\dist\MultimediaAutoTool"
#endif
#ifndef EnginesDir
  #define EnginesDir AddBackslash(SourcePath) + "..\build\engines"
#endif
#ifndef LicensesDir
  ; Unrendered templates (placeholders in THIRD-PARTY-NOTICES.md); build.ps1 passes the rendered copy.
  #define LicensesDir AddBackslash(SourcePath) + "licenses"
#endif
#ifndef OutputDir
  #define OutputDir AddBackslash(SourcePath) + "..\dist"
#endif

[Setup]
; AppId must never change: it is how a new Setup.exe finds and upgrades the installed copy.
AppId={{B1179B64-22A0-4702-B6F5-065888F4015D}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
AppUpdatesURL={#AppURL}/releases
AppCopyright=© 2026 {#AppPublisher}
VersionInfoVersion={#AppVersionNum}.0
VersionInfoProductTextVersion={#AppVersion}
VersionInfoCompany={#AppPublisher}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
VersionInfoCopyright=© 2026 {#AppPublisher}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=Multimedia-Auto-Tool-Setup-{#AppVersion}
SetupIconFile=..\src\mat\resources\icons\app.ico
UninstallDisplayIcon={app}\{#AppExeName}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ShowLanguageDialog=auto
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
; Inno ships no Vietnamese file: Default.isl first, then our partial translation overrides it.
Name: "vietnamese"; MessagesFile: "compiler:Default.isl,languages\Vietnamese.isl"

[CustomMessages]
english.DeleteUserData=Also delete your settings, logs and downloaded engines (yt-dlp, ffmpeg, deno)?%n%nYour downloaded and converted media files are not affected.
vietnamese.DeleteUserData=Xoá luôn cài đặt, nhật ký và các engine đã tải (yt-dlp, ffmpeg, deno)?%n%nCác tệp video / âm thanh bạn đã tải và chuyển đổi không bị ảnh hưởng.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; PyInstaller file names change between versions: drop the old runtime before copying the new one.
Type: filesandordirs; Name: "{app}\_internal"
; Early test builds put a second copy of the engines here.
Type: filesandordirs; Name: "{app}\engines"
; Re-created from this Setup: drops license files a previous version shipped but this one does not.
Type: filesandordirs; Name: "{app}\licenses"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Third-party license texts + notices next to the exe; uninstalled with the app.
Source: "{#LicensesDir}\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs
; Engines go straight to the per-user engine folder (single copy). Never overwrite: the in-app
; updater keeps them current. Never removed by a normal uninstall (see CurUninstallStepChanged).
Source: "{#EnginesDir}\*.exe"; DestDir: "{localappdata}\{#AppDataFolder}\bin"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#EnginesDir}\versions.json"; DestDir: "{localappdata}\{#AppDataFolder}\bin"; Flags: onlyifdoesntexist uninsneveruninstall skipifsourcedoesntexist; Check: NoEnginesBeforeInstall

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; After a silent in-app update the user expects the app to come back.
Filename: "{app}\{#AppExeName}"; Flags: nowait; Check: ShouldRelaunch

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licenses"
Type: dirifempty; Name: "{app}"

[Code]
var
  EnginesPresent: Boolean;

function EngineBinDir: String;
begin
  Result := ExpandConstant('{localappdata}\{#AppDataFolder}\bin');
end;

function InitializeSetup: Boolean;
begin
  // Snapshot before any file is copied: versions.json describes the bundled engines, so it is
  // only installed when bin\ had none (otherwise it would mislabel engines the updater installed).
  EnginesPresent := FileExists(EngineBinDir + '\yt-dlp.exe') or FileExists(EngineBinDir + '\ffmpeg.exe')
    or FileExists(EngineBinDir + '\ffprobe.exe') or FileExists(EngineBinDir + '\deno.exe');
  Result := True;
end;

function NoEnginesBeforeInstall: Boolean;
begin
  Result := not EnginesPresent;
end;

function HasSwitch(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

function ShouldRelaunch: Boolean;
begin
  Result := WizardSilent and HasSwitch('/RELAUNCH');
end;

procedure DeleteUserData;
begin
  DelTree(ExpandConstant('{localappdata}\{#AppDataFolder}'), True, True, True);
  DelTree(ExpandConstant('{userappdata}\{#AppDataFolder}'), True, True, True);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  if UninstallSilent then
  begin
    if HasSwitch('/PURGE') then
      DeleteUserData;
  end
  else if MsgBox(CustomMessage('DeleteUserData'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    DeleteUserData;
end;

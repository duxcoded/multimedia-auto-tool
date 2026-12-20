; Inno Setup 6 script - Download, formerly Multimedia Auto Tool (per-user, no admin).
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
;
; Renamed to "Download" after 1.0.3: only the display name changed. An update from an older version removes the
; old shortcuts and creates the new ones (see FreeShortcutName and CurStepChanged).

; AppName is the display name. The names below it identify installed copies and user data: never change them.
#define AppName "Download"
#define OldAppName "Multimedia Auto Tool"
#define AppFolder "Multimedia Auto Tool"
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
DefaultDirName={localappdata}\Programs\{#AppFolder}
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
; uninsneveruninstall: the uninstaller would delete the file without looking where it points to.
; CurUninstallStepChanged removes them instead, only if they are ours.
Name: "{autoprograms}\{code:StartMenuIcon}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Flags: uninsneveruninstall; Check: WantStartMenuIcon
Name: "{autodesktop}\{code:DesktopIcon}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Flags: uninsneveruninstall; Check: WantDesktopIcon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; After a silent in-app update the user expects the app to come back.
Filename: "{app}\{#AppExeName}"; Flags: nowait; Check: ShouldRelaunch

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licenses"
Type: dirifempty; Name: "{app}"

[Code]
const
  CLSID_ShellLink = '{00021401-0000-0000-C000-000000000046}';
  LinkPathSize = 1024;

type
  // Only the functions used here; the order of the first one matters.
  IShellLinkW = interface(IUnknown)
    '{000214F9-0000-0000-C000-000000000046}'
    function GetPath(pszFile: String; cchMaxPath: Integer; pfd: Longint; fFlags: DWORD): HResult;
  end;

  IPersist = interface(IUnknown)
    '{0000010C-0000-0000-C000-000000000046}'
    function GetClassID(var classID: TGUID): HResult;
  end;

  IPersistFile = interface(IPersist)
    '{0000010B-0000-0000-C000-000000000046}'
    function IsDirty: HResult;
    function Load(pszFileName: String; dwMode: Longint): HResult;
  end;

var
  EnginesPresent: Boolean;
  HadDesktopIcon: Boolean;

// Full path a .lnk file points to, '' if it cannot be read.
function ShortcutTarget(const LinkFile: String): String;
var
  Obj: IUnknown;
  Buffer: String;
begin
  Result := '';
  if not FileExists(LinkFile) then
    Exit;
  try
    Obj := CreateComObject(StringToGuid(CLSID_ShellLink));
    OleCheck(IPersistFile(Obj).Load(LinkFile, 0));
    Buffer := StringOfChar(#0, LinkPathSize);
    OleCheck(IShellLinkW(Obj).GetPath(Buffer, LinkPathSize, 0, 0));
    Result := Copy(Buffer, 1, Pos(#0, Buffer) - 1);
  except
    Log('Cannot read shortcut ' + LinkFile + ': ' + GetExceptionMessage);
  end;
end;

function IsShortcutTo(const LinkFile, Target: String): Boolean;
begin
  Result := CompareText(ShortcutTarget(LinkFile), Target) = 0;
end;

// "Download" is a common name. A shortcut of the user with that name must survive, so ours gets the second name then.
function IconName(Index: Integer): String;
begin
  case Index of
    0: Result := '{#AppName}';
    1: Result := '{#AppName} ({#AppPublisher})';
  else
    Result := '{#OldAppName}';
  end;
end;

// Name for our icon in Folder, '' if both names belong to something else (then there is no icon).
// Creating X.lnk makes Setup delete X.url and X.pif, so those count as taken too.
function FreeShortcutName(const Folder, Target: String): String;
var
  I: Integer;
  Base: String;
begin
  Result := '';
  for I := 0 to 1 do
  begin
    Base := Folder + '\' + IconName(I);
    if not FileExists(Base + '.url') and not FileExists(Base + '.pif') and
       (not FileExists(Base + '.lnk') or IsShortcutTo(Base + '.lnk', Target)) then
    begin
      Result := IconName(I);
      Exit;
    end;
  end;
  Log('No free shortcut name in ' + Folder);
end;

function HasOurShortcut(const Folder, Target: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 0 to 2 do
    if IsShortcutTo(Folder + '\' + IconName(I) + '.lnk', Target) then
      Result := True;
end;

// Deletes our shortcuts in Folder, under the new, the second and the old name, except Keep. Never others.
procedure RemoveOurShortcuts(const Folder, Target, Keep: String; const Unpin: Boolean);
var
  I: Integer;
  LinkFile: String;
begin
  for I := 0 to 2 do
  begin
    LinkFile := Folder + '\' + IconName(I) + '.lnk';
    if (IconName(I) <> Keep) and IsShortcutTo(LinkFile, Target) then
    begin
      if Unpin then
        UnpinShellLink(LinkFile);
      if DeleteFile(LinkFile) then
        Log('Removed shortcut ' + LinkFile)
      else
        Log('Cannot remove shortcut ' + LinkFile);
    end;
  end;
end;

// After an installation: one icon of ours in Folder is enough. Without a working new one the others stay.
procedure KeepOneShortcut(const Folder, Target: String);
var
  Name: String;
begin
  Name := FreeShortcutName(Folder, Target);
  if (Name <> '') and IsShortcutTo(Folder + '\' + Name + '.lnk', Target) then
    RemoveOurShortcuts(Folder, Target, Name, False);
end;

function AppExe: String;
begin
  Result := ExpandConstant('{app}\{#AppExeName}');
end;

function StartMenuIcon(Param: String): String;
begin
  Result := FreeShortcutName(ExpandConstant('{autoprograms}'), AppExe);
end;

function DesktopIcon(Param: String): String;
begin
  Result := FreeShortcutName(ExpandConstant('{autodesktop}'), AppExe);
end;

function WantStartMenuIcon: Boolean;
begin
  Result := StartMenuIcon('') <> '';
end;

// A silent update keeps the desktop as it is: an icon only where there was one. Otherwise the task decides,
// and an icon under the old name is always replaced.
function WantDesktopIcon: Boolean;
begin
  Result := HadDesktopIcon;
  if not Result and not (WizardSilent and (WizardForm.PrevAppDir <> '') and
      (ExpandConstant('{param:TASKS|}{param:MERGETASKS|}') = '')) then
    Result := WizardIsTaskSelected('desktopicon');
  if Result then
    Result := DesktopIcon('') <> '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    HadDesktopIcon := HasOurShortcut(ExpandConstant('{autodesktop}'), AppExe)
  else if CurStep = ssPostInstall then
  begin
    // Only now: if the installation fails or is cancelled, the old shortcuts are still there.
    KeepOneShortcut(ExpandConstant('{autoprograms}'), AppExe);
    KeepOneShortcut(ExpandConstant('{autodesktop}'), AppExe);
  end;
end;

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
  if CurUninstallStep = usUninstall then
  begin
    RemoveOurShortcuts(ExpandConstant('{autoprograms}'), AppExe, '', True);
    RemoveOurShortcuts(ExpandConstant('{autodesktop}'), AppExe, '', True);
  end;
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

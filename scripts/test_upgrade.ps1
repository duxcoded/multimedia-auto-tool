<#
.SYNOPSIS
    Install, upgrade and uninstall test of the real Setup files, for a throw-away Windows only.

.DESCRIPTION
    Upgrades the published version to the new one and checks what users would notice: shortcuts, the entry in
    the Apps list, settings, files, the restart of the app and the uninstaller. Every check is written to
    <OutDir>\results.txt, the last line is "PASSED" or "FAILED". Exit code 0 only if every check passed.

    It installs, starts and uninstalls the app and deletes its data, so it refuses to run anywhere else than in
    Windows Sandbox or on a GitHub Actions runner, and where the app or its data already exist.

    Windows Sandbox: map a read-only folder with this script and both Setup files and a writable folder for
    the results, and start this script as LogonCommand with Windows PowerShell:
        powershell -NoProfile -ExecutionPolicy Bypass -File C:\in\test_upgrade.ps1 -OldSetup C:\in\old.exe ...

.PARAMETER OldSetup
    Setup of the published version.
.PARAMETER OldSha256
    Its expected SHA-256. The test stops if the file differs.
.PARAMETER NewSetup
    Setup of the new version.
.PARAMETER OutDir
    Folder for results.txt, the Setup logs and the pictures.
.PARAMETER Wizard
    Also click through the normal Setup and uninstaller in English and Vietnamese.
.PARAMETER Pictures
    Save pictures of the screen (needs a visible desktop).
.PARAMETER Only
    Run only these cases, e.g. "c2,c3".
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OldSetup,
    [Parameter(Mandatory)][string]$OldSha256,
    [Parameter(Mandatory)][string]$NewSetup,
    [Parameter(Mandatory)][string]$OutDir,
    [switch]$Wizard,
    [switch]$Pictures,
    [string]$Only = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Name = "Download"
$OldName = "Multimedia Auto Tool"
$SecondName = "Download (dunx)"
$ExeName = "MultimediaAutoTool.exe"
$AppId = "{B1179B64-22A0-4702-B6F5-065888F4015D}_is1"
$DefaultDir = Join-Path $env:LOCALAPPDATA "Programs\Multimedia Auto Tool"
$DataDir = Join-Path $env:LOCALAPPDATA "MultimediaAutoTool"
$ConfigDir = Join-Path $env:APPDATA "MultimediaAutoTool"
$SettingsFile = Join-Path $ConfigDir "settings.json"
$Videos = Join-Path $env:USERPROFILE "Videos\Multimedia Auto Tool"
$Desktop = [Environment]::GetFolderPath("Desktop")
$Programs = [Environment]::GetFolderPath("Programs")
$UserTarget = Join-Path $env:SystemDrive "My downloads"
# Exactly what the updater in the app uses (INSTALLER_ARGS in src/mat/core/updater.py).
$UpdateArgs = @("/SILENT", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART", "/RELAUNCH")

# --- only on a throw-away machine ----------------------------------------------------------------
$sandbox = $env:USERNAME -eq "WDAGUtilityAccount"
if (-not ($sandbox -or $env:GITHUB_ACTIONS -eq "true")) {
    throw "Refusing to run: this test installs and uninstalls the app and deletes its data. Use Windows Sandbox."
}
foreach ($p in @($DefaultDir, $DataDir, $ConfigDir, $Videos, $UserTarget)) {
    if (Test-Path -LiteralPath $p) { throw "Refusing to run: $p exists already." }
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$ResultFile = Join-Path $OutDir "results.txt"
[IO.File]::WriteAllText($ResultFile, "")
$script:Failed = 0
$script:Total = 0
$script:Case = ""
$script:Runs = 0
$script:UserFiles = @{}  # shortcuts that belong to the user: path -> SHA-256
$script:Feed = $null

function Write-Result([string]$Line) {
    Write-Host $Line
    [IO.File]::AppendAllText($ResultFile, "$Line`r`n", (New-Object Text.UTF8Encoding($false)))
}

function Check([string]$What, [bool]$Good, [object]$Seen = "") {
    $script:Total++
    if (-not $Good) { $script:Failed++ }
    $mark = if ($Good) { "  ok   " } else { "  FAIL " }
    $tail = if ("$Seen") { ": $Seen" } else { "" }
    Write-Result "$mark$What$tail"
}

function Start-Step([string]$Title) { Write-Result "   -- $Title" }

function Wait-Until([scriptblock]$Condition, [int]$Seconds = 60) {
    $end = [DateTime]::UtcNow.AddSeconds($Seconds)
    while ([DateTime]::UtcNow -lt $end) {
        if (& $Condition) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return [bool](& $Condition)
}

# --- windows and pictures -------------------------------------------------------------------------
Add-Type -AssemblyName System.Windows.Forms, System.Drawing, UIAutomationClient, UIAutomationTypes
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class Win {
    delegate bool EnumProc(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr p);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr h, EnumProc f, IntPtr p);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(
        IntPtr h, uint m, IntPtr w, StringBuilder l, uint flags, uint ms, out IntPtr result);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    public static string Class(IntPtr h) { var s = new StringBuilder(256); GetClassName(h, s, 256); return s.ToString(); }
    public static string Text(IntPtr h) {
        var s = new StringBuilder(4096); IntPtr r;
        SendMessageTimeout(h, 0x000D, (IntPtr)4096, s, 2, 2000, out r);
        return s.ToString();
    }
    public static uint Pid(IntPtr h) { uint p; GetWindowThreadProcessId(h, out p); return p; }
    public static IntPtr[] Top() {
        var l = new List<IntPtr>();
        EnumWindows((h, p) => { if (IsWindowVisible(h)) l.Add(h); return true; }, IntPtr.Zero);
        return l.ToArray();
    }
    public static IntPtr[] Children(IntPtr w) {
        var l = new List<IntPtr>();
        EnumChildWindows(w, (h, p) => { if (IsWindowVisible(h)) l.Add(h); return true; }, IntPtr.Zero);
        return l.ToArray();
    }
    [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] static extern void mouse_event(uint flags, int x, int y, uint data, IntPtr extra);
    public static void ClickAt(int x, int y) { SetCursorPos(x, y); mouse_event(2, 0, 0, 0, IntPtr.Zero); mouse_event(4, 0, 0, 0, IntPtr.Zero); }
    public static void Click(IntPtr h) { PostMessage(h, 0x00F5, IntPtr.Zero, IntPtr.Zero); }
}
"@
[void][Win]::SetProcessDPIAware()

function Save-Picture([string]$File) {
    if (-not $Pictures) { return }
    Start-Sleep -Milliseconds 700  # let the window paint
    $area = [Windows.Forms.SystemInformation]::VirtualScreen
    $image = New-Object Drawing.Bitmap $area.Width, $area.Height
    $graphics = [Drawing.Graphics]::FromImage($image)
    try {
        $graphics.CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
        $image.Save((Join-Path $OutDir "$File.png"), [Drawing.Imaging.ImageFormat]::Png)
    } catch {
        Write-Result "       no picture ${File}: $($_.Exception.Message)"
    } finally {
        $graphics.Dispose(); $image.Dispose()
    }
}

# --- the app ---------------------------------------------------------------------------------------
function Get-App { @(Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($ExeName)) -ErrorAction SilentlyContinue) }

function Get-AppWindow {
    foreach ($p in Get-App) {
        $p.Refresh()
        if ($p.MainWindowHandle -ne [IntPtr]::Zero -and $p.MainWindowTitle) { return $p }
    }
}

function Wait-AppWindow([int]$Seconds = 90) {
    if (-not (Wait-Until { $null -ne (Get-AppWindow) } $Seconds)) { return $null }
    return Get-AppWindow
}

function Close-App {
    foreach ($p in Get-App) { [void]$p.CloseMainWindow() }
    if (-not (Wait-Until { @(Get-App).Count -eq 0 } 30)) {
        Write-Result "       the app did not close by itself, stopped"
        Get-App | Stop-Process -Force
        [void](Wait-Until { @(Get-App).Count -eq 0 } 10)
    }
}

# --- shortcuts and the Apps list -------------------------------------------------------------------
$Shell = New-Object -ComObject Shell.Application
$LinkMaker = New-Object -ComObject WScript.Shell

function Get-Target([string]$LinkFile) {
    $item = $Shell.Namespace((Split-Path -Parent $LinkFile)).ParseName((Split-Path -Leaf $LinkFile))
    if (-not $item -or -not $item.IsLink) { return "" }
    $link = $item.GetLink  # nothing for a shortcut that this account may not change, e.g. of all users
    if ($null -eq $link) { return "$($LinkMaker.CreateShortcut($LinkFile).TargetPath)" }
    return "$($link.Path)"
}

function New-UserShortcut([string]$Folder, [string]$File = "$Name.lnk") {
    $path = Join-Path $Folder $File
    if ($File -like "*.lnk") {
        New-Item -ItemType Directory -Force -Path $UserTarget | Out-Null
        $link = $LinkMaker.CreateShortcut($path)
        $link.TargetPath = $UserTarget
        $link.Save()
    } elseif ($File -like "*.url") {
        [IO.File]::WriteAllText($path, "[InternetShortcut]`r`nURL=https://example.com/`r`n")
    } else {
        [IO.File]::WriteAllBytes($path, (New-Object byte[] 967))
    }
    $script:UserFiles[$path] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
}

function Test-UserShortcuts {
    foreach ($path in @($script:UserFiles.Keys | Sort-Object)) {
        $same = (Test-Path -LiteralPath $path) -and (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -eq $script:UserFiles[$path]
        Check "unchanged, shortcut of the user: $($path.Replace($env:USERPROFILE, '~'))" $same $(if (-not (Test-Path -LiteralPath $path)) { "deleted" })
    }
}

function Remove-UserShortcuts {
    foreach ($path in @($script:UserFiles.Keys)) { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
    $script:UserFiles = @{}
}

# Names of the shortcuts of the app: anything that points to its exe or has one of its names, user's own excluded.
function Get-AppShortcuts([string]$Folder) {
    $common = if ($Folder -eq $Desktop) { "CommonDesktopDirectory" } else { "CommonPrograms" }
    $names = foreach ($root in @($Folder, [Environment]::GetFolderPath($common))) {
        Get-ChildItem -LiteralPath $root -Recurse -Filter "*.lnk" -ErrorAction SilentlyContinue | ForEach-Object {
            $target = Get-Target $_.FullName
            if ($target -like "*\$ExeName" -or ($_.BaseName -in @($Name, $OldName, $SecondName) -and $target -ne $UserTarget)) {
                $_.BaseName
            }
        }
    }
    return (@($names) | Sort-Object) -join ", "
}

function Get-AppEntries {
    $roots = "HKCU:\Software", "HKLM:\Software", "HKLM:\Software\WOW6432Node"
    foreach ($root in $roots) {
        $key = "$root\Microsoft\Windows\CurrentVersion\Uninstall"
        if (-not (Test-Path $key)) { continue }
        foreach ($k in Get-ChildItem $key) {
            $label = "$($k.GetValue('DisplayName'))"
            if ($k.PSChildName -eq $AppId -or $label -like "*$OldName*" -or $label -like "$Name*") { $k }
        }
    }
}

function Test-Installed([string]$Version, [string]$Dir, [string]$StartMenu, [string]$OnDesktop, [string]$Label = $Name) {
    $seen = Get-AppShortcuts $Programs
    Check "Start menu has exactly: '$StartMenu'" ($seen -eq $StartMenu) $seen
    $seen = Get-AppShortcuts $Desktop
    Check "desktop has exactly: '$OnDesktop'" ($seen -eq $OnDesktop) $seen
    $exe = Join-Path $Dir $ExeName
    foreach ($pair in @(@($Programs, $StartMenu), @($Desktop, $OnDesktop))) {
        if (-not $pair[1]) { continue }
        $file = Join-Path $pair[0] "$($pair[1]).lnk"
        $target = if (Test-Path -LiteralPath $file) { Get-Target $file } else { "missing" }
        Check "shortcut points to the installed program" ($target -eq $exe) $target
    }
    $entries = @(Get-AppEntries)
    Check "one entry in the Apps list" ($entries.Count -eq 1) $entries.Count
    if ($entries.Count -ge 1) {
        $e = $entries[0]
        Check "its name is '$Label'" ($e.GetValue("DisplayName") -eq $Label) $e.GetValue("DisplayName")
        Check "its version is $Version" ($e.GetValue("DisplayVersion") -eq $Version) $e.GetValue("DisplayVersion")
        Check "same program folder" ($e.GetValue("InstallLocation").TrimEnd("\") -eq $Dir) $e.GetValue("InstallLocation")
        Check "its icon is the program" ($e.GetValue("DisplayIcon") -eq $exe) $e.GetValue("DisplayIcon")
    }
    $info = (Get-Item -LiteralPath $exe).VersionInfo
    Check "program is '$Label' $Version" ($info.ProductName -eq $Label -and $info.ProductVersion -eq $Version) `
        "$($info.ProductName) $($info.ProductVersion)"
    Test-UserShortcuts
}

# --- Setup and the uninstaller -----------------------------------------------------------------------
function Join-Arguments([string[]]$Items) {
    (@($Items) | ForEach-Object { if ($_ -match "\s") { '"' + $_ + '"' } else { $_ } }) -join " "
}

# Waits for Setup only, not for the app that /RELAUNCH starts.
function Invoke-Setup([string]$File, [string[]]$Arguments) {
    $script:Runs++
    $log = Join-Path $OutDir ("setup-{0:00}.log" -f $script:Runs)
    $p = [Diagnostics.Process]::Start($File, (Join-Arguments ($Arguments + "/LOG=$log")))
    if (-not $p.WaitForExit(600000)) { $p.Kill(); throw "Setup did not finish: $log" }
    if ($p.ExitCode -ne 0) { throw "Setup failed with exit code $($p.ExitCode): $log" }
}

# As the app's updater does it: the app closes itself, then Setup replaces it and starts it again.
function Invoke-Update {
    Close-App
    Invoke-Setup $NewSetup $UpdateArgs
    Test-Restarted $Version
}

function Install-Silent([string]$File, [string[]]$More = @()) {
    Invoke-Setup $File (@("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART") + $More)
}

# While Windows is still deleting a file, looking at it gives "Access is denied": it is not gone yet.
function Test-Gone([string]$Path) {
    try { -not (Test-Path -LiteralPath $Path) } catch [UnauthorizedAccessException] { $false }
}

# The uninstaller runs as a copy of itself, which goes on (questions, user data) after the program folder is empty.
function Test-Uninstalled([string]$Dir) {
    (Test-Gone (Join-Path $Dir "unins000.exe")) -and @(Get-AppEntries).Count -eq 0 -and
        @(Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%/SECONDPHASE=%'").Count -eq 0
}

function Get-UninstallerGone([string]$Dir) { Wait-Until { Test-Uninstalled $Dir } 120 }

# Uninstall, and nothing of ours is left except the user's data; with -Purge the settings and engines go too.
function Test-Uninstall([string]$Dir, [switch]$Purge) {
    Close-App
    $arguments = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    if ($Purge) { $arguments += "/PURGE" }
    [void][Diagnostics.Process]::Start((Join-Path $Dir "unins000.exe"), ($arguments -join " "))
    Check "uninstalled, no entry in the Apps list" (Get-UninstallerGone $Dir)
    Test-Removed $Dir
    $dataLeft = (Test-Path -LiteralPath $DataDir) -or (Test-Path -LiteralPath $ConfigDir)
    Check "settings and engines are $(if ($Purge) { 'removed' } else { 'kept' })" ($dataLeft -ne [bool]$Purge)
}

function Test-Removed([string]$Dir) {
    Check "program folder is gone" (Wait-Until { Test-Gone $Dir } 30)
    $seen = ((Get-AppShortcuts $Programs), (Get-AppShortcuts $Desktop) | Where-Object { $_ }) -join " | "
    Check "no shortcut of the app is left" (-not $seen) $seen
    Test-UserShortcuts
    Check "the user's video is still there" (Test-Path -LiteralPath (Join-Path $Videos "holiday.mp4"))
}

# Back to a machine without the app, after an uninstallation that kept the data.
function Remove-AppData {
    foreach ($folder in @($DataDir, $ConfigDir)) { Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue }
}

# One case: an error ends only this case, and the next one starts on a clean machine.
function Invoke-Case([string]$Id, [string]$Title, [scriptblock]$Body) {
    if ($Only -and $Id -notin ($Only -split "[ ,]+")) { return }
    $script:Case = "$Id. $Title"
    Write-Result "== $($script:Case)"
    try { & $Body } catch {
        Check "$Id ran to its end" $false "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
        Save-Picture "$Id-failed"
    }
    try {
        Close-App
        foreach ($k in @(Get-AppEntries)) {
            $dir = $k.GetValue("InstallLocation").TrimEnd("\")
            Write-Result "       cleaning up $dir"
            [void][Diagnostics.Process]::Start((Join-Path $dir "unins000.exe"), "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART")
            [void](Get-UninstallerGone $dir)
        }
        Remove-UserShortcuts
        foreach ($folder in @($Desktop, $Programs)) {
            foreach ($n in @($Name, $SecondName, $OldName)) {
                Remove-Item -LiteralPath (Join-Path $folder "$n.lnk") -Force -ErrorAction SilentlyContinue
            }
        }
    } catch { Check "cleaning up after $Id" $false $_.Exception.Message }
}

# --- settings and files of the user --------------------------------------------------------------------
$Chosen = @{ language = "en"; theme = "dark"; max_parallel_downloads = 4; download_quality = "720"; rate_limit = "5M"
             filename_template = "%(title).60s.%(ext)s"; check_updates_on_start = $false }

function Set-UserData([bool]$CheckUpdates = $false) {
    $s = [IO.File]::ReadAllText($SettingsFile) | ConvertFrom-Json
    foreach ($k in $Chosen.Keys) { $s.$k = $Chosen[$k] }
    $s.check_updates_on_start = $CheckUpdates
    [IO.File]::WriteAllText($SettingsFile, ($s | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))
}

# The window size, the hardware list and the time of the last check change whenever the app runs.
# The new version may add settings of its own (1.1.0: merge_*). With -Keys only the settings the old version
# wrote are compared: each of them must still be there with the same value.
function Get-SettingKeys { @(([IO.File]::ReadAllText($SettingsFile) | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $_.Name }) }

function Get-UserData([string[]]$Keys = @()) {
    $s = [IO.File]::ReadAllText($SettingsFile) | ConvertFrom-Json
    $lines = $s.PSObject.Properties |
        Where-Object { $_.Name -notin @("window_geometry", "window_maximized", "hw_caps_cache", "last_update_check") -and ($Keys.Count -eq 0 -or $_.Name -in $Keys) } |
        Sort-Object Name | ForEach-Object { "$($_.Name)=$($_.Value)" }
    $files = @(Get-ChildItem -LiteralPath $Videos -Recurse -File) + @(Get-ChildItem -LiteralPath (Join-Path $DataDir "bin") -File) |
        Sort-Object FullName | ForEach-Object { "$($_.FullName) $((Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash)" }
    return ($lines + $files) -join "`n"
}

function Get-LogStart { [IO.File]::ReadAllLines((Join-Path $DataDir "logs\app.log"))[0] }

# First start: the app writes its settings file when it closes.
function Initialize-App([string]$Dir, [string]$Title) {
    [void][Diagnostics.Process]::Start((Join-Path $Dir $ExeName))
    $p = Wait-AppWindow
    Check "the app starts, its window title is '$Title'" ($null -ne $p -and $p.MainWindowTitle -eq $Title) $(if ($p) { $p.MainWindowTitle })
    Close-App
    [void](Wait-Until { Test-Path -LiteralPath $SettingsFile } 10)
}

function Test-Restarted([string]$Version) {
    $p = Wait-AppWindow
    Check "the app starts again, its window title is '$Name'" ($null -ne $p -and $p.MainWindowTitle -eq $Name) $(if ($p) { $p.MainWindowTitle })
    $log = Join-Path $DataDir "logs\app.log"
    Check "it is version $Version" ([bool](Select-String -LiteralPath $log -SimpleMatch "MultimediaAutoTool $Version " -Quiet))
}

# --- buttons of the Setup windows ------------------------------------------------------------------------
function Get-SetupWindow {
    foreach ($h in [Win]::Top()) {
        $class = [Win]::Class($h)
        if ($class -eq "TWizardForm" -or $class -eq "TUninstallProgressForm") { return $h }
        if ($class -eq "#32770") {
            $p = Get-Process -Id ([Win]::Pid($h)) -ErrorAction SilentlyContinue
            if ($p -and $p.ProcessName -match "^(_unins|_iu|unins|Multimedia-Auto-Tool-Setup|new|old)") { return $h }
        }
    }
    return [IntPtr]::Zero
}

function Get-WindowTexts([IntPtr]$Window) {
    @([Win]::Text($Window)) + @([Win]::Children($Window) | ForEach-Object { [Win]::Text($_) }) |
        Where-Object { $_ } | ForEach-Object { $_ -replace "\s+", " " } | Select-Object -Unique
}

# Clicks through every page with the first of $Buttons it has, saves the texts and a picture of each page.
# The question about deleting the engines is always answered with No.
function Step-Windows([string]$Prefix, [string[]]$Buttons, [scriptblock]$Done) {
    $texts = New-Object Collections.Generic.List[string]
    $page = 0; $last = ""; $clicked = [DateTime]::UtcNow
    $end = [DateTime]::UtcNow.AddMinutes(8)
    while (-not (& $Done)) {
        if ([DateTime]::UtcNow -gt $end) { throw "$Prefix did not finish, last window: $last" }
        $w = Get-SetupWindow
        if ($w -eq [IntPtr]::Zero) { Start-Sleep -Milliseconds 200; continue }
        $now = @(Get-WindowTexts $w)
        $wanted = if (($now -join " ") -match "yt-dlp, ffmpeg, deno") { @("No") } else { $Buttons }
        $button = $null
        foreach ($label in $wanted) {
            $button = [Win]::Children($w) | Where-Object { [Win]::Class($_) -match "Button" -and [Win]::IsWindowEnabled($_) -and
                ([Win]::Text($_) -replace "[&>]", "").Trim() -eq $label } | Select-Object -First 1
            if ($button) { break }
        }
        if (-not $button) { Start-Sleep -Milliseconds 200; continue }
        $key = $now -join "|"
        if ($key -eq $last) {
            if (([DateTime]::UtcNow - $clicked).TotalSeconds -gt 5) { [Win]::Click($button); $clicked = [DateTime]::UtcNow }
            Start-Sleep -Milliseconds 200
            continue
        }
        $last = $key; $page++
        [void][Win]::SetForegroundWindow($w)
        Save-Picture ("{0}-{1}" -f $Prefix, $page)
        $now | ForEach-Object { $texts.Add($_) }
        Write-Result "       page ${page}: $($now -join ' | ')"
        [Win]::Click($button); $clicked = [DateTime]::UtcNow
        Start-Sleep -Milliseconds 400
    }
    $script:Pages = $page
    return $texts.ToArray()
}

function Test-Wizard([string]$Language, [string[]]$Buttons, [string]$Title, [string[]]$More = @()) {
    $script:Runs++
    $log = Join-Path $OutDir ("setup-{0:00}.log" -f $script:Runs)
    $p = [Diagnostics.Process]::Start($NewSetup, (Join-Arguments (@("/LANG=$Language", "/LOG=$log") + $More)))
    $texts = @(Step-Windows "setup-$Language" $Buttons { $p.HasExited })
    Check "Setup finished" ($p.ExitCode -eq 0) $p.ExitCode
    Check "its window title starts with '$Title'" ([bool]($texts -like "$Title*")) ($texts -like "$Title*" | Select-Object -First 1)
    $old = @($texts | Where-Object { $_.Replace($DefaultDir, "") -like "*$OldName*" })
    Check "the old name is nowhere but in the folder" ($old.Count -eq 0) ($old -join " | ")
}

function Test-UninstallWindows([string]$Language, [string[]]$Buttons) {
    Close-App
    [void][Diagnostics.Process]::Start((Join-Path $DefaultDir "unins000.exe"))
    $gone = { (Test-Uninstalled $DefaultDir) -and (Get-SetupWindow) -eq [IntPtr]::Zero }
    $texts = @(Step-Windows "uninstall-$Language" $Buttons $gone)
    $old = @($texts | Where-Object { $_ -like "*$OldName*" })
    Check "the old name is in no window of the uninstaller" ($old.Count -eq 0) ($old -join " | ")
    Check "its three windows were shown: question, user data, done" ($script:Pages -eq 3) $script:Pages
    Check "the new name is" (@($texts | Where-Object { $_ -like "*$Name*" }).Count -gt 0)
    Test-Removed $DefaultDir
    Check "settings and engines are kept" (Test-Path -LiteralPath $SettingsFile)
}

# --- local copy of the release page, for the updater inside the old app ---------------------------------------
$HostsFile = Join-Path $env:SystemRoot "System32\drivers\etc\hosts"

function Start-Feed([string]$Version) {
    $asset = "Multimedia-Auto-Tool-Setup-$Version.exe"
    $hash = (Get-FileHash -LiteralPath $NewSetup -Algorithm SHA256).Hash.ToLowerInvariant()
    $base = "https://github.com/duxcoded/multimedia-auto-tool/releases"
    $release = @{ tag_name = "v$Version"; name = "Download $Version"; html_url = "$base/tag/v$Version"; body = "- Test of the update."
        draft = $false; prerelease = $false; assets = @(
            @{ name = $asset; size = (Get-Item -LiteralPath $NewSetup).Length; digest = "sha256:$hash"; browser_download_url = "$base/download/v$Version/$asset" },
            @{ name = "$asset.sha256"; size = 100; browser_download_url = "$base/download/v$Version/$asset.sha256" }) } | ConvertTo-Json -Depth 5
    $cert = New-SelfSignedCertificate -DnsName "api.github.com", "github.com" -CertStoreLocation Cert:\LocalMachine\My -NotAfter (Get-Date).AddDays(1)
    $script:Feed = @{ Cert = $cert; Hosts = [IO.File]::ReadAllText($HostsFile); Job = $null }
    $root = New-Object Security.Cryptography.X509Certificates.X509Store "Root", "LocalMachine"
    $root.Open("ReadWrite"); $root.Add((New-Object Security.Cryptography.X509Certificates.X509Certificate2 (, $cert.RawData))); $root.Close()
    $out = & netsh http add sslcert ipport=127.0.0.1:443 "certhash=$($cert.Thumbprint)" "appid={6f2b7c10-5b0e-4d5e-9a67-3f2d1a7f4c11}"
    if ($LASTEXITCODE -ne 0) { throw "netsh: $out" }
    [IO.File]::WriteAllText($HostsFile, $script:Feed.Hosts.TrimEnd() + "`r`n127.0.0.1 api.github.com`r`n127.0.0.1 github.com`r`n")
    $script:Feed.Job = Start-Job -ArgumentList $release, $NewSetup, $asset, $hash {
        param($Release, $File, $Asset, $Hash)
        $listener = New-Object Net.HttpListener
        $listener.Prefixes.Add("https://api.github.com:443/"); $listener.Prefixes.Add("https://github.com:443/")
        $listener.Start()
        "listening"
        while ($true) {
            $c = $listener.GetContext()
            $path = $c.Request.Url.AbsolutePath
            try {
                if ($path -eq "/repos/duxcoded/multimedia-auto-tool/releases/latest") { $bytes = [Text.Encoding]::UTF8.GetBytes($Release) }
                elseif ($path -like "*/$Asset.sha256") { $bytes = [Text.Encoding]::ASCII.GetBytes("$Hash  $Asset`n") }
                elseif ($path -like "*/$Asset") { $bytes = [IO.File]::ReadAllBytes($File) }
                else { $bytes = $null; $c.Response.StatusCode = 404 }
                if ($bytes) { $c.Response.ContentLength64 = $bytes.Length; $c.Response.OutputStream.Write($bytes, 0, $bytes.Length) }
                "$($c.Request.UserAgent.Split(' ')[0]) GET $path $($c.Response.StatusCode)"
                $c.Response.Close()
            } catch { "GET $path $($_.Exception.Message)" }
        }
    }
    if (-not (Wait-Until { (Receive-Job $script:Feed.Job -Keep) -contains "listening" } 60)) { throw "the test feed did not start: $(Receive-Job $script:Feed.Job 2>&1)" }
}

# Windows has no command to pin a program. A taskbar layout by policy does it, and only here: the machine is thrown away.
function Set-TaskbarPin([string]$LinkFile) {
    $layout = Join-Path $env:TEMP "taskbar.xml"
    [IO.File]::WriteAllText($layout, @"
<?xml version="1.0" encoding="utf-8"?>
<LayoutModificationTemplate xmlns="http://schemas.microsoft.com/Start/2014/LayoutModification" xmlns:defaultlayout="http://schemas.microsoft.com/Start/2014/FullDefaultLayout" xmlns:start="http://schemas.microsoft.com/Start/2014/StartLayout" xmlns:taskbar="http://schemas.microsoft.com/Start/2014/TaskbarLayout" Version="1">
  <CustomTaskbarLayoutCollection PinListPlacement="Replace"><defaultlayout:TaskbarLayout><taskbar:TaskbarPinList>
    <taskbar:DesktopApp DesktopApplicationLinkPath="$LinkFile" />
  </taskbar:TaskbarPinList></defaultlayout:TaskbarLayout></CustomTaskbarLayoutCollection>
</LayoutModificationTemplate>
"@)
    $key = "HKCU:\Software\Policies\Microsoft\Windows\Explorer"
    New-Item -Path $key -Force | Out-Null
    Set-ItemProperty -Path $key -Name StartLayoutFile -Value $layout -Type ExpandString
    Set-ItemProperty -Path $key -Name LockedStartLayout -Value 1 -Type DWord
    Get-Process explorer -ErrorAction SilentlyContinue | Stop-Process -Force
    if (-not (Wait-Until { Get-Process explorer -ErrorAction SilentlyContinue } 10)) { Start-Process explorer.exe }
}

function Stop-Feed {
    if (-not $script:Feed) { return }
    [IO.File]::WriteAllText($HostsFile, $script:Feed.Hosts)
    if ($script:Feed.Job) { Remove-Job $script:Feed.Job -Force }
    & netsh http delete sslcert ipport=127.0.0.1:443 | Out-Null
    foreach ($store in "Root", "My") {
        Get-ChildItem "Cert:\LocalMachine\$store" | Where-Object { $_.Thumbprint -eq $script:Feed.Cert.Thumbprint } | Remove-Item -Force
    }
    & ipconfig /flushdns | Out-Null
}

# With the mouse: the menu takes no keyboard focus, and a row that only UI Automation selects does not change the page.
function Open-AboutPage {
    foreach ($try in 1..5) {
        $row = Find-Element "About" "ListItem"
        [void][Win]::SetForegroundWindow((Get-AppWindow).MainWindowHandle)
        Start-Sleep -Milliseconds 300
        $box = $row.Current.BoundingRectangle
        [Win]::ClickAt([int]($box.X + $box.Width / 2), [int]($box.Y + $box.Height / 2))
        try { [void](Find-Element "Check for updates" "Button" 4); return } catch { Write-Verbose "once more" }
    }
    throw "the About page does not open"
}

function Find-Element([string]$Like, [string]$Type, [int]$Seconds = 30) {
    $script:Element = $null
    $kind = New-Object Windows.Automation.PropertyCondition ([Windows.Automation.AutomationElement]::ControlTypeProperty),
        ([Windows.Automation.ControlType]::$Type)
    [void](Wait-Until {
        $p = Get-AppWindow
        if (-not $p) { return $false }
        try {
            $window = [Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
            foreach ($e in $window.FindAll([Windows.Automation.TreeScope]::Descendants, $kind)) {
                if ($e.Current.Name -like $Like -and $e.Current.IsEnabled) { $script:Element = $e; return $true }
            }
        } catch { Write-Verbose "window changed while reading: $($_.Exception.Message)" }
        return $false
    } $Seconds)
    if (-not $script:Element) { throw "the app shows no $Type '$Like'" }
    return $script:Element
}

# --- the cases ------------------------------------------------------------------------------------------------
$started = Get-Date
try {
    $OldSetup = (Resolve-Path -LiteralPath $OldSetup).Path
    $hash = (Get-FileHash -LiteralPath $OldSetup -Algorithm SHA256).Hash
    if ($hash -ne $OldSha256) { throw "$OldSetup has another SHA-256 than expected: $hash" }
    # Local copies: starting a program from a mapped folder can ask for confirmation.
    $local = Join-Path $env:TEMP "mat-upgrade-setups"
    New-Item -ItemType Directory -Force -Path $local | Out-Null
    $NewSetup = (Resolve-Path -LiteralPath $NewSetup).Path
    Copy-Item -LiteralPath $OldSetup -Destination (Join-Path $local "old.exe") -Force
    Copy-Item -LiteralPath $NewSetup -Destination (Join-Path $local "new.exe") -Force
    $OldSetup = Join-Path $local "old.exe"; $NewSetup = Join-Path $local "new.exe"
    Unblock-File -LiteralPath $OldSetup, $NewSetup
    $OldVersion = (Get-Item -LiteralPath $OldSetup).VersionInfo.ProductVersion.Trim()
    $Version = (Get-Item -LiteralPath $NewSetup).VersionInfo.ProductVersion.Trim()
    $OldLabel = (Get-Item -LiteralPath $OldSetup).VersionInfo.ProductName.Trim()  # the old name up to 1.0.3
    $OldIsNamed = $OldLabel -eq $Name  # from 1.0.4 on, the shortcuts of the old version have the new name too
    $os = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    Write-Result "$OldLabel $OldVersion ($($hash.ToLowerInvariant()))"
    Write-Result "$Name $Version ($((Get-FileHash -LiteralPath $NewSetup -Algorithm SHA256).Hash.ToLowerInvariant()))"
    Write-Result "Windows build $($os.CurrentBuild).$($os.UBR), $(if ($sandbox) { 'Windows Sandbox' } else { 'GitHub Actions' })"
    Remove-Item Env:GITHUB_TOKEN, Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue  # the app must run as for a user

    New-Item -ItemType Directory -Force -Path $Videos | Out-Null
    [IO.File]::WriteAllText((Join-Path $Videos "holiday.mp4"), "a video of the user")

    Invoke-Case "a" "silent update as the app does it, with a desktop icon, while the app is open" {
        Install-Silent $OldSetup @("/TASKS=desktopicon")
        Test-Installed $OldVersion $DefaultDir $OldLabel $OldLabel $OldLabel
        Initialize-App $DefaultDir $OldLabel
        Set-UserData
        $before = Get-UserData; $keys = Get-SettingKeys; $logStart = Get-LogStart
        [void][Diagnostics.Process]::Start((Join-Path $DefaultDir $ExeName))
        [void](Wait-AppWindow)
        Save-Picture "a-before"
        Invoke-Setup $NewSetup $UpdateArgs
        Test-Restarted $Version
        Test-Installed $Version $DefaultDir $Name $Name
        Save-Picture "a-app"
        Close-App
        Check "settings, engines and videos are unchanged" ((Get-UserData $keys) -eq $before)
        Check "the log goes on in the same file" ((Get-LogStart) -eq $logStart)
        if ($Pictures) {
            $Shell.MinimizeAll(); Start-Sleep -Seconds 1; Save-Picture "a-desktop"
            Start-Process explorer.exe "`"$Programs`""; [void](Wait-Until { @($Shell.Windows()).Count -gt 0 } 20); Start-Sleep -Seconds 2; Save-Picture "a-start-menu-folder"
            $Shell.Windows() | ForEach-Object { $_.Quit() }
            [Windows.Forms.SendKeys]::SendWait("^{ESC}"); Start-Sleep -Seconds 3
            [Windows.Forms.SendKeys]::SendWait("$Name"); Start-Sleep -Seconds 6; Save-Picture "a-start-menu"
            [Windows.Forms.SendKeys]::SendWait("{ESC}")
            Start-Process appwiz.cpl; Start-Sleep -Seconds 4; Save-Picture "a-apps-list-control-panel"
            $Shell.Windows() | ForEach-Object { $_.Quit() }
            try { Start-Process "ms-settings:appsfeatures"; Start-Sleep -Seconds 8; Save-Picture "a-apps-list" } catch { Write-Result "       no Settings app here" }
            Get-Process SystemSettings -ErrorAction SilentlyContinue | Stop-Process -Force
        }
        Start-Step "the new version once more over itself"
        Invoke-Update
        Test-Installed $Version $DefaultDir $Name $Name
        Test-Uninstall $DefaultDir
        Check "settings, engines and videos are unchanged" ((Get-UserData $keys) -eq $before)
    }

    Invoke-Case "b1" "update without a desktop icon, in a folder of the user with Vietnamese letters" {
        $custom = Join-Path $env:SystemDrive ("T" + [char]0x1EA3 + "i v" + [char]0x1EC1 + "\App")
        Install-Silent $OldSetup @("/DIR=$custom", "/TASKS=")
        Initialize-App $custom $OldLabel
        Invoke-Update
        Test-Installed $Version $custom $Name ""
        Test-Uninstall $custom -Purge
    }

    Invoke-Case "b2" "update after the user deleted the desktop icon" {
        Install-Silent $OldSetup @("/TASKS=desktopicon")
        Remove-Item -LiteralPath (Join-Path $Desktop "$OldLabel.lnk")
        foreach ($n in 1, 2) {
            Invoke-Update
            Test-Installed $Version $DefaultDir $Name ""
        }
        Test-Uninstall $DefaultDir
    }

    Invoke-Case "c1" "the user has own shortcuts '$Name' before the update" {
        if ($OldIsNamed) {
            # Ours are called '$Name' already: the user's own can only be there too if they came first,
            # then the old Setup gave ours the second name.
            New-UserShortcut $Desktop; New-UserShortcut $Programs
            Install-Silent $OldSetup @("/TASKS=desktopicon")
            Test-Installed $OldVersion $DefaultDir $SecondName $SecondName $OldLabel
        } else {
            Install-Silent $OldSetup @("/TASKS=desktopicon")
            New-UserShortcut $Desktop; New-UserShortcut $Programs
        }
        foreach ($n in 1, 2) {
            Invoke-Update
            Test-Installed $Version $DefaultDir $SecondName $SecondName
        }
        if ($Pictures) { Close-App; $Shell.MinimizeAll(); Save-Picture "c1-desktop" }
        Start-Step "the new version over itself after the user removed the own shortcuts"
        Remove-UserShortcuts
        Invoke-Update
        Test-Installed $Version $DefaultDir $Name $Name
        Test-Uninstall $DefaultDir
    }

    Invoke-Case "c2" "the user replaces our shortcuts with own ones after the installation" {
        Install-Silent $NewSetup @("/TASKS=desktopicon")
        Test-Installed $Version $DefaultDir $Name $Name
        foreach ($folder in @($Desktop, $Programs)) {
            Remove-Item -LiteralPath (Join-Path $folder "$Name.lnk")
            New-UserShortcut $folder
        }
        Test-Uninstall $DefaultDir
    }

    foreach ($kind in "url", "pif") {
        Invoke-Case $(if ($kind -eq "url") { "c3" } else { "c4" }) "the user has '$Name.$kind' on the desktop and in the Start menu" {
            Install-Silent $OldSetup @("/TASKS=desktopicon")
            New-UserShortcut $Desktop "$Name.$kind"; New-UserShortcut $Programs "$Name.$kind"
            foreach ($n in 1, 2) {
                Invoke-Update
                Test-Installed $Version $DefaultDir $SecondName $SecondName
            }
            Test-Uninstall $DefaultDir
        }
    }

    Invoke-Case "c5" "both names belong to the user" {
        if ($OldIsNamed) {
            # As in c1: the user's files come first, so the old version has no shortcut at all, nor the new one.
            foreach ($folder in @($Desktop, $Programs)) { New-UserShortcut $folder; New-UserShortcut $folder "$SecondName.url" }
            Install-Silent $OldSetup @("/TASKS=desktopicon")
            Test-Installed $OldVersion $DefaultDir "" "" $OldLabel
            $kept = ""
        } else {
            # The shortcuts under the old name stay: there is no free name for new ones.
            Install-Silent $OldSetup @("/TASKS=desktopicon")
            foreach ($folder in @($Desktop, $Programs)) { New-UserShortcut $folder; New-UserShortcut $folder "$SecondName.url" }
            $kept = $OldLabel
        }
        Invoke-Update
        Test-Installed $Version $DefaultDir $kept $kept
        Test-Uninstall $DefaultDir
        Start-Step "new installation"
        Install-Silent $NewSetup @("/TASKS=desktopicon")
        Test-Installed $Version $DefaultDir "" ""
        Test-Uninstall $DefaultDir
    }

    if ($Wizard) {
        # Built from code points: Windows PowerShell 5.1 reads a script without BOM as ANSI.
        $viInstall = "C" + [char]0xE0 + "i " + [char]0x111 + [char]0x1EB7 + "t"
        $en = "Next", "Install", "Finish", "OK"
        $vi = ("Ti" + [char]0x1EBF + "p"), $viInstall, ("Ho" + [char]0xE0 + "n t" + [char]0x1EA5 + "t"), "OK"
        Invoke-Case "d" "the normal Setup and uninstaller" {
            Remove-AppData
            Start-Step "new installation, English"
            Test-Wizard "english" $en "Setup - $Name" @("/MERGETASKS=desktopicon")
            Test-Restarted $Version
            Test-Installed $Version $DefaultDir $Name $Name
            Close-App
            Start-Step "over the same version, Vietnamese"
            Test-Wizard "vietnamese" $vi "$viInstall - $Name"
            Test-Restarted $Version
            Test-Installed $Version $DefaultDir $Name $Name
            Start-Step "uninstall, Vietnamese"
            Test-UninstallWindows "vietnamese" @("Yes", "OK")
            Start-Step "uninstall, English"
            Install-Silent $NewSetup @("/LANG=english", "/TASKS=desktopicon")
            Test-UninstallWindows "english" @("Yes", "OK")
        }
    }

    if ($sandbox) {
        Invoke-Case "p" "the app is pinned to the taskbar under its old name" {
            Install-Silent $OldSetup @("/TASKS=desktopicon")
            $pinned = Join-Path $env:APPDATA "Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar"
            $pins = { @(Get-ChildItem -LiteralPath $pinned -Filter "*.lnk" -ErrorAction SilentlyContinue | Where-Object { (Get-Target $_.FullName) -like "*\$ExeName" }) }
            Set-TaskbarPin (Join-Path $Programs "$OldLabel.lnk")
            if (-not (Wait-Until { @(& $pins).Count -gt 0 } 60)) { Write-Result "       not tested: Windows did not accept the pin"; return }
            Write-Result "       pinned as: $((& $pins).BaseName)"
            Save-Picture "p-before"
            Invoke-Update
            Save-Picture "p-after"
            Close-App
            $left = & $pins
            Write-Result "       after the update: $(if ($left) { $left.BaseName } else { 'no pin' })"
            if ($left) {
                Start-Process -FilePath $left[0].FullName
                Test-Restarted $Version
            }
            Test-Uninstall $DefaultDir
            Write-Result "       after the uninstallation: $(if (& $pins) { (& $pins).BaseName } else { 'no pin' })"
        }
    }

    Invoke-Case "f" "the updater inside the installed $OldVersion, against a local copy of the release page" {
        Install-Silent $OldSetup @("/TASKS=desktopicon")
        Initialize-App $DefaultDir $OldLabel
        Set-UserData
        $before = Get-UserData; $keys = Get-SettingKeys
        try {
            Start-Feed $Version
            [void][Diagnostics.Process]::Start((Join-Path $DefaultDir $ExeName))
            [void](Wait-AppWindow)
            Open-AboutPage
            (Find-Element "Check for updates" "Button").GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
            $install = Find-Element "Download*install" "Button" 60
            Check "the old app offers the update" $true $install.Current.Name
            Save-Picture "f-update-offered"
            $install.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
            $updated = Wait-Until { @(Get-AppEntries | Where-Object { $_.GetValue("DisplayVersion") -eq $Version }).Count -eq 1 -and -not (Get-Process -Name "Multimedia-Auto-Tool-Setup-*" -ErrorAction SilentlyContinue) } 400
            Check "it downloads, verifies and installs the update by itself" $updated
            Test-Restarted $Version
            Save-Picture "f-updated"
            Test-Installed $Version $DefaultDir $Name $Name
            $setups = { @(Get-ChildItem -LiteralPath (Join-Path $DataDir "tmp") -Filter "*Setup*" -ErrorAction SilentlyContinue).Count }
            Check "the new app removes the downloaded Setup" (Wait-Until { (& $setups) -eq 0 } 60)
            Close-App
            Check "settings, engines and videos are unchanged" ((Get-UserData $keys) -eq $before)
            $asked = @(Receive-Job $script:Feed.Job -Keep | Where-Object { $_ -match " GET " })
            $asked | Select-Object -Unique | ForEach-Object { Write-Result "       $_" }
            Check "the request came from the old version" (@($asked | Where-Object { $_ -like "MultimediaAutoTool/$OldVersion GET */releases/latest 200" }).Count -gt 0)
        } finally { Stop-Feed }
        Test-Uninstall $DefaultDir -Purge
    }
} catch {
    Check "the test ran to its end" $false "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
} finally {
    Copy-Item -LiteralPath (Join-Path $DataDir "logs\app.log") -Destination $OutDir -ErrorAction SilentlyContinue
    Write-Result ("{0} of {1} checks passed in {2:N0} s" -f ($script:Total - $script:Failed), $script:Total, ((Get-Date) - $started).TotalSeconds)
    Write-Result $(if ($script:Failed) { "FAILED" } else { "PASSED" })
}
exit [int]($script:Failed -gt 0)

<#
.SYNOPSIS
    Build Multimedia Auto Tool: version -> (engines) -> PyInstaller -> Inno Setup -> portable zip -> SHA-256.

.DESCRIPTION
    All heavy I/O happens on a local drive (-WorkRoot, default %LOCALAPPDATA%\mat-build) because the
    repository may live on Google Drive (slow, files get locked). Only the final artifacts are copied
    to -DistDir (default <repo>\dist), where they replace those of an earlier build:
        Multimedia-Auto-Tool-Setup-<ver>.exe        (+ .sha256)
        Multimedia-Auto-Tool-<ver>-portable.zip     (+ .sha256)
        ffmpeg-source-<commit>.tar.gz               (+ .sha256, only with -WithFfmpegSource)
    The script stops at the first failing step (ErrorActionPreference=Stop + $LASTEXITCODE checks).

.PARAMETER FetchEngines
    Run scripts\fetch_engines.py first (downloads yt-dlp / ffmpeg / ffprobe / deno into build\engines).
    Without it, build\engines must already contain the four executables.
.PARAMETER WithFfmpegSource
    Also download the FFmpeg source tarball of the bundled ffmpeg.exe commit (GPL-3.0 corresponding
    source) into dist\ffmpeg-source-<commit>.tar.gz (+ .sha256) and say so in THIRD-PARTY-NOTICES.md.
    Off by default (network + ~20 MB); release.yml always passes it.
.PARAMETER RunTests
    Run "pytest -q" before building.
.PARAMETER Python
    Python interpreter. Default: <repo>\.venv\Scripts\python.exe if present, else "python" on PATH.
.PARAMETER ISCC
    Path to ISCC.exe. Default: PATH, then the usual Inno Setup 6 install folders.
.PARAMETER WorkRoot
    Local scratch folder (PyInstaller work/dist, installer output, zip staging).
.PARAMETER DistDir
    Folder for the final artifacts. Name another one for a trial build, to keep the files in <repo>\dist.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build.ps1
.EXAMPLE
    pwsh scripts/build.ps1 -FetchEngines -RunTests
#>
[CmdletBinding()]
param(
    [switch]$FetchEngines,
    [switch]$RunTests,
    [switch]$WithFfmpegSource,
    [string]$Python = "",
    [string]$ISCC = "",
    [string]$WorkRoot = (Join-Path $env:LOCALAPPDATA "mat-build"),
    [string]$DistDir = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Repo = Split-Path -Parent $PSScriptRoot
$Version = (Get-Content -Raw -LiteralPath (Join-Path $Repo "VERSION")).Trim()
# Numeric part for Windows version resources (1.1.0-rc.1 -> 1.1.0); setup.iss VersionInfoVersion needs it.
if ($Version -notmatch '^(\d+\.\d+\.\d+)') { throw "VERSION '$Version' does not start with x.y.z" }
$VersionNum = $Matches[1]
$EnginesSrc = Join-Path $Repo "build\engines"
if (-not $DistDir) { $DistDir = Join-Path $Repo "dist" }
$EngineFiles = @("yt-dlp.exe", "ffmpeg.exe", "ffprobe.exe", "deno.exe")
$SetupName = "Multimedia-Auto-Tool-Setup-$Version.exe"
$ZipName = "Multimedia-Auto-Tool-$Version-portable.zip"
$AppFolder = "MultimediaAutoTool"          # PyInstaller COLLECT name (installer/mat.spec)
$PortableFolder = "Multimedia Auto Tool"   # top folder inside the portable zip

# pip on Google Drive / behind HTTPS-scanning antivirus: use the OS trust store (ADR-004)
$env:PIP_USE_FEATURE = "truststore"
$env:PYTHONUTF8 = "1"

$script:Timings = [ordered]@{}

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Invoke-Step([string]$Name, [scriptblock]$Body) {
    Write-Step $Name
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    & $Body
    $sw.Stop()
    $script:Timings[$Name] = $sw.Elapsed
    Write-Host ("    done in {0:N1}s" -f $sw.Elapsed.TotalSeconds) -ForegroundColor DarkGray
}

function Invoke-Native {
    <# Run a native command; stream its output; throw on non-zero exit.
       stderr is merged and stringified so Windows PowerShell 5.1 does not turn tool chatter
       (PyInstaller logs to stderr) into terminating NativeCommandErrors. #>
    param([Parameter(Mandatory)][string]$Exe, [string[]]$Arguments = @())
    Write-Host ("    > {0} {1}" -f $Exe, ($Arguments -join " ")) -ForegroundColor DarkGray
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object { Write-Host "    $_" }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) { throw "'$Exe' failed with exit code $code" }
}

function Resolve-Python {
    if ($Python) { return $Python }
    $venv = Join-Path $Repo ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venv) { return $venv }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "Python not found. Pass -Python <path>."
}

function Resolve-ISCC {
    if ($ISCC) {
        if (-not (Test-Path -LiteralPath $ISCC)) { throw "ISCC not found at $ISCC" }
        return $ISCC
    }
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { return $c } }
    throw "Inno Setup 6 (ISCC.exe) not found. Install it (winget install JRSoftware.InnoSetup) or pass -ISCC."
}

function Write-Sha256File([string]$Path) {
    $hash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    $name = Split-Path -Leaf $Path
    # sha256sum format, LF, no BOM: "<hex>  <file>"
    [System.IO.File]::WriteAllText("$Path.sha256", "$hash  $name`n", (New-Object System.Text.UTF8Encoding($false)))
    return $hash
}

function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return "{0:N2} GB" -f ($Bytes / 1GB) }
    if ($Bytes -ge 1MB) { return "{0:N1} MB" -f ($Bytes / 1MB) }
    return "{0:N0} KB" -f ($Bytes / 1KB)
}

$total = [System.Diagnostics.Stopwatch]::StartNew()
try {
    $py = Resolve-Python
    $iscc = Resolve-ISCC
    Write-Host "Multimedia Auto Tool $Version"
    Write-Host "  repo     : $Repo"
    Write-Host "  python   : $py"
    Write-Host "  iscc     : $iscc"
    Write-Host "  workroot : $WorkRoot"

    $Work = Join-Path $WorkRoot "work"
    $PyiDist = Join-Path $WorkRoot "dist"
    $Out = Join-Path $WorkRoot "out"
    $EnginesLocal = Join-Path $WorkRoot "engines"
    $LicensesLocal = Join-Path $WorkRoot "licenses"
    $Staging = Join-Path $WorkRoot "portable"

    Invoke-Step "Generate src/mat/_version.py" {
        Invoke-Native $py @((Join-Path $Repo "scripts\gen_version.py"))
    }

    if ($RunTests) {
        Invoke-Step "Run tests" {
            $env:QT_QPA_PLATFORM = "offscreen"
            Push-Location $Repo
            try { Invoke-Native $py @("-m", "pytest", "-q") } finally { Pop-Location }
        }
    }

    if ($FetchEngines) {
        Invoke-Step "Fetch engines" {
            Invoke-Native $py @((Join-Path $Repo "scripts\fetch_engines.py"))
        }
    }

    Invoke-Step "Stage engines on local disk" {
        $missing = @($EngineFiles | Where-Object { -not (Test-Path -LiteralPath (Join-Path $EnginesSrc $_)) })
        if ($missing.Count -gt 0) {
            throw "Missing in ${EnginesSrc}: $($missing -join ', '). Run with -FetchEngines."
        }
        New-Item -ItemType Directory -Force -Path $EnginesLocal | Out-Null
        foreach ($f in $EngineFiles + @("versions.json")) {
            $src = Join-Path $EnginesSrc $f
            if (-not (Test-Path -LiteralPath $src)) { continue }
            $dst = Join-Path $EnginesLocal $f
            $same = (Test-Path -LiteralPath $dst) -and
                    ((Get-Item -LiteralPath $dst).Length -eq (Get-Item -LiteralPath $src).Length) -and
                    ((Get-Item -LiteralPath $dst).LastWriteTimeUtc -eq (Get-Item -LiteralPath $src).LastWriteTimeUtc)
            if (-not $same) { Copy-Item -LiteralPath $src -Destination $dst -Force }
        }
    }

    $FfmpegSrcDir = Join-Path $WorkRoot "ffmpeg-source"
    $FfmpegSrcName = ""
    if ($WithFfmpegSource) {
        Invoke-Step "FFmpeg source tarball (GPL)" {
            Invoke-Native $py @((Join-Path $Repo "scripts\fetch_ffmpeg_source.py"), "--engines", $EnginesLocal, "--out", $FfmpegSrcDir)
            $tar = @(Get-ChildItem -LiteralPath $FfmpegSrcDir -Filter "ffmpeg-source-*.tar.gz")
            if ($tar.Count -ne 1) { throw "expected one ffmpeg-source-*.tar.gz in $FfmpegSrcDir, found $($tar.Count)" }
            $script:FfmpegSrcName = $tar[0].Name
        }
        $FfmpegSrcName = $script:FfmpegSrcName
    }

    Invoke-Step "Stage licenses + THIRD-PARTY-NOTICES.md" {
        # installer\licenses + repo LICENSE, notices rendered with the bundled Python/package versions
        # and the engine versions in versions.json. Shipped as <app>\licenses (Setup and portable zip).
        $noticeArgs = @((Join-Path $Repo "scripts\gen_notices.py"), "--out", $LicensesLocal, "--engines", $EnginesLocal)
        if ($FfmpegSrcName) { $noticeArgs += @("--ffmpeg-source", $FfmpegSrcName) }
        Invoke-Native $py $noticeArgs
    }

    Invoke-Step "PyInstaller" {
        foreach ($d in @($Work, $PyiDist)) {
            if (Test-Path -LiteralPath $d) { Remove-Item -LiteralPath $d -Recurse -Force }
        }
        Push-Location $Repo
        try {
            Invoke-Native $py @("-m", "PyInstaller", (Join-Path $Repo "installer\mat.spec"),
                "--noconfirm", "--clean", "--log-level", "WARN",
                "--workpath", $Work, "--distpath", $PyiDist)
        } finally { Pop-Location }
        $exe = Join-Path $PyiDist "$AppFolder\$AppFolder.exe"
        if (-not (Test-Path -LiteralPath $exe)) { throw "PyInstaller output missing: $exe" }

        # Every module under src\mat must be in the bundle (some are imported dynamically).
        $toc = Get-Content -Raw -LiteralPath (Join-Path $Work "mat\PYZ-00.toc")
        $srcRoot = Join-Path $Repo "src"
        $missingMods = @()
        Get-ChildItem -LiteralPath (Join-Path $srcRoot "mat") -Recurse -Filter "*.py" |
            Where-Object { $_.FullName -notmatch "\\__pycache__\\" -and $_.Name -ne "__main__.py" -and
                           $_.FullName -notmatch "\\mat\\resources\\" } |
            ForEach-Object {
                $rel = $_.FullName.Substring($srcRoot.Length + 1) -replace "\.py$", "" -replace "\\__init__$", ""
                $mod = $rel -replace "\\", "."
                if ($toc -notmatch ("'" + [regex]::Escape($mod) + "'")) { $missingMods += $mod }
            }
        if ($missingMods.Count -gt 0) { throw "modules missing from the bundle: $($missingMods -join ', ')" }
        Write-Host "    bundle contains every mat.* module"
    }

    Invoke-Step "yt-dlp plugins in the bundle" {
        # Data files read by yt-dlp.exe, not modules of the app: nothing above notices a missing or broken one.
        Invoke-Native $py @((Join-Path $Repo "scripts\check_plugins.py"), (Join-Path $PyiDist $AppFolder),
            "--ytdlp", (Join-Path $EnginesLocal "yt-dlp.exe"), "--deno", (Join-Path $EnginesLocal "deno.exe"))
    }

    Invoke-Step "Inno Setup" {
        if (Test-Path -LiteralPath $Out) { Remove-Item -LiteralPath $Out -Recurse -Force }
        New-Item -ItemType Directory -Force -Path $Out | Out-Null
        Invoke-Native $iscc @("/Qp",
            "/DAppVersion=$Version",
            "/DAppVersionNum=$VersionNum",
            "/DSourceDir=$(Join-Path $PyiDist $AppFolder)",
            "/DEnginesDir=$EnginesLocal",
            "/DLicensesDir=$LicensesLocal",
            "/DOutputDir=$Out",
            (Join-Path $Repo "installer\setup.iss"))
        if (-not (Test-Path -LiteralPath (Join-Path $Out $SetupName))) { throw "ISCC did not produce $SetupName" }
    }

    Invoke-Step "Portable zip" {
        if (Test-Path -LiteralPath $Staging) { Remove-Item -LiteralPath $Staging -Recurse -Force }
        $root = Join-Path $Staging $PortableFolder
        New-Item -ItemType Directory -Force -Path $root | Out-Null
        Copy-Item -Path (Join-Path $PyiDist "$AppFolder\*") -Destination $root -Recurse -Force
        $eng = Join-Path $root "engines"
        New-Item -ItemType Directory -Force -Path $eng | Out-Null
        Copy-Item -Path (Join-Path $EnginesLocal "*") -Destination $eng -Force
        Copy-Item -LiteralPath $LicensesLocal -Destination (Join-Path $root "licenses") -Recurse -Force
        # Marker read by mat.core.updater.is_portable(): "Download & install" opens the release page
        # instead of running Setup.exe. Setup never installs this file.
        $marker = "Portable copy of Download $Version.`r`n" +
                  "This file tells the app not to run Setup.exe for updates. Do not delete it.`r`n"
        [System.IO.File]::WriteAllText((Join-Path $root "portable.txt"), $marker, (New-Object System.Text.ASCIIEncoding))
        # Python zipfile, not Compress-Archive / ZipFile.CreateFromDirectory: Windows PowerShell 5.1
        # (.NET Framework) writes "\" in entry names, against the ZIP spec. The script re-reads the zip
        # (CRC of every entry) and fails on any "\" in a name or a missing required file.
        $zip = Join-Path $Out $ZipName
        if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
        Invoke-Native $py @((Join-Path $Repo "scripts\make_portable_zip.py"), $root, $zip, "--require",
            "$AppFolder.exe", "portable.txt", "licenses/THIRD-PARTY-NOTICES.md", "licenses/GPL-3.0.txt",
            "engines/ffmpeg.exe", "engines/yt-dlp.exe", "engines/deno.exe", "engines/ffprobe.exe")
        Invoke-Native $py @((Join-Path $Repo "scripts\check_plugins.py"), $zip)
    }

    Invoke-Step "SHA-256 + copy to dist/" {
        foreach ($f in @($SetupName, $ZipName)) { Write-Sha256File (Join-Path $Out $f) | Out-Null }
        New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
        Get-ChildItem -LiteralPath $DistDir -Filter "Multimedia-Auto-Tool-*" | Remove-Item -Force
        Get-ChildItem -LiteralPath $DistDir -Filter "ffmpeg-source-*" | Remove-Item -Force
        foreach ($f in @($SetupName, "$SetupName.sha256", $ZipName, "$ZipName.sha256")) {
            Copy-Item -LiteralPath (Join-Path $Out $f) -Destination $DistDir -Force
        }
        $verify = @($SetupName, $ZipName)
        if ($FfmpegSrcName) {
            foreach ($f in @($FfmpegSrcName, "$FfmpegSrcName.sha256")) {
                Copy-Item -LiteralPath (Join-Path $FfmpegSrcDir $f) -Destination $DistDir -Force
            }
            $verify += $FfmpegSrcName
        }
        # verify the copies on the (possibly slow / synced) repo drive
        foreach ($f in $verify) {
            $expected = ((Get-Content -Raw -LiteralPath (Join-Path $DistDir "$f.sha256")) -split "\s+")[0]
            $actual = (Get-FileHash -LiteralPath (Join-Path $DistDir $f) -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($expected -ne $actual) { throw "checksum mismatch after copy: $f" }
        }
    }

    $total.Stop()
    Write-Host ""
    Write-Host "Artifacts in ${DistDir}:" -ForegroundColor Green
    Get-ChildItem -LiteralPath $DistDir | Where-Object { $_.Name -like "Multimedia-Auto-Tool-*" -or $_.Name -like "ffmpeg-source-*" } |
        Sort-Object Name | ForEach-Object {
        Write-Host ("  {0,-48} {1,10}" -f $_.Name, (Format-Size $_.Length))
    }
    Write-Host ""
    Write-Host "Timings:"
    foreach ($k in $script:Timings.Keys) { Write-Host ("  {0,-34} {1,7:N1}s" -f $k, $script:Timings[$k].TotalSeconds) }
    Write-Host ("  {0,-34} {1,7:N1}s" -f "TOTAL", $total.Elapsed.TotalSeconds)
    exit 0
}
catch {
    Write-Host ""
    Write-Host "BUILD FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

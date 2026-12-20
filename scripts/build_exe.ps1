#requires -Version 5.1
<#
.SYNOPSIS
    Build dist\pddbot.exe (PyInstaller onefile + windowed) for pddbot.

.DESCRIPTION
    Repeatable build script. It:
      1. verifies .venv\Scripts\python.exe exists;
      2. makes sure PyInstaller (requirements-build.txt) is installed (installs via uv if missing);
      3. cleans build\pyinstaller and the previous dist\pddbot.exe;
      4. runs `python -m PyInstaller --noconfirm --clean pddbot.spec`;
      5. records exe size / SHA256 / build seconds into dist\BUILD_INFO.json.

    The build excludes local data (.env, db\*.db, storage_state.json, logs, captures, .venv, tests)
    by construction -- only assets\, the app code and installed dependencies are bundled.

.PARAMETER InstallDeps
    Force reinstall of requirements-build.txt before building.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
#>
[CmdletBinding()]
param(
    [switch]$InstallDeps
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $ProjectRoot

$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$Spec = Join-Path $ProjectRoot 'pddbot.spec'
$DistDir = Join-Path $ProjectRoot 'dist'
$ExePath = Join-Path $DistDir 'pddbot.exe'
$WorkRoot = Join-Path $ProjectRoot 'build'
$WorkDir = Join-Path $WorkRoot 'pyinstaller'
$BuildInfo = Join-Path $DistDir 'BUILD_INFO.json'
$ReqBuild = Join-Path $ProjectRoot 'requirements-build.txt'

function Write-Step([string]$msg) { Write-Host "==> $msg" }

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Python not found: $Python  (create the venv first: uv venv --python 3.11)"
}
if (-not (Test-Path -LiteralPath $Spec)) {
    throw "Spec not found: $Spec"
}

# --- locate uv (only needed when PyInstaller has to be installed) ---
function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        (Join-Path $env:APPDATA 'Python\Python312\Scripts\uv.exe'),
        (Join-Path $env:USERPROFILE '.local\bin\uv.exe'),
        (Join-Path $env:USERPROFILE '.cargo\bin\uv.exe')
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { return $c }
    }
    return $null
}

function Install-BuildDeps {
    $uv = Find-Uv
    if (-not $uv) {
        throw "PyInstaller missing and uv not found. Install uv or run: .venv\Scripts\python.exe -m pip install -r requirements-build.txt"
    }
    Write-Step "installing build deps from requirements-build.txt via uv"
    & $uv pip install --python $Python -r $ReqBuild
    if ($LASTEXITCODE -ne 0) {
        Write-Step "mirror install failed (exit $LASTEXITCODE); retrying with https://pypi.org/simple"
        & $uv pip install --python $Python -r $ReqBuild --default-index https://pypi.org/simple
        if ($LASTEXITCODE -ne 0) { throw "uv pip install failed (exit $LASTEXITCODE)" }
    }
}

# --- 1. PyInstaller present? ---
$pyiVersion = $null
try {
    $pyiVersion = (& $Python -c "import PyInstaller; print(PyInstaller.__version__)" 2>$null | Select-Object -First 1)
} catch { $pyiVersion = $null }
if ($InstallDeps -or -not $pyiVersion) {
    Install-BuildDeps
    $pyiVersion = (& $Python -c "import PyInstaller; print(PyInstaller.__version__)" | Select-Object -First 1)
}
if (-not $pyiVersion) { throw "PyInstaller is still unavailable after install attempt" }
Write-Step "PyInstaller $pyiVersion / $(& $Python --version 2>&1)"

# --- 2. clean previous build outputs (only paths inside this project) ---
if (Test-Path -LiteralPath $WorkDir) {
    $resolvedWork = (Resolve-Path -LiteralPath $WorkDir).Path
    if (-not $resolvedWork.StartsWith($ProjectRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove path outside project: $resolvedWork"
    }
    Remove-Item -LiteralPath $resolvedWork -Recurse -Force
}
if (Test-Path -LiteralPath $ExePath) {
    Remove-Item -LiteralPath $ExePath -Force
}
if (-not (Test-Path -LiteralPath $DistDir)) {
    New-Item -ItemType Directory -Path $DistDir | Out-Null
}
if (-not (Test-Path -LiteralPath $WorkRoot)) {
    New-Item -ItemType Directory -Path $WorkRoot | Out-Null
}

# --- 3. run PyInstaller ---
Write-Step "building onefile/windowed exe (this takes a few minutes)"
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'   # native tools write progress to stderr; do not treat as PowerShell errors
& $Python -m PyInstaller --noconfirm --clean --distpath $DistDir --workpath $WorkDir $Spec
$buildExit = $LASTEXITCODE
$ErrorActionPreference = $prevEap
$sw.Stop()
if ($buildExit -ne 0) {
    throw "PyInstaller failed with exit code $buildExit"
}
if (-not (Test-Path -LiteralPath $ExePath)) {
    throw "Build finished but $ExePath was not produced"
}

# --- 4. record build info ---
$file = Get-Item -LiteralPath $ExePath
$sha = (Get-FileHash -LiteralPath $ExePath -Algorithm SHA256).Hash.ToLowerInvariant()
$info = [ordered]@{
    name           = 'pddbot.exe'
    exe_path       = $ExePath
    size_bytes     = [int64]$file.Length
    size_mb        = [math]::Round($file.Length / 1MB, 2)
    sha256         = $sha
    build_seconds  = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    built_at       = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    pyinstaller    = "$pyiVersion"
    python         = (& $Python --version 2>&1 | Out-String).Trim()
    mode           = 'onefile + windowed'
    spec           = 'pddbot.spec'
}
$info | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $BuildInfo -Encoding UTF8

Write-Host ''
Write-Host 'BUILD OK'
Write-Host ("  exe    : {0}" -f $ExePath)
Write-Host ("  size   : {0} bytes ({1} MB)" -f $info.size_bytes, $info.size_mb)
Write-Host ("  sha256 : {0}" -f $sha)
Write-Host ("  time   : {0} s (PyInstaller {1})" -f $info.build_seconds, $pyiVersion)
Write-Host ("  info   : {0}" -f $BuildInfo)
exit 0

<#
.SYNOPSIS
    Builds the full standalone Windows installer (dist\installer\AstraSetup.exe).
.DESCRIPTION
    1. Builds astra_core + PyInstaller standalone bundle via scripts\build_streaming.ps1
       (unless -SkipBuild is passed).
    2. Compiles scripts\astra_setup.iss with Inno Setup 6 (ISCC.exe) into
       dist\installer\AstraSetup.exe.
#>
[CmdletBinding()]
param(
    [string]$Version = "1.6.0",
    [switch]$SkipBuild,
    [switch]$LiveCheck
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BundleDir = Join-Path $Root "dist\streaming\AstraStandalone"
$IssFile = Join-Path $Root "scripts\astra_setup.iss"
$OutExe = Join-Path $Root "dist\installer\AstraSetup.exe"

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { throw "Missing .venv\Scripts\python.exe" }

if (-not $SkipBuild) {
    & (Join-Path $PSScriptRoot "build_streaming.ps1") -PythonExe $Py -Standalone -TestMode -SyncPrebuilt
    if ($LASTEXITCODE -ne 0) { throw "Standalone build failed with exit code $LASTEXITCODE" }
}

if (-not (Test-Path (Join-Path $BundleDir "AstraStandalone.exe"))) {
    throw "Missing standalone bundle at $BundleDir"
}

Write-Host "==> Verifying standalone bundle integrity" -ForegroundColor Cyan
$CheckArgs = @("-X", "utf8", (Join-Path $PSScriptRoot "check_pc_bundle.py"), $BundleDir)
if ($LiveCheck) { $CheckArgs += "--live" }
& $Py @CheckArgs
if ($LASTEXITCODE -ne 0) { throw "Bundle verification failed with exit code $LASTEXITCODE" }

$IsccCandidates = @(
    (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$Iscc = $IsccCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $Iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found. Install with: winget install JRSoftware.InnoSetup"
}

Write-Host "==> Compiling AstraSetup.exe v$Version with $Iscc" -ForegroundColor Cyan
& $Iscc "/DAppVersion=$Version" "$IssFile"
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutExe)) {
    throw "ISCC failed with exit code $LASTEXITCODE"
}

$Item = Get-Item $OutExe
$Sha = (Get-FileHash $OutExe -Algorithm SHA256).Hash
Write-Host ("==> Ready: {0} ({1:N1} MB)" -f $Item.FullName, ($Item.Length / 1MB)) -ForegroundColor Green
Write-Host "    SHA-256: $Sha" -ForegroundColor Green

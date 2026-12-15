<#
.SYNOPSIS
    Builds the high-performance Rust core engine (astra_core) for Astra Desktop Assistant.
.DESCRIPTION
    Automates compilation of astra_core using cargo with --release profile, verifies
    compiler presence, and asserts that the resulting astra_core.dll (and .pyd) artifact is produced.
.PARAMETER Clean
    Perform cargo clean before building.
.PARAMETER VerboseOutput
    Enable verbose cargo compilation output.
#>
[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$VerboseOutput
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$CoreDir = Join-Path (Split-Path -Parent $ScriptDir) "core"
$CargoToml = Join-Path $CoreDir "Cargo.toml"
$ReleaseTargetDir = Join-Path $CoreDir "target\release"
$DllPath = Join-Path $ReleaseTargetDir "astra_core.dll"
$PydPath = Join-Path $ReleaseTargetDir "astra_core.pyd"

Write-Host "====================================================================" -ForegroundColor Cyan
Write-Host " Astra Desktop Assistant - Low-Level Rust Core Build Automation" -ForegroundColor Cyan
Write-Host "====================================================================" -ForegroundColor Cyan
Write-Host "Core crate directory: $CoreDir"

# 1. Check for Cargo and Rustc presence
$CargoCmd = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $CargoCmd) {
    Write-Error "[Astra Build Error] 'cargo' was not found in PATH. Please install the Rust toolchain from https://rustup.rs/"
    exit 1
}

$RustcCmd = Get-Command rustc -ErrorAction SilentlyContinue
if (-not $RustcCmd) {
    Write-Error "[Astra Build Error] 'rustc' was not found in PATH. Please ensure the MSVC Rust toolchain is configured."
    exit 1
}

$RustVersion = (& rustc --version)
$CargoVersion = (& cargo --version)
Write-Host "[Astra] Toolchain detected: $RustVersion ($CargoVersion)" -ForegroundColor Green

if (-not (Test-Path $CargoToml)) {
    Write-Error "[Astra Build Error] Cargo.toml not found at: $CargoToml"
    exit 1
}

# 2. Optional clean
if ($Clean) {
    Write-Host "[Astra] Cleaning previous build artifacts..." -ForegroundColor Yellow
    & cargo clean --manifest-path $CargoToml
    if ($LASTEXITCODE -ne 0) {
        Write-Error "[Astra Build Error] 'cargo clean' failed with exit code $LASTEXITCODE."
        exit $LASTEXITCODE
    }
}

# 3. Execute Cargo Build --release
Write-Host "[Astra] Compiling astra_core in release mode (MSVC / abi3-py38)..." -ForegroundColor Cyan
$BuildArgs = @("build", "--release", "--manifest-path", $CargoToml)
if ($VerboseOutput) {
    $BuildArgs += "--verbose"
}

& cargo @BuildArgs
$BuildExitCode = $LASTEXITCODE

if ($BuildExitCode -ne 0) {
    Write-Error "[Astra Build Error] Cargo build failed with exit code $BuildExitCode."
    exit $BuildExitCode
}

# 4. Verify artifact outputs
if (-not (Test-Path $DllPath)) {
    Write-Error "[Astra Build Error] Build completed, but expected DLL was not found at: $DllPath"
    exit 1
}

$DllItem = Get-Item $DllPath
$DllSizeKB = [math]::Round($DllItem.Length / 1KB, 2)
Write-Host "[Astra] Successfully verified core library:" -ForegroundColor Green
Write-Host "  -> DLL: $DllPath ($DllSizeKB KB)" -ForegroundColor Green

if (Test-Path $PydPath) {
    $PydItem = Get-Item $PydPath
    $PydSizeKB = [math]::Round($PydItem.Length / 1KB, 2)
    Write-Host "  -> PyO3 Module: $PydPath ($PydSizeKB KB)" -ForegroundColor Green
}

Write-Host "====================================================================" -ForegroundColor Cyan
Write-Host " Astra Core Build Complete (Status: OK)" -ForegroundColor Cyan
Write-Host "====================================================================" -ForegroundColor Cyan
exit 0

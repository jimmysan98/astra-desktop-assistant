<#
.SYNOPSIS
    Build and verify the Astra v1 native extension for Windows x64 and CPython 3.13.
.EXAMPLE
    .\scripts\build_streaming.ps1 -PythonExe .\.venv\Scripts\python.exe -Standalone -TestMode
#>
[CmdletBinding()]
param(
    [string]$PythonExe,
    [switch]$Standalone,
    [switch]$TestMode,
    [switch]$SyncPrebuilt
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Release = Join-Path $ProjectRoot 'core\target\release'
$Dll = Join-Path $Release 'astra_core.dll'
$Pyd = Join-Path $Release 'astra_core.pyd'
$Stage = Join-Path $Release ('.verify-' + [Guid]::NewGuid().ToString('N'))
$Candidate = Join-Path $Stage 'astra_core.pyd'
$Backup = Join-Path $Stage 'previous.pyd'
$Dist = Join-Path $ProjectRoot 'dist\streaming'

function Assert-AstraModule {
    param([string]$Path, [string]$ExpectedHash)
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $ExpectedHash) {
        throw 'Native DLL and PYD hashes differ.'
    }
    $Verify = @'
import pathlib, sys
module = pathlib.Path(sys.argv[1]).resolve()
sys.path.insert(0, str(module.parent))
import astra_core
if pathlib.Path(astra_core.__file__).resolve() != module or getattr(astra_core, 'API_VERSION', None) != 1:
    raise SystemExit('Expected the selected astra_core module with API_VERSION=1')
'@
    & $PythonExe -I -B -c $Verify $Path
    if ($LASTEXITCODE -ne 0) { throw 'Failed to load astra_core API v1.' }
}

if ($PythonExe) {
    $PythonExe = (Get-Command -Name $PythonExe -CommandType Application).Source
} elseif (Test-Path -LiteralPath (Join-Path $ProjectRoot '.venv\Scripts\python.exe')) {
    $PythonExe = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
} else {
    $PythonExe = & py -3.13 -c "import sys; print(sys.executable)"
    if ($LASTEXITCODE -ne 0) { throw 'Pass -PythonExe with a CPython 3.13 executable.' }
}
& $PythonExe -I -B -c "import sys; sys.exit(0 if sys.version_info[:2] == (3,13) and sys.maxsize > 2**32 and sys.implementation.name == 'cpython' else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Astra requires CPython 3.13 x64.' }

$OldPython = $env:PYO3_PYTHON
$OldTarget = $env:CARGO_TARGET_DIR
Push-Location -LiteralPath $ProjectRoot
try {
    $env:PYO3_PYTHON = $PythonExe
    $env:CARGO_TARGET_DIR = Join-Path $ProjectRoot 'core\target'
    & cargo build --release --locked --manifest-path core/Cargo.toml
    if ($LASTEXITCODE -ne 0) { throw 'Cargo build failed. PYD left untouched.' }

    $Hash = (Get-FileHash -LiteralPath $Dll -Algorithm SHA256).Hash
    New-Item -ItemType Directory -Path $Stage | Out-Null
    Copy-Item -LiteralPath $Dll -Destination $Candidate
    Assert-AstraModule -Path $Candidate -ExpectedHash $Hash
    if (Test-Path -LiteralPath $Pyd) {
        [IO.File]::Replace($Candidate, $Pyd, $Backup)
    } else {
        [IO.File]::Move($Candidate, $Pyd)
    }
    try {
        Assert-AstraModule -Path $Pyd -ExpectedHash $Hash
    } catch {
        if (Test-Path -LiteralPath $Backup) {
            [IO.File]::Replace($Backup, $Pyd, $Candidate)
        } else {
            [IO.File]::Move($Pyd, $Candidate)
        }
        throw
    }
    if (Test-Path -LiteralPath $Backup) { Remove-Item -LiteralPath $Backup }
    Write-Host "Verified astra_core API v1, SHA256 $Hash"

    if ($SyncPrebuilt) {
        $Prebuilt = Join-Path $ProjectRoot 'core\astra_core.pyd'
        $PrebuiltTmp = Join-Path $Stage 'prebuilt.pyd'
        Copy-Item -LiteralPath $Pyd -Destination $PrebuiltTmp -Force
        if (Test-Path -LiteralPath $Prebuilt) {
            [IO.File]::Replace($PrebuiltTmp, $Prebuilt, $Backup)
            if (Test-Path -LiteralPath $Backup) { Remove-Item -LiteralPath $Backup }
        } else {
            [IO.File]::Move($PrebuiltTmp, $Prebuilt)
        }
        Assert-AstraModule -Path $Prebuilt -ExpectedHash $Hash
        Write-Host "Synced prebuilt core\astra_core.pyd, SHA256 $Hash"
    }

    if ($Standalone) {
        & $PythonExe -m PyInstaller --noconfirm --distpath $Dist --workpath 'build\streaming' AstraStandalone.spec
        if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    }
    if ($TestMode) {
        if ($Standalone) {
            $Exe = Join-Path $Dist 'AstraStandalone\AstraStandalone.exe'
            $Process = Start-Process -FilePath $Exe -ArgumentList '--test-mode' -PassThru -Wait -WindowStyle Hidden
            if ($Process.ExitCode -ne 0) { throw 'Standalone --test-mode failed.' }
        } else {
            & $PythonExe run_astra.py --test-mode
            if ($LASTEXITCODE -ne 0) { throw 'Source --test-mode failed.' }
        }
    }
} finally {
    $env:PYO3_PYTHON = $OldPython
    $env:CARGO_TARGET_DIR = $OldTarget
    Pop-Location
    if (Test-Path -LiteralPath $Candidate) { Remove-Item -LiteralPath $Candidate }
    if ((Test-Path -LiteralPath $Stage) -and -not (Get-ChildItem -LiteralPath $Stage -Force)) {
        Remove-Item -LiteralPath $Stage
    }
}

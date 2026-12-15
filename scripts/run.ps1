<#
.SYNOPSIS
    Launches the Astra Desktop Assistant application shell.
.DESCRIPTION
    1. Verifies Python 3 environment and version.
    2. Verifies runtime Python dependencies from requirements.txt (installs missing packages via pip).
    3. Checks for compiled Rust core engine (astra_core.dll), automatically builds it if missing.
    4. Launches `python -m astra_assistant.app.main` with all passed CLI arguments forwarded.
.EXAMPLE
    .\run.ps1
    .\run.ps1 --check
    .\run.ps1 --debug
#>
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AppArgs
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AstraDir = Split-Path -Parent $ScriptDir
$VenvPython = Join-Path $AstraDir ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    Push-Location $AstraDir
    try {
        & $VenvPython -X utf8 (Join-Path $AstraDir "run_astra.py") @AppArgs
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}
$ProjectRoot = Split-Path -Parent $AstraDir
$RequirementsFile = Join-Path $AstraDir "requirements.txt"
$CoreDll = Join-Path $AstraDir "core\target\release\astra_core.dll"
$BuildCoreScript = Join-Path $ScriptDir "build_core.ps1"

Write-Host "====================================================================" -ForegroundColor Cyan
Write-Host " Astra Desktop Assistant - Application Launcher" -ForegroundColor Cyan
Write-Host "====================================================================" -ForegroundColor Cyan

# 1. Verify Python 3
$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    $PythonCmd = Get-Command py -ErrorAction SilentlyContinue
    if (-not $PythonCmd) {
        Write-Error "[Astra Run Error] Python 3 was not found in PATH. Please install Python 3.8+."
        exit 1
    }
    $PythonExe = "py -3"
} else {
    $PythonExe = "python"
}

$PyVersionCheck = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'); sys.exit(0 if sys.version_info >= (3, 8) else 1)" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Error "[Astra Run Error] Python 3.8 or higher is required. Found: $PyVersionCheck"
    exit 1
}
Write-Host "[Astra] Python runtime detected: Python $PyVersionCheck" -ForegroundColor Green

# 2. Verify runtime dependencies
Write-Host "[Astra] Checking runtime dependencies..." -ForegroundColor Cyan
$DepsCheckCode = @"
import sys
required = ['webview', 'edge_tts', 'pyttsx3', 'psutil', 'requests', 'win32gui', 'cffi']
missing = []
for mod in required:
    try:
        __import__(mod)
    except ImportError:
        missing.append(mod)
if missing:
    print(','.join(missing))
    sys.exit(1)
sys.exit(0)
"@

$MissingDeps = & python -c $DepsCheckCode 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "[Astra] Missing dependencies detected: $MissingDeps" -ForegroundColor Yellow
    if (Test-Path $RequirementsFile) {
        Write-Host "[Astra] Installing dependencies from $RequirementsFile via pip..." -ForegroundColor Cyan
        & python -m pip install -r $RequirementsFile
        if ($LASTEXITCODE -ne 0) {
            Write-Error "[Astra Run Error] Failed to install Python dependencies from $RequirementsFile."
            exit $LASTEXITCODE
        }
        Write-Host "[Astra] Dependencies successfully installed." -ForegroundColor Green
    } else {
        Write-Warning "[Astra Warning] requirements.txt not found at $RequirementsFile."
    }
} else {
    Write-Host "[Astra] All required Python dependencies verified." -ForegroundColor Green
}

# 3. Check and build Rust core engine if missing
if (-not (Test-Path $CoreDll)) {
    Write-Host "[Astra] Compiled astra_core.dll not found. Triggering automated build..." -ForegroundColor Yellow
    if (Test-Path $BuildCoreScript) {
        & powershell -ExecutionPolicy Bypass -File $BuildCoreScript
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "[Astra Warning] Automated build of astra_core encountered issues. Python fallback will be used."
        }
    } else {
        Write-Warning "[Astra Warning] Build script not found at: $BuildCoreScript"
    }
} else {
    Write-Host "[Astra] Native core library detected: $CoreDll" -ForegroundColor Green
}

# 4. Set working directory / PYTHONPATH to project root
$env:PYTHONPATH = "$ProjectRoot;$AstraDir;$env:PYTHONPATH"

# 5. Launch Application
Write-Host "[Astra] Launching Astra Desktop Assistant..." -ForegroundColor Cyan
if ($AppArgs -and $AppArgs.Count -gt 0) {
    Write-Host "[Astra] CLI Arguments: $($AppArgs -join ' ')" -ForegroundColor Cyan
}

Push-Location $ProjectRoot
try {
    if ($AppArgs -and $AppArgs.Count -gt 0) {
        & python -m astra_assistant.app.main @AppArgs
    } else {
        & python -m astra_assistant.app.main
    }
    $ExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $ExitCode

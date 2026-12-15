<#
.SYNOPSIS
    Root launcher for Astra Desktop Assistant.
.DESCRIPTION
    Delegates execution to astra_assistant/scripts/run.ps1 forwarding all command line arguments.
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
$Python = Join-Path $ScriptDir ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $Python) {
    & $Python -X utf8 (Join-Path $ScriptDir "run_astra.py") @AppArgs
    exit $LASTEXITCODE
}
$TargetScript = Join-Path $ScriptDir "scripts\run.ps1"
if (-not (Test-Path $TargetScript)) {
    $TargetScript = Join-Path $ScriptDir "astra_assistant\scripts\run.ps1"
}

if (-not (Test-Path $TargetScript)) {
    Write-Error "[Astra Error] Launch script not found in scripts\run.ps1 or astra_assistant\scripts\run.ps1"
    exit 1
}

if ($AppArgs -and $AppArgs.Count -gt 0) {
    & powershell -ExecutionPolicy Bypass -File $TargetScript @AppArgs
} else {
    & powershell -ExecutionPolicy Bypass -File $TargetScript
}

exit $LASTEXITCODE

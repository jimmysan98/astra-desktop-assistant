<#
.SYNOPSIS
    Удаляет то, что поставил install.bat: .venv, скачанные модели и ярлыки.
    С аргументом /all (или -All) удаляет и личные данные %USERPROFILE%\.astra_assistant.
    Python, WebView2 и VC++ Redistributable не удаляются: ими могут пользоваться другие программы.
#>
$ErrorActionPreference = "Continue"
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$all = $args | Where-Object { $_ -in "/all", "-all", "-All", "--all" }

$targets = @(
    (Join-Path $Root ".venv"),
    (Join-Path $Root "resources\models\v5_6_ru.pt"),
    (Join-Path $Root "resources\vosk\vosk-model-small-ru-0.22"),
    (Join-Path $Root "resources\_downloads"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "Astra Assistant.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Programs")) "Astra Assistant.lnk")
)
if ($all) { $targets += (Join-Path $env:USERPROFILE ".astra_assistant") }

Write-Host "Будет удалено:" -ForegroundColor Yellow
$targets | Where-Object { Test-Path $_ } | ForEach-Object { Write-Host "  $_" }
$answer = Read-Host "Продолжить? (y/n)"
if ($answer -notin "y", "Y", "д", "Д") { Write-Host "Отменено."; exit 0 }

Get-Process pythonw, python -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith((Join-Path $Root ".venv"), [StringComparison]::OrdinalIgnoreCase) } |
    Stop-Process -Force -ErrorAction SilentlyContinue

foreach ($t in $targets) {
    if (Test-Path $t) { Remove-Item -Recurse -Force $t; Write-Host "  удалено: $t" -ForegroundColor Green }
}
if (-not $all) { Write-Host "Настройки и чаты сохранены в $env:USERPROFILE\.astra_assistant (удалить: uninstall.bat /all)." }
Write-Host "Готово. Папку проекта можно удалить вручную."

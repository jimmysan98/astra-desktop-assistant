<#
.SYNOPSIS
    Установщик Astra Desktop Assistant для Windows 10/11 x64.
.DESCRIPTION
    1. Проверяет Windows x64, при необходимости ставит Python 3.13 x64,
       Microsoft Visual C++ Redistributable и WebView2 Runtime.
    2. Создаёт .venv в папке проекта и ставит зависимости из requirements-streaming.txt.
    3. Скачивает модели речи, которые не помещаются в GitHub (Silero TTS, Vosk),
       и проверяет их SHA-256.
    4. Создаёт ярлыки на рабочем столе и в меню «Пуск», запускает самопроверку.
    Повторный запуск безопасен: готовые шаги пропускаются, зависимости обновляются.
.PARAMETER NoShortcut
    Не создавать ярлыки.
.PARAMETER SkipModels
    Не скачивать модели речи.
.PARAMETER Launch
    Запустить Astra после установки без вопроса.
#>
[CmdletBinding()]
param(
    [switch]$NoShortcut,
    [switch]$SkipModels,
    [switch]$Launch
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Venv = Join-Path $Root ".venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
$VenvPyw = Join-Path $Venv "Scripts\pythonw.exe"
$Downloads = Join-Path $Root "resources\_downloads"
$LogFile = Join-Path $Root "install.log"

$PythonVersion = "3.13.17"
$PythonUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe"

$Models = @(
    @{
        Name   = "Silero TTS v5.6 (русский голос, ~141 МБ)"
        Url    = "https://models.silero.ai/models/tts/ru/v5_6_ru.pt"
        File   = "resources\models\v5_6_ru.pt"
        Sha256 = "04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e"
    },
    @{
        Name    = "Vosk small ru 0.22 (распознавание речи, ~45 МБ)"
        Url     = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"
        Zip     = $true
        Check   = "resources\vosk\vosk-model-small-ru-0.22\am\final.mdl"
        Extract = "resources\vosk"
    }
)

function Log($text) { Add-Content -Path $LogFile -Value $text -Encoding UTF8 }
function Step($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan; Log "==> $text" }
function Invoke-Logged {
    # Запускает внешнюю программу, показывает и пишет в лог её вывод. Возвращает код выхода.
    param([string]$Exe, [string[]]$ArgList)
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @ArgList 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; Log $line }
        return $LASTEXITCODE
    } finally { $ErrorActionPreference = $old }
}
function Ok($text) { Write-Host "    [OK] $text" -ForegroundColor Green }
function Warn($text) { Write-Host "    [!] $text" -ForegroundColor Yellow; Log "WARN $text" }
function Fail($text) {
    Write-Host ""
    Write-Host "[ОШИБКА] $text" -ForegroundColor Red
    Write-Host "Подробности: $LogFile" -ForegroundColor Red
    Log "FAIL $text"
    exit 1
}

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-File($url, $dest) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (Test-Path $curl) {
        # curl показывает прогресс, умеет докачку и повторы
        $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
        & $curl -L --fail --retry 5 --retry-delay 3 -C - -o "$dest" "$url"
        $ErrorActionPreference = $old
        if ($LASTEXITCODE -eq 0 -and (Test-Path $dest)) { return }
        Warn "curl завершился с кодом $LASTEXITCODE, пробую Invoke-WebRequest"
        Remove-Item -Force -ErrorAction SilentlyContinue $dest
    }
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
}

function Test-Python($exe, [string[]]$pre) {
    try {
        $out = & $exe @pre -c "import sys,struct;print('%d.%d %d' % (sys.version_info[0], sys.version_info[1], struct.calcsize('P')*8))" 2>$null
        return ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq "3.13 64")
    } catch { return $false }
}

function Find-Python {
    if ((Get-Command py -ErrorAction SilentlyContinue) -and (Test-Python "py" @("-3.13"))) {
        return @{ Exe = "py"; Args = @("-3.13") }
    }
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:ProgramFiles "Python313\python.exe")
    )
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { $candidates = @($cmd.Source) + $candidates }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c) -and (Test-Python $c @())) { return @{ Exe = $c; Args = @() } }
    }
    return $null
}

function Install-Python {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "    Устанавливаю Python 3.13 через winget..."
        $null = Invoke-Logged "winget" @("install", "--id", "Python.Python.3.13", "-e", "--scope", "user", "--silent", "--accept-package-agreements", "--accept-source-agreements")
        $p = Find-Python
        if ($p) { return $p }
        Warn "winget не смог установить Python, скачиваю установщик с python.org"
    }
    $installer = Join-Path $Downloads "python-$PythonVersion-amd64.exe"
    Get-File $PythonUrl $installer
    Write-Host "    Запускаю тихую установку Python $PythonVersion для текущего пользователя..."
    $proc = Start-Process -FilePath $installer -Wait -PassThru -ArgumentList @(
        "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_launcher=1",
        "InstallLauncherAllUsers=0", "Include_test=0", "Include_tcltk=1"
    )
    if ($proc.ExitCode -ne 0) { Fail "Установщик Python завершился с кодом $($proc.ExitCode)." }
    return Find-Python
}

function Test-VCRedist {
    $key = "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64"
    $v = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
    return ($v -and $v.Installed -eq 1 -and $v.Major -ge 14 -and $v.Minor -ge 30)
}

function Test-WebView2 {
    $guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    foreach ($k in @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$guid",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid",
        "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$guid")) {
        $pv = (Get-ItemProperty -Path $k -ErrorAction SilentlyContinue).pv
        if ($pv -and $pv -ne "0.0.0.0") { return $true }
    }
    return $false
}

function New-Shortcut($path, $iconPath) {
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($path)
    $lnk.TargetPath = $VenvPyw
    $lnk.Arguments = "-X utf8 `"$(Join-Path $Root 'run_astra.py')`""
    $lnk.WorkingDirectory = $Root
    $lnk.Description = "Astra Desktop Assistant"
    if (Test-Path $iconPath) { $lnk.IconLocation = $iconPath }
    $lnk.Save()
}

# --------------------------------------------------------------------------
Set-Content -Path $LogFile -Value "Astra install $(Get-Date -Format s)" -Encoding UTF8
Write-Host "====================================================================" -ForegroundColor Cyan
Write-Host " Установка Astra Desktop Assistant" -ForegroundColor Cyan
Write-Host " Папка: $Root" -ForegroundColor Cyan
Write-Host "====================================================================" -ForegroundColor Cyan

Step "Проверка системы"
if (-not [Environment]::Is64BitOperatingSystem) { Fail "Нужна 64-битная Windows 10 или 11." }
if ($Root -match "[^\x00-\x7F]") {
    Warn "В пути к папке есть не-латинские символы. Если что-то не запустится, перенесите папку, например, в C:\Astra"
}
$freeGB = [math]::Round((Get-PSDrive -Name ($Root.Substring(0,1))).Free / 1GB, 1)
if ($freeGB -lt 4) { Warn "Свободно только $freeGB ГБ. Для установки нужно около 4 ГБ." } else { Ok "Windows x64, свободно $freeGB ГБ" }
New-Item -ItemType Directory -Force -Path $Downloads | Out-Null

Step "Python 3.13 (64-bit)"
$py = Find-Python
if (-not $py) { $py = Install-Python }
if (-not $py) { Fail "Python 3.13 x64 не найден. Установите его вручную с https://www.python.org/downloads/ и запустите установщик снова." }
Ok "Python: $($py.Exe) $($py.Args -join ' ')"

Step "Microsoft Visual C++ Redistributable"
if (Test-VCRedist) {
    Ok "уже установлен"
} else {
    $vc = Join-Path $Downloads "vc_redist.x64.exe"
    Get-File "https://aka.ms/vs/17/release/vc_redist.x64.exe" $vc
    Write-Host "    Windows может запросить права администратора..."
    try {
        $proc = Start-Process -FilePath $vc -ArgumentList "/install", "/quiet", "/norestart" -Verb RunAs -Wait -PassThru
        if ($proc.ExitCode -in 0, 1638, 3010) { Ok "установлен" } else { Warn "vc_redist вернул код $($proc.ExitCode)" }
    } catch { Warn "Не удалось установить VC++ Redistributable: $($_.Exception.Message)" }
}

Step "Microsoft Edge WebView2 Runtime"
if (Test-WebView2) {
    Ok "уже установлен"
} else {
    $wv = Join-Path $Downloads "MicrosoftEdgeWebview2Setup.exe"
    Get-File "https://go.microsoft.com/fwlink/p/?LinkId=2124703" $wv
    $proc = Start-Process -FilePath $wv -ArgumentList "/silent", "/install" -Wait -PassThru
    if (Test-WebView2) { Ok "установлен" } else { Warn "WebView2 не обнаружен после установки (код $($proc.ExitCode)). Окна Astra могут не открыться." }
}

Step "Виртуальное окружение .venv"
if ((Test-Path $VenvPy) -and -not (Test-Python $VenvPy @())) {
    Warn ".venv создано другой версией Python, пересоздаю"
    Remove-Item -Recurse -Force $Venv
}
if (-not (Test-Path $VenvPy)) {
    $code = Invoke-Logged $py.Exe (@($py.Args) + @("-m", "venv", $Venv))
    if ($code -ne 0 -or -not (Test-Path $VenvPy)) { Fail "Не удалось создать .venv" }
}
Ok $Venv

Step "Зависимости Python (первый раз 5-15 минут, ~2 ГБ)"
$null = Invoke-Logged $VenvPy @("-m", "pip", "install", "--upgrade", "pip", "wheel", "--disable-pip-version-check")
$code = Invoke-Logged $VenvPy @("-m", "pip", "install", "-r", (Join-Path $Root "requirements-streaming.txt"), "--disable-pip-version-check")
if ($code -ne 0) { Fail "pip не смог установить зависимости. Проверьте интернет и запустите установщик снова." }
$code = Invoke-Logged $VenvPy @("-c", "import webview, aiohttp, PIL, psutil, sounddevice, vosk, win32gui, win32crypt, cffi, torch, onnxruntime, comtypes, bottle, numpy, pypdf, defusedxml, winrt.windows.media.ocr")
if ($code -ne 0) { Fail "Зависимости установлены, но не импортируются." }
Ok "зависимости установлены"

Step "Модели речи"
if ($SkipModels) {
    Warn "пропущено (-SkipModels)"
} else {
    foreach ($m in $Models) {
        if ($m.Zip) {
            $check = Join-Path $Root $m.Check
            if (Test-Path $check) { Ok "$($m.Name): уже есть"; continue }
            Write-Host "    Скачиваю $($m.Name)..."
            $zip = Join-Path $Downloads (Split-Path -Leaf $m.Url)
            Get-File $m.Url $zip
            $dest = Join-Path $Root $m.Extract
            New-Item -ItemType Directory -Force -Path $dest | Out-Null
            try { Expand-Archive -Path $zip -DestinationPath $dest -Force }
            catch { Remove-Item -Force $zip -ErrorAction SilentlyContinue; Fail "Архив $($m.Name) повреждён. Запустите установщик снова." }
            if (-not (Test-Path $check)) { Fail "После распаковки не найден $($m.Check)" }
            Remove-Item -Force $zip -ErrorAction SilentlyContinue
            Ok "$($m.Name): готово"
        } else {
            $dest = Join-Path $Root $m.File
            if ((Test-Path $dest) -and ((Get-FileHash $dest -Algorithm SHA256).Hash -ieq $m.Sha256)) { Ok "$($m.Name): уже есть"; continue }
            Write-Host "    Скачиваю $($m.Name)..."
            $tmp = "$dest.part"
            Get-File $m.Url $tmp
            $hash = (Get-FileHash $tmp -Algorithm SHA256).Hash
            if ($hash -ine $m.Sha256) {
                Remove-Item -Force $tmp
                Fail "Контрольная сумма $($m.Name) не совпала ($hash). Запустите установщик снова."
            }
            Move-Item -Force $tmp $dest
            Ok "$($m.Name): готово, SHA-256 совпадает"
        }
    }
}

Step "Нативное ядро astra_core и локальное зрение"
$corePyd = Join-Path $Root "core\astra_core.pyd"
if (Test-Path $corePyd) {
    $coreCode = Invoke-Logged $VenvPy @("-I", "-B", "-c", "import pathlib, sys; p = pathlib.Path(sys.argv[1]).resolve(); sys.path.insert(0, str(p.parent)); import astra_core; assert getattr(astra_core, 'API_VERSION', None) == 1", $corePyd)
    if ($coreCode -eq 0) { Ok "предсобранное ядро astra_core API v1 на месте" }
    else { Warn "core\astra_core.pyd не загрузился (код $coreCode), Astra запустится в совместимом режиме" }
} else {
    Warn "core\astra_core.pyd не найден, Astra запустится в совместимом режиме без ядра"
}
if (Test-Path (Join-Path $Root "resources\vision\object_detection_nanodet_2022nov.onnx")) {
    Ok "локальная модель зрения NanoDet на месте"
} else {
    Warn "resources\vision\object_detection_nanodet_2022nov.onnx не найден — локальное распознавание объектов будет недоступно"
}

Step "Самопроверка"
$env:ASTRA_NO_VENV_REEXEC = "1"
Push-Location $Root
$checkCode = Invoke-Logged $VenvPy @("-X", "utf8", (Join-Path $Root "run_astra.py"), "--check")
Pop-Location
if ($checkCode -eq 0) { Ok "всё на месте" } else { Warn "самопроверка вернула код $checkCode, см. вывод выше" }

if (-not $NoShortcut) {
    Step "Ярлыки"
    $icon = Join-Path $Root "resources\icons\astra-v2.ico"
    if (-not (Test-Path $icon)) { $icon = Join-Path $Root "ui\assets\astra.ico" }
    $desktop = [Environment]::GetFolderPath("Desktop")
    New-Shortcut (Join-Path $desktop "Astra Assistant.lnk") $icon
    $startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "Astra Assistant.lnk"
    New-Shortcut $startMenu $icon
    Ok "рабочий стол и меню «Пуск»"
}

Remove-Item -Recurse -Force $Downloads -ErrorAction SilentlyContinue
Write-Host ""
Write-Host "====================================================================" -ForegroundColor Green
Write-Host " Готово! Запускайте Astra ярлыком «Astra Assistant» или run.bat" -ForegroundColor Green
Write-Host " Без интернета: AstraOffline.bat" -ForegroundColor Green
Write-Host " Включите микрофон на панели для голосовых команд; Esc — остановка." -ForegroundColor Green
Write-Host " Ключи облачных сервисов вводятся в настройках приложения" -ForegroundColor Green
Write-Host " и хранятся только у вас (Windows DPAPI)." -ForegroundColor Green
Write-Host "====================================================================" -ForegroundColor Green

if ($Launch) {
    Start-Process -FilePath $VenvPyw -ArgumentList "-X", "utf8", "`"$(Join-Path $Root 'run_astra.py')`"" -WorkingDirectory $Root
}
exit 0

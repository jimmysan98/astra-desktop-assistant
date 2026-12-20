@echo off
setlocal
chcp 65001 >nul
rem ====================================================================
rem  Astra Desktop Assistant - installer for Windows 10/11 x64
rem  Double-click this file. It installs Python 3.13 (if needed),
rem  WebView2, VC++ runtime, Python packages and speech models,
rem  then creates "Astra Assistant" shortcuts.
rem ====================================================================
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
set "CODE=%errorlevel%"
echo.
if not "%CODE%"=="0" (
    echo Installation failed, code %CODE%. See install.log
) else (
    choice /C YN /M "Launch Astra now"
    if not errorlevel 2 start "" "%~dp0.venv\Scripts\pythonw.exe" -X utf8 "%~dp0run_astra.py"
)
pause
exit /b %CODE%

@echo off
setlocal
chcp 65001 >nul
rem Removes .venv, downloaded speech models and shortcuts created by install.bat.
rem Add /all to also delete your settings, chats and memory (%USERPROFILE%\.astra_assistant).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\uninstall.ps1" %*
pause
exit /b %errorlevel%

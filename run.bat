@echo off
setlocal

rem ====================================================================
rem  Astra Desktop Assistant - Root Launcher
rem  Delegates directly to scripts\run.bat
rem ====================================================================

set "ROOT_DIR=%~dp0"
if not exist "%ROOT_DIR%.venv\Scripts\python.exe" goto bootstrap
cd /d "%ROOT_DIR%"
".venv\Scripts\python.exe" -X utf8 run_astra.py %*
exit /b %errorlevel%
:bootstrap

if exist "%ROOT_DIR%scripts\run.bat" (
    set "TARGET_BAT=%ROOT_DIR%scripts\run.bat"
) else if exist "%ROOT_DIR%astra_assistant\scripts\run.bat" (
    set "TARGET_BAT=%ROOT_DIR%astra_assistant\scripts\run.bat"
) else (
    echo [Astra Error] Launch script not found in "%ROOT_DIR%scripts\run.bat" or "%ROOT_DIR%astra_assistant\scripts\run.bat"
    exit /b 1
)

call "%TARGET_BAT%" %*
exit /b %errorlevel%

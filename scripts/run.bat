@echo off
setlocal enabledelayedexpansion

rem ====================================================================
rem  Astra Desktop Assistant - Application Launcher
rem ====================================================================

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "ASTRA_DIR=%%~fI"
if exist "%ASTRA_DIR%\.venv\Scripts\python.exe" (
    cd /d "%ASTRA_DIR%"
    "%ASTRA_DIR%\.venv\Scripts\python.exe" -X utf8 "%ASTRA_DIR%\run_astra.py" %*
    exit /b !errorlevel!
)
for %%I in ("%ASTRA_DIR%\..") do set "PROJECT_ROOT=%%~fI"
set "REQUIREMENTS=%ASTRA_DIR%\requirements.txt"
set "CORE_DLL=%ASTRA_DIR%\core\target\release\astra_core.dll"
set "BUILD_CORE_BAT=%SCRIPT_DIR%build_core.bat"

echo ====================================================================
echo  Astra Desktop Assistant - Application Launcher
echo ====================================================================

rem 1. Verify Python 3
where python >nul 2>&1
if errorlevel 1 (
    where py >nul 2>&1
    if errorlevel 1 (
        echo [Astra Run Error] Python was not found in PATH.
        echo Please install Python 3.8+ from https://python.org/
        exit /b 1
    )
    set "PYTHON_EXE=py -3"
) else (
    set "PYTHON_EXE=python"
)

%PYTHON_EXE% -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [Astra Run Error] Python 3.8 or higher is required.
    exit /b 1
)

for /f "tokens=*" %%v in ('%PYTHON_EXE% -c "import sys; print(f'Python {sys.version.split()[0]}')"') do (
    echo [Astra] Python runtime detected: %%v
)

rem 2. Verify runtime dependencies
echo [Astra] Checking runtime dependencies...
%PYTHON_EXE% -c "import webview, edge_tts, pyttsx3, psutil, requests, win32gui, cffi" >nul 2>&1
if errorlevel 1 (
    echo [Astra] Missing dependencies detected. Installing from requirements.txt...
    if exist "%REQUIREMENTS%" (
        %PYTHON_EXE% -m pip install -r "%REQUIREMENTS%"
        if errorlevel 1 (
            echo [Astra Run Error] Failed to install dependencies via pip.
            exit /b 1
        )
        echo [Astra] Dependencies successfully installed.
    ) else (
        echo [Astra Warning] requirements.txt not found at "%REQUIREMENTS%".
    )
) else (
    echo [Astra] All required Python dependencies verified.
)

rem 3. Check and build Rust core engine if missing
if not exist "%CORE_DLL%" (
    echo [Astra] Compiled astra_core.dll not found. Triggering automated build...
    if exist "%BUILD_CORE_BAT%" (
        call "%BUILD_CORE_BAT%"
        if errorlevel 1 (
            echo [Astra Warning] Rust core build encountered issues. Python fallback will be used.
        )
    ) else (
        echo [Astra Warning] Build script not found at "%BUILD_CORE_BAT%".
    )
) else (
    echo [Astra] Native core library detected: "%CORE_DLL%"
)

rem 4. Set PYTHONPATH and launch application
set "PYTHONPATH=%PROJECT_ROOT%;%ASTRA_DIR%;%PYTHONPATH%"
cd /d "%PROJECT_ROOT%"

echo [Astra] Launching Astra Desktop Assistant...
%PYTHON_EXE% -m astra_assistant.app.main %*
set "EXIT_CODE=%errorlevel%"

exit /b %EXIT_CODE%

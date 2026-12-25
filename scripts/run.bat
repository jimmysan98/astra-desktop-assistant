@echo off
setlocal
chcp 65001 >nul

rem ====================================================================
rem  Astra Desktop Assistant - Application Launcher
rem ====================================================================

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "ASTRA_DIR=%%~fI"
if exist "%ASTRA_DIR%\.venv\Scripts\python.exe" (
    cd /d "%ASTRA_DIR%"
    "%ASTRA_DIR%\.venv\Scripts\python.exe" -X utf8 "%ASTRA_DIR%\run_astra.py" %*
    exit /b %errorlevel%
)

echo ====================================================================
echo  Astra Desktop Assistant - Application Launcher
echo ====================================================================
echo [Astra] Local .venv not found. Checking 64-bit Python 3.13...

set "PYTHON_EXE="
set "PYTHON_ARGS="
where py >nul 2>&1
if not errorlevel 1 (
    call py -3.13 -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) and sys.maxsize > 2**32 else 1)" >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON_EXE=py"
        set "PYTHON_ARGS=-3.13"
    )
)
if not defined PYTHON_EXE (
    where python >nul 2>&1
    if not errorlevel 1 (
        call python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) and sys.maxsize > 2**32 else 1)" >nul 2>&1
        if not errorlevel 1 set "PYTHON_EXE=python"
    )
)

if not defined PYTHON_EXE (
    echo [Astra Run Error] 64-bit Python 3.13 is required.
    echo See SOURCE_SETUP.md for the full Windows setup guide.
    echo Create .venv manually and install dependencies from requirements-streaming.txt:
    echo   py -3.13 -m venv .venv
    echo   .\.venv\Scripts\python.exe -m pip install -r requirements-streaming.txt
    echo Or simply run install.bat from the project folder.
    exit /b 1
)

for /f "tokens=*" %%v in ('call "%PYTHON_EXE%" %PYTHON_ARGS% -c "import sys; print(f'Python {sys.version.split()[0]}')"') do (
    echo [Astra] Python runtime detected: %%v
)

echo [Astra] Checking runtime dependencies...
call "%PYTHON_EXE%" %PYTHON_ARGS% -c "import webview, aiohttp, PIL, psutil, sounddevice, vosk, win32gui, win32crypt, cffi" >nul 2>&1
if errorlevel 1 (
    echo [Astra Run Error] Required dependencies are missing. Automatic installation is disabled.
    echo See SOURCE_SETUP.md for the full Windows setup guide.
    echo Create .venv and install dependencies manually:
    echo   py -3.13 -m venv .venv
    echo   .\.venv\Scripts\python.exe -m pip install -r requirements-streaming.txt
    echo Or simply run install.bat from the project folder.
    exit /b 1
)

echo [Astra] Launching Astra Desktop Assistant from source...
cd /d "%ASTRA_DIR%"
call "%PYTHON_EXE%" %PYTHON_ARGS% -X utf8 "%ASTRA_DIR%\run_astra.py" %*
exit /b %errorlevel%

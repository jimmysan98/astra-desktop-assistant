@echo off
setlocal enabledelayedexpansion

rem ====================================================================
rem  Astra Desktop Assistant - Low-Level Rust Core Build Automation
rem ====================================================================

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "APP_ROOT=%%~fI"
set "CORE_DIR=%APP_ROOT%\core"
set "CARGO_TOML=%CORE_DIR%\Cargo.toml"
set "DLL_PATH=%CORE_DIR%\target\release\astra_core.dll"
set "PYD_PATH=%CORE_DIR%\target\release\astra_core.pyd"

echo ====================================================================
echo  Astra Desktop Assistant - Low-Level Rust Core Build Automation
echo ====================================================================
echo Core crate directory: %CORE_DIR%

rem 1. Check for Cargo and Rustc presence
where cargo >nul 2>&1
if errorlevel 1 (
    echo [Astra Build Error] 'cargo' was not found in PATH.
    echo Please install the Rust toolchain from https://rustup.rs/
    exit /b 1
)

where rustc >nul 2>&1
if errorlevel 1 (
    echo [Astra Build Error] 'rustc' was not found in PATH.
    echo Please ensure the MSVC Rust toolchain is configured.
    exit /b 1
)

for /f "tokens=*" %%v in ('rustc --version') do echo [Astra] Toolchain detected: %%v
for /f "tokens=*" %%v in ('cargo --version') do echo [Astra] Cargo detected: %%v

if not exist "%CARGO_TOML%" (
    echo [Astra Build Error] Cargo.toml not found at: "%CARGO_TOML%"
    exit /b 1
)

rem 2. Optional clean parameter
if /i "%~1"=="--clean" (
    echo [Astra] Cleaning previous build artifacts...
    cargo clean --manifest-path "%CARGO_TOML%"
    if errorlevel 1 (
        echo [Astra Build Error] 'cargo clean' failed.
        exit /b 1
    )
)

rem 3. Execute Cargo Build --release
echo [Astra] Compiling astra_core in release mode (MSVC / abi3-py38)...
cargo build --release --manifest-path "%CARGO_TOML%"
if errorlevel 1 (
    echo [Astra Build Error] Cargo build failed with error code %errorlevel%.
    exit /b %errorlevel%
)

rem 4. Verify artifact outputs
if not exist "%DLL_PATH%" (
    echo [Astra Build Error] Build completed, but expected DLL was not found at: "%DLL_PATH%"
    exit /b 1
)

echo [Astra] Successfully verified core library:
echo   -^> DLL: "%DLL_PATH%"
if exist "%PYD_PATH%" (
    echo   -^> PyO3 Module: "%PYD_PATH%"
)

echo ====================================================================
echo  Astra Core Build Complete (Status: OK)
echo ====================================================================
exit /b 0

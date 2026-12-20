@echo off
setlocal
cd /d "%~dp0"
set "ASTRA_OFFLINE=1"
set "ASTRA_ALLOW_CLOUD=0"
set "ASTRA_STT=vosk"
set "ASTRA_TTS=silero"
set "ASTRA_DEVICE=cpu"
set "ASTRA_TORCH_THREADS=2"
set "HF_HUB_OFFLINE=1"
set "TRANSFORMERS_OFFLINE=1"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "ASTRA_PRELOAD_VOICE=0"
start "" "%~dp0AstraStandalone.exe" %*
exit /b 0

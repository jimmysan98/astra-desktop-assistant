# -*- mode: python ; coding: utf-8 -*-

import hashlib
from importlib.util import find_spec
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

root = Path(SPECPATH).resolve()
release = root / "core" / "target" / "release"
dll, pyd = (release / name for name in ("astra_core.dll", "astra_core.pyd"))
if sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
    raise RuntimeError("Astra requires 64-bit CPython 3.13")
if hashlib.sha256(dll.read_bytes()).digest() != hashlib.sha256(pyd.read_bytes()).digest():
    raise RuntimeError("Mismatched native libraries. Run scripts/build_streaming.ps1")
sys.path.insert(0, str(release))
import astra_core

if Path(astra_core.__file__).resolve() != pyd or getattr(astra_core, "API_VERSION", None) != 1:
    raise RuntimeError("Expected the release build of astra_core API v1")

ort = Path(find_spec("onnxruntime").origin).parent / "capi" / "onnxruntime.dll"
vad = root / "resources" / "silero" / "silero_vad.onnx"
if not ort.is_file() or not vad.is_file():
    raise FileNotFoundError("Missing onnxruntime/capi/onnxruntime.dll or resources/silero/silero_vad.onnx")
vision = root / "resources" / "vision" / "object_detection_nanodet_2022nov.onnx"
if not vision.is_file() or not (vision.parent / "LICENSE").is_file():
    raise FileNotFoundError("Missing bundled NanoDet weights or license in resources/vision")
if not any((root / "resources" / "models" / name).is_file() for name in ("v5_6_ru.pt", "v5_ru.pt")):
    print("No Silero TTS model bundled. Set ASTRA_SILERO_MODEL at runtime.")
a = Analysis(
    [str(root / "run_astra.py")],
    pathex=[str(root.parent), str(release)],
    binaries=[(str(dll), "."), (str(pyd), "."), (str(ort), "onnxruntime/capi")]
             + collect_dynamic_libs("vosk"),
    # Ship speech assets and the local vision detector. Language models are served remotely.
    datas=[(str(root / "ui"), "ui")]
          + [(str(p), "resources/" + p.name) for p in (root / "resources").iterdir()
             if p.is_dir() and p.name != "models"]
          + [(str(p), "resources/models") for p in (root / "resources/models").glob("v5*ru.pt")]
          + collect_data_files("imageio_ffmpeg", includes=["binaries/*.exe"]),
    hiddenimports=[
        'astra_assistant',
        'astra_assistant.app',
        'astra_assistant.app.main',
        'astra_assistant.app.config',
        'astra_assistant.app.bridge',
        'astra_assistant.app.core_ffi',
        'astra_assistant.app.flow_engine',
        'astra_assistant.app.window_manager',
        'astra_assistant.app.contracts',
        'astra_assistant.app.pipeline',
        'astra_assistant.app.live_stt',
        'astra_assistant.app.avatar_library',
        'astra_assistant.app.providers',
        'astra_assistant.app.runtime',
        'astra_assistant.app.inference',
        'astra_assistant.app.portable_core',
        'astra_assistant.app.voice_access',
        'astra_assistant.app.assistant_services',
        'astra_assistant.app.attachments',
        'astra_assistant.app.displays',
        'astra_assistant.app.local_vision',
        'astra_assistant.app.cloud_ai',
        'astra_assistant.app.cloud_session',
        'astra_assistant.app.desktop_api',
        'astra_assistant.app.desktop_intents',
        'astra_assistant.app.overlay',
        'astra_assistant.app.pc_access',
        'astra_assistant.app.pc_apps',
        'astra_assistant.app.pc_app_discovery',
        'astra_assistant.app.pc_commands',
        'astra_assistant.app.pc_control',
        'astra_assistant.app.pc_live',
        'astra_assistant.app.command_bar',
        'astra_assistant.app.pc_cursor',
        'astra_assistant.app.pc_independent',
        'astra_assistant.app.pc_messages',
        'astra_assistant.app.pc_notepad',
        'astra_assistant.app.pc_vision',
        'astra_assistant.app.pc_win_input',
        'astra_assistant.app.pc_windows',
        'astra_assistant.app.ui_server',
        'astra_assistant.app.providers.fish_audio',
        'astra_assistant.app.providers.elevenlabs_ws',
        'bottle',
        'defusedxml.ElementTree',
        'msgpack',
        'numpy',
        'onnxruntime',
        'PIL.Image',
        'PIL.ImageChops',
        'PIL.ImageDraw',
        'PIL.ImageFont',
        'PIL.ImageGrab',
        'PIL.ImageOps',
        'PIL.BmpImagePlugin',
        'PIL.JpegImagePlugin',
        'PIL.PngImagePlugin',
        'PIL.WebPImagePlugin',
        'pypdf',
        'pythoncom',
        'pywintypes',
        'win32api',
        'win32com.client',
        'win32con',
        'win32crypt',
        'win32gui',
        'win32process',
        'winrt._winrt',
        'winrt._winrt_windows_foundation',
        'winrt._winrt_windows_foundation_collections',
        'winrt._winrt_windows_globalization',
        'winrt._winrt_windows_graphics_imaging',
        'winrt._winrt_windows_media_ocr',
        'winrt._winrt_windows_storage_streams',
        'winrt.runtime',
        'winrt.runtime._internals',
        'winrt.system',
        'winrt.windows.foundation',
        'winrt.windows.foundation.collections',
        'winrt.windows.globalization',
        'winrt.windows.graphics.imaging',
        'winrt.windows.media.ocr',
        'winrt.windows.storage.streams',
        'astra_core',
        'vosk',
        'aiohttp',
        'imageio_ffmpeg',
        'torch',
        'torch.package',
        'websockets',
        'pycaw.pycaw',
        'sounddevice',
        'comtypes',
        'comtypes.client',
        'webview',
        'webview.platforms',
        'webview.platforms.winforms',
        'webview.platforms.edgechromium',
        'clr_loader',
        'pythonnet',
        'edge_tts',
        'psutil',
        'requests',
        'cffi',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pyttsx3'],
    noarchive=False,
    optimize=0,
)
# User-provided personal avatar is local-only.
a.datas = [item for item in a.datas if Path(item[0]).name.casefold() != "white_haired_girl.vrm"]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AstraStandalone',
    icon=str(root / "resources" / "icons" / "astra-v2.ico"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='AstraStandalone',
)

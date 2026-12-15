"""
Astra Assistant Core FFI Bridge
Provides Python access to the high-performance Rust astra_core engine.
Supports dual-binding architecture:
1. Native PyO3 compiled module (astra_core)
2. ctypes dynamic loading of astra_core.dll fallback
"""

import ctypes
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

# Standard Windows Hotkey Modifiers
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# Virtual Key Codes
VK_A = 0x41


def _find_core_libraries() -> tuple[Optional[Path], Optional[Path]]:
    """Locate astra_core.pyd and astra_core.dll across candidate directories."""
    base_dir = Path(__file__).resolve().parent.parent
    search_dirs = [
        base_dir / "core" / "target" / "release",
        base_dir / "core" / "target" / "debug",
        base_dir / "core",
        base_dir / "app",
        Path.cwd() / "astra_assistant" / "core" / "target" / "release",
        Path.cwd() / "astra_assistant" / "core" / "target" / "debug",
        Path.cwd(),
    ]

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent
        search_dirs.insert(0, exe_dir)
        search_dirs.insert(0, exe_dir / "core")
        search_dirs.insert(0, exe_dir / "core" / "target" / "release")
        if hasattr(sys, "_MEIPASS"):
            meipass = Path(sys._MEIPASS)
            search_dirs.insert(0, meipass)
            search_dirs.insert(0, meipass / "core")
            search_dirs.insert(0, meipass / "core" / "target" / "release")

    pyd_path = None
    dll_path = None

    for d in search_dirs:
        if not d.exists():
            continue
        cand_pyd = d / "astra_core.pyd"
        if cand_pyd.exists() and pyd_path is None:
            pyd_path = cand_pyd
        cand_dll = d / "astra_core.dll"
        if cand_dll.exists() and dll_path is None:
            dll_path = cand_dll

    return pyd_path, dll_path


# ---------------------------------------------------------------------------
# Module Binding Initializer
# ---------------------------------------------------------------------------
_CORE_BACKEND = None
_CORE_PYO3 = None
_CORE_CTYPES = None

# Attempt 1: Native PyO3 import
try:
    import astra_core as _pyo3_mod

    _CORE_PYO3 = _pyo3_mod
    _CORE_BACKEND = "pyo3"
except ImportError:
    pyd_file, _ = _find_core_libraries()
    if pyd_file and pyd_file.parent.as_posix() not in sys.path:
        sys.path.insert(0, pyd_file.parent.as_posix())
        try:
            import astra_core as _pyo3_mod

            _CORE_PYO3 = _pyo3_mod
            _CORE_BACKEND = "pyo3"
        except ImportError:
            _CORE_PYO3 = None

# Attempt 2: C-FFI ctypes fallback
if _CORE_BACKEND is None:
    _, dll_file = _find_core_libraries()
    if dll_file and dll_file.exists():
        try:
            cdll = ctypes.CDLL(str(dll_file))

            # Bind C signatures
            cdll.astra_init_system.restype = ctypes.c_int
            cdll.astra_shutdown_system.restype = None

            cdll.astra_register_hotkey.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
            cdll.astra_register_hotkey.restype = ctypes.c_int32

            cdll.astra_unregister_hotkey.argtypes = [ctypes.c_int32]
            cdll.astra_unregister_hotkey.restype = ctypes.c_int32

            cdll.astra_poll_hotkey_events.argtypes = [
                ctypes.POINTER(ctypes.c_int32),
                ctypes.c_uint32,
            ]
            cdll.astra_poll_hotkey_events.restype = ctypes.c_int32

            cdll.astra_setup_tray.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            cdll.astra_setup_tray.restype = ctypes.c_int32

            cdll.astra_poll_tray_events.argtypes = [
                ctypes.c_char_p,
                ctypes.c_uint32,
            ]
            cdll.astra_poll_tray_events.restype = ctypes.c_int32

            cdll.astra_get_hardware_metrics.argtypes = [
                ctypes.POINTER(ctypes.c_float),
                ctypes.POINTER(ctypes.c_float),
                ctypes.POINTER(ctypes.c_float),
            ]
            cdll.astra_get_hardware_metrics.restype = ctypes.c_int32

            if hasattr(cdll, "astra_get_hardware_metrics_full"):
                cdll.astra_get_hardware_metrics_full.argtypes = [
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_float),
                ]
                cdll.astra_get_hardware_metrics_full.restype = ctypes.c_int32

            cdll.astra_start_audio_capture.restype = ctypes.c_int32
            cdll.astra_stop_audio_capture.restype = None
            cdll.astra_is_voice_active.restype = ctypes.c_int32
            cdll.astra_get_audio_level.restype = ctypes.c_float

            _CORE_CTYPES = cdll
            _CORE_BACKEND = "ctypes"
        except Exception as e:
            print(f"[core_ffi] Failed to load DLL fallback: {e}", file=sys.stderr)
            _CORE_CTYPES = None


def streaming_core():
    """Legacy C exports have no v1 event channel. Never open both engines."""
    return _CORE_PYO3 if getattr(_CORE_PYO3, "API_VERSION", None) == 1 else None


def get_backend_name() -> str:
    """Return the active core backend: 'pyo3', 'ctypes', or 'mock'."""
    return _CORE_BACKEND or "mock"


# ---------------------------------------------------------------------------
# Public Interface Functions (matching PROJECT.md contract)
# ---------------------------------------------------------------------------
def init_system() -> bool:
    """Initialize core subsystems (hotkey loop, telemetry, audio)."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return bool(_CORE_PYO3.init_system())
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        return bool(_CORE_CTYPES.astra_init_system() == 1)
    else:
        return True


def shutdown_system() -> None:
    """Shutdown core subsystems and release Win32/audio resources."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        _CORE_PYO3.shutdown_system()
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        _CORE_CTYPES.astra_shutdown_system()


def register_hotkey(modifiers: int, vk_code: int) -> int:
    """
    Register a global system hotkey.
    Returns the hotkey ID (> 0) on success, or -1 on failure.
    """
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return int(_CORE_PYO3.register_hotkey(modifiers, vk_code))
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        return int(_CORE_CTYPES.astra_register_hotkey(modifiers, vk_code))
    else:
        return 1


def unregister_hotkey(hotkey_id: int) -> bool:
    """Unregister a previously registered global hotkey."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return bool(_CORE_PYO3.unregister_hotkey(hotkey_id))
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        return bool(_CORE_CTYPES.astra_unregister_hotkey(hotkey_id) == 1)
    else:
        return True


def poll_hotkey_events() -> List[int]:
    """Retrieve list of triggered hotkey IDs since last poll."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return list(_CORE_PYO3.poll_hotkey_events())
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        buf = (ctypes.c_int32 * 32)()
        count = _CORE_CTYPES.astra_poll_hotkey_events(buf, 32)
        return [int(buf[i]) for i in range(max(0, count))]
    else:
        return []


def setup_tray(title: str = "Astra Assistant", icon_path: Optional[str] = None) -> bool:
    """Set up the Windows notification tray icon and context menu."""
    init_system()
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return bool(_CORE_PYO3.setup_tray(title, icon_path))
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        c_title = title.encode("utf-8")
        c_icon = icon_path.encode("utf-8") if icon_path else None
        return bool(_CORE_CTYPES.astra_setup_tray(c_title, c_icon) == 1)
    else:
        return True


def poll_tray_events() -> List[str]:
    """
    Poll tray menu and interaction events.
    Returns: list containing "toggle_overlay", "toggle_dashboard", and/or "quit".
    """
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return list(_CORE_PYO3.poll_tray_events())
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        buf = ctypes.create_string_buffer(512)
        count = _CORE_CTYPES.astra_poll_tray_events(buf, 512)
        if count <= 0:
            return []
        raw = buf.value.decode("utf-8", errors="ignore")
        return [e.strip() for e in raw.split(",") if e.strip()]
    else:
        return []


def get_hardware_metrics() -> Dict[str, float]:
    """
    Poll real-time hardware telemetry metrics.
    Returns dict with 'cpu_percent', 'ram_percent', and 'gpu_percent'.
    """
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        metrics = _CORE_PYO3.get_hardware_metrics()
        return {
            "cpu_percent": float(metrics.get("cpu_percent", 0.0)),
            "ram_percent": float(metrics.get("ram_percent", 0.0)),
            "gpu_percent": float(metrics.get("gpu_percent", 0.0)),
            "cpu": float(metrics.get("cpu", 0.0)),
            "ram": float(metrics.get("ram", 0.0)),
            "gpu": float(metrics.get("gpu", 0.0)),
            "ram_used_mb": float(metrics.get("ram_used_mb", 0.0)),
            "ram_total_mb": float(metrics.get("ram_total_mb", 0.0)),
            "gpu_memory_used_mb": float(metrics.get("gpu_memory_used_mb", 0.0)),
            "gpu_memory_total_mb": float(metrics.get("gpu_memory_total_mb", 0.0)),
        }
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        c_cpu = ctypes.c_float(0.0)
        c_ram = ctypes.c_float(0.0)
        c_gpu = ctypes.c_float(0.0)
        c_ram_used = ctypes.c_float(0.0)
        c_ram_total = ctypes.c_float(0.0)
        c_gpu_used = ctypes.c_float(0.0)
        c_gpu_total = ctypes.c_float(0.0)

        if hasattr(_CORE_CTYPES, "astra_get_hardware_metrics_full"):
            _CORE_CTYPES.astra_get_hardware_metrics_full(
                ctypes.byref(c_cpu),
                ctypes.byref(c_ram),
                ctypes.byref(c_gpu),
                ctypes.byref(c_ram_used),
                ctypes.byref(c_ram_total),
                ctypes.byref(c_gpu_used),
                ctypes.byref(c_gpu_total),
            )
            ram_used = float(c_ram_used.value)
            ram_total = float(c_ram_total.value)
            gpu_used = float(c_gpu_used.value)
            gpu_total = float(c_gpu_total.value)
        else:
            _CORE_CTYPES.astra_get_hardware_metrics(
                ctypes.byref(c_cpu),
                ctypes.byref(c_ram),
                ctypes.byref(c_gpu),
            )
            ram_used = 0.0
            ram_total = 0.0
            gpu_used = 0.0
            gpu_total = 0.0

        if ram_total <= 0.0:
            try:
                import psutil
                vm = psutil.virtual_memory()
                ram_used = float(vm.used / (1024 * 1024))
                ram_total = float(vm.total / (1024 * 1024))
            except Exception:
                ram_total = 16384.0
                ram_used = ram_total * (float(c_ram.value) / 100.0)
        if gpu_total <= 0.0:
            gpu_total = 8192.0
            gpu_used = gpu_total * (float(c_gpu.value) / 100.0)

        return {
            "cpu_percent": float(c_cpu.value),
            "ram_percent": float(c_ram.value),
            "gpu_percent": float(c_gpu.value),
            "cpu": float(c_cpu.value),
            "ram": float(c_ram.value),
            "gpu": float(c_gpu.value),
            "ram_used_mb": ram_used,
            "ram_total_mb": ram_total,
            "gpu_memory_used_mb": gpu_used,
            "gpu_memory_total_mb": gpu_total,
        }
    else:
        import psutil
        vm = psutil.virtual_memory()
        cpu, ram = float(psutil.cpu_percent()), float(vm.percent)
        return {"cpu_percent": cpu, "ram_percent": ram, "gpu_percent": 0.0,
                "cpu": cpu, "ram": ram, "gpu": 0.0, "ram_used_mb": vm.used/1048576,
                "ram_total_mb": vm.total/1048576, "gpu_memory_used_mb": 0.0,
                "gpu_memory_total_mb": 0.0}


def start_audio_capture() -> bool:
    """Start WASAPI audio capture stream."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return bool(_CORE_PYO3.start_audio_capture())
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        return bool(_CORE_CTYPES.astra_start_audio_capture() == 1)
    else:
        return True


def stop_audio_capture() -> None:
    """Stop WASAPI audio capture stream."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        _CORE_PYO3.stop_audio_capture()
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        _CORE_CTYPES.astra_stop_audio_capture()


def is_voice_active() -> bool:
    """Return whether active human speech is currently detected by the VAD."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return bool(_CORE_PYO3.is_voice_active())
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        return bool(_CORE_CTYPES.astra_is_voice_active() == 1)
    else:
        return False


def get_audio_level() -> float:
    """Return the normalized microphone input amplitude level (0.0 to 1.0)."""
    if _CORE_BACKEND == "pyo3" and _CORE_PYO3:
        return float(_CORE_PYO3.get_audio_level())
    elif _CORE_BACKEND == "ctypes" and _CORE_CTYPES:
        return float(_CORE_CTYPES.astra_get_audio_level())
    else:
        return 0.0

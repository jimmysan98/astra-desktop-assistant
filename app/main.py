"""Astra Desktop Assistant — Main Application Entry Point & Orchestration Shell.

Module: astra_assistant.app.main
Reference Specification: ORIGINAL_REQUEST.md (R1, R2, R6), PROJECT.md (Features 7, 8, 9, 10, 22)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional

# Ensure package root is in sys.path
PROJECT_DIR = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

try:
    from astra_assistant.app import core_ffi
    HAS_CORE = core_ffi.streaming_core() is not None
except (ImportError, AttributeError):
    core_ffi = None
    HAS_CORE = False

try:
    import webview
    HAS_WEBVIEW = True
except ImportError:
    webview = None  # type: ignore
    HAS_WEBVIEW = False

from astra_assistant.app.bridge import AstraBridge, BridgeAPI
from astra_assistant.app.config import (
    DEFAULT_HOTKEY_MODIFIERS,
    DEFAULT_HOTKEY_STRING,
    DEFAULT_HOTKEY_VK,
    config,
)
from astra_assistant.app.flow_engine import FlowEngine
from astra_assistant.app.window_manager import WindowManager, Win32Utils

log_dir = Path.home() / ".astra_assistant"
try:
    log_dir.mkdir(parents=True, exist_ok=True)
    _file_handler = logging.FileHandler(log_dir / "astra.log", encoding="utf-8")
    _file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S"))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), _file_handler],
    )
except Exception:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
logger = logging.getLogger("astra_assistant.main")


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description="Astra Desktop Assistant Application Shell")
    parser.add_argument(
        "--check", "--test", "--test-mode",
        dest="test_mode",
        action="store_true",
        help="Run self-diagnostic checks on core FFI, bridge, window manager, and flows, then exit.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable pywebview and application debug output.",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Skip Windows notification area tray icon setup.",
    )
    parser.add_argument(
        "--no-hotkey",
        action="store_true",
        help="Skip global hotkey registration.",
    )
    return parser.parse_args()


def run_diagnostics() -> int:
    """Execute pre-flight environment checks for all application components."""
    print("=" * 68)
    print("ASTRA APPLICATION SHELL DIAGNOSTICS & SYSTEM CHECK")
    print("=" * 68)

    # 1. Check Python and platform
    print(f"Platform:       {sys.platform} ({sys.version.split()[0]})")
    print(f"Webview engine: {'Available' if HAS_WEBVIEW else 'Not installed'}")

    # 2. Check Core FFI status
    core_status = "PyO3 v1" if HAS_CORE else "Python WASAPI (no native v1)"
    print(f"Core FFI:       {core_status}")

    # 3. Check Window Manager resolution
    res_w, res_h = Win32Utils.get_screen_resolution()
    print(f"Display res:    {res_w}x{res_h}")

    # 4. Check Flow Engine
    engine = FlowEngine()
    flows = engine.get_flows()
    print(f"Flow engine:    {len(flows)} pre-configured workflows loaded")

    # 5. Check Bridge
    bridge = AstraBridge(flow_engine=engine)
    metrics = bridge.get_system_metrics()
    print(f"Bridge metrics: CPU={metrics.get('cpu')}%, RAM={metrics.get('ram')}%, GPU={metrics.get('gpu')}%")

    print("-" * 68)
    from astra_assistant.app.config import RESOURCES_DIR
    required = ["models/v5_6_ru.pt", "silero/silero_vad.onnx", "vosk/vosk-model-small-ru-0.22/am/final.mdl"]
    missing = [name for name in required if not (RESOURCES_DIR / name).is_file()]
    print("Offline assets:", missing or "present")
    if sys.platform == "win32":
        # Check the frozen UIA bindings and both sprites without opening a
        # window, reading a user's controls, or sending any kind of input.
        try:
            from astra_assistant.app.pc_cursor import _sprite
            from astra_assistant.app.pc_independent import _client
            with _client():
                _sprite(96, False)
                _sprite(96, True)
        except Exception:
            logger.exception("Independent input diagnostics failed")
            return 1
        logger.info("Independent input diagnostics passed (UI Automation and cursor graphics)")
        print("Independent input: available")
    if missing or not HAS_WEBVIEW:
        return 1
    print("=" * 68)
    return 0


def main() -> int:
    """Primary application entrypoint launching dual pywebview windows and system hooks."""
    args = parse_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled")

    # Self-diagnostic mode
    if args.test_mode:
        return run_diagnostics()

    logger.info("Starting Astra Desktop Assistant Shell...")

    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Astra.Desktop.Assistant")

    # 1. Initialize Rust Low-Level Core System Engine
    native_ready = HAS_CORE and core_ffi and core_ffi.streaming_core() is not None
    if native_ready:
        try:
            core_ffi.init_system()
            logger.info("Core system engine initialized successfully")
        except Exception as e:
            logger.warning(f"Core system engine init warning: {e}")

    # 2. Initialize Windows Notification Area System Tray (меню скрытых значков)
    if not args.no_tray and native_ready:
        try:
            base_dir = Path(__file__).resolve().parent.parent
            icon_candidates = [
                base_dir / "resources" / "icons" / "astra-v2.ico",
                base_dir / "ui" / "assets" / "astra.ico",
                Path.cwd() / "resources" / "icons" / "astra-v2.ico",
                Path.cwd() / "astra_assistant" / "resources" / "icons" / "astra-v2.ico",
            ]
            if getattr(sys, "frozen", False):
                exe_dir = Path(sys.executable).parent
                icon_candidates.insert(0, exe_dir / "resources" / "icons" / "astra-v2.ico")
                icon_candidates.insert(0, exe_dir / "_internal" / "resources" / "icons" / "astra-v2.ico")
                if hasattr(sys, "_MEIPASS"):
                    icon_candidates.insert(0, Path(sys._MEIPASS) / "resources" / "icons" / "astra-v2.ico")

            tray_icon = None
            for cand in icon_candidates:
                if cand.exists():
                    tray_icon = str(cand.resolve())
                    break

            core_ffi.setup_tray("Astra Assistant (Astra + Jarvis)", tray_icon)
            logger.info(f"System tray registered with Windows Shell (icon={tray_icon})")
        except Exception as e:
            logger.debug(f"System tray registration warning: {e}")

    # 3. Register Default Global Hotkey (Ctrl+Alt+A)
    if not args.no_hotkey and native_ready:
        try:
            hk_id = core_ffi.register_hotkey(config.DEFAULT_HOTKEY_MODIFIERS, config.DEFAULT_HOTKEY_VK)
            if hk_id > 0:
                logger.info(f"Global hotkey registered: {config.hotkey_shortcut} (ID={hk_id})")
            else:
                logger.warning(f"Could not register hotkey {config.hotkey_shortcut} (already in use)")
        except Exception as e:
            logger.debug(f"Hotkey registration warning: {e}")

    # 4. Instantiate Flow Engine and Window Manager
    flow_engine = FlowEngine()
    window_manager = WindowManager()

    # 5. Instantiate Central Python Bridge
    bridge = AstraBridge(window_manager=window_manager, flow_engine=flow_engine)

    # 6. Create Dual pywebview Windows
    if not HAS_WEBVIEW or webview is None:
        logger.error("pywebview is required to run the graphical application.")
        return 1

    try:
        avatar_win, dashboard_win = window_manager.create_windows(js_api=bridge, compact=True)
        bridge.attach_windows(avatar_win, dashboard_win)
        logger.info("Desktop command bar, avatar and chat initialized")
    except Exception as e:
        logger.error(f"Failed to create application windows: {e}")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                f"Не удалось инициализировать графические окна Astra Assistant:\n\n{e}",
                "Astra Assistant — Ошибка",
                0x00000010,
            )
        except Exception:
            pass
        return 1

    # 7. Start Background Telemetry & Event Workers
    try:
        bridge.start_background_workers()
    except Exception as e:
        logger.exception(f"Failed to start background workers: {e}")
        try:
            bridge.quit_app()
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    f"Не удалось запустить фоновые сервисы Astra Assistant:\n\n{e}",
                    "Astra Assistant — Ошибка",
                    0x00000010,
                )
            except Exception:
                pass
        return 1

    # 8. Start pywebview GUI Event Loop
    logger.info("Starting pywebview event loop...")
    try:
        # Use Edge Chromium (WebView2) backend on Windows
        from astra_assistant.app.ui_server import AstraUIServer
        webview.start(
            debug=args.debug,
            http_server=True,
            server=AstraUIServer,
            private_mode=False,
            storage_path=str(log_dir / "webview"),
        )
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received; shutting down")
    except Exception as e:
        logger.error(f"pywebview runtime error: {e}")
    finally:
        logger.info("Shutting down Astra application...")
        bridge.quit_app()

    return 0


if __name__ == "__main__":
    sys.exit(main())

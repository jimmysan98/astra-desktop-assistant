"""Astra Desktop Assistant — Bidirectional JS-Python RPC Bridge.

Module: astra_assistant.app.bridge
Reference Specification: ORIGINAL_REQUEST.md (R2), PROJECT.md (Feature 9, Interface Contracts)
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Union

try:
    from astra_assistant.app import core_ffi
    HAS_CORE = True
except (ImportError, AttributeError):
    core_ffi = None
    HAS_CORE = False

try:
    from astra_assistant.app.jarvis_engine import JarvisEngine
    HAS_JARVIS = True
except (ImportError, AttributeError):
    JarvisEngine = None  # type: ignore
    HAS_JARVIS = False

from astra_assistant.app.config import config
from astra_assistant.app.voice_access import VoiceAccess
from astra_assistant.app.flow_engine import FlowEngine
from astra_assistant.app.window_manager import WindowManager, Win32Utils

logger = logging.getLogger("astra_assistant.bridge")


from astra_assistant.app.desktop_api import DesktopAPI


class AstraBridge(DesktopAPI):
    """Central pywebview JS API class and bidirectional event bridge.

    Binds JavaScript frontend calls from avatar.html and dashboard.html to Python
    services, low-level Rust core telemetry/hotkeys/tray, TTS synthesis, and DAG flows.
    """

    def __init__(
        self,
        avatar_window: Optional[Any] = None,
        dashboard_window: Optional[Any] = None,
        window_manager: Optional[WindowManager] = None,
        flow_engine: Optional[FlowEngine] = None,
        metrics_source: Optional[Callable[[], Dict[str, float]]] = None,
    ) -> None:
        self.avatar_win = avatar_window
        self.dashboard_win = dashboard_window
        self.window_manager = window_manager
        self._caption_task = None
        self._pending_caption = None

        # Mark internal objects as non-serializable so pywebview JS reflection skips them
        for obj in (avatar_window, dashboard_window, window_manager):
            if obj is not None:
                try:
                    setattr(obj, "_serializable", False)
                except Exception:
                    pass

        # If window manager is provided but windows were not passed, extract them
        if self.window_manager:
            if not self.avatar_win and self.window_manager.avatar_win:
                self.avatar_win = self.window_manager.avatar_win
            if not self.dashboard_win and self.window_manager.dashboard_win:
                self.dashboard_win = self.window_manager.dashboard_win
        elif self.avatar_win or self.dashboard_win:
            self.window_manager = WindowManager(self.avatar_win, self.dashboard_win)
            try:
                setattr(self.window_manager, "_serializable", False)
            except Exception:
                pass

        self.flow_engine = flow_engine or FlowEngine()
        try:
            setattr(self.flow_engine, "_serializable", False)
        except Exception:
            pass

        # Jarvis Unified Subsystem
        if HAS_JARVIS and JarvisEngine:
            self.jarvis = JarvisEngine(on_command_dispatched=self._on_jarvis_event)
            try:
                setattr(self.jarvis, "_serializable", False)
            except Exception:
                pass
        else:
            self.jarvis = None

        self.click_through_enabled: bool = False

        # Injected callbacks for testing and custom pipeline interception
        self.metrics_source: Optional[Callable[[], Dict[str, float]]] = metrics_source
        self.flow_executor: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
        self.tts_speaker: Optional[Callable[[str, Optional[str]], Dict[str, Any]]] = None

        self._runtime = None
        self._settings_lock = threading.Lock()
        self._voices = VoiceAccess()
        for action in ("speak", "speak_tts"):
            self.flow_engine.register_action(action, self._flow_speak)

    def _flow_speak(self, params, ctx):
        result = self.speak_text(params["text"], params.get("voice_id"))
        if not result.get("queued"):
            raise RuntimeError(result.get("error") or "Не удалось поставить фразу в очередь.")

    # -----------------------------------------------------------------------
    # Window Attachment (for delayed initialization)
    # -----------------------------------------------------------------------
    def attach_windows(self, avatar_window: Any, dashboard_window: Any) -> None:
        """Bind live pywebview window references after window creation."""
        self.avatar_win = avatar_window
        self.dashboard_win = dashboard_window
        if self._runtime:
            self._bind_avatar_controls(self._runtime)
        for obj in (avatar_window, dashboard_window):
            if obj is not None:
                try:
                    setattr(obj, "_serializable", False)
                except Exception:
                    pass
        if self.window_manager:
            self.window_manager.avatar_win = avatar_window
            self.window_manager.dashboard_win = dashboard_window
        else:
            self.window_manager = WindowManager(avatar_window, dashboard_window)
            try:
                setattr(self.window_manager, "_serializable", False)
            except Exception:
                pass

    # -----------------------------------------------------------------------
    # JS API: Hardware Telemetry
    # -----------------------------------------------------------------------
    def get_system_metrics(self) -> Dict[str, float]:
        """Query CPU, RAM, and GPU utilization metrics.

        Returns:
            Dict[str, float]: {"cpu": float, "ram": float, "gpu": float}
        """
        # 1. Check custom metrics source (e.g. test harness)
        if self.metrics_source:
            raw = self.metrics_source()
            return {
                "cpu": float(raw.get("cpu_percent", raw.get("cpu", 0.0))),
                "ram": float(raw.get("ram_percent", raw.get("ram", 0.0))),
                "gpu": float(raw.get("gpu_percent", raw.get("gpu", 0.0))),
            }

        # 2. Check Rust Core FFI
        if HAS_CORE and core_ffi and hasattr(core_ffi, "get_hardware_metrics"):
            try:
                metrics = core_ffi.get_hardware_metrics()
                return {
                    "cpu": float(metrics.get("cpu_percent", metrics.get("cpu", 0.0))),
                    "ram": float(metrics.get("ram_percent", metrics.get("ram", 0.0))),
                    "gpu": float(metrics.get("gpu_percent", metrics.get("gpu", 0.0))),
                }
            except Exception as e:
                logger.debug(f"core_ffi get_hardware_metrics failed: {e}")

        raise RuntimeError("Telemetry unavailable")

    def get_click_through(self) -> bool:
        return self.click_through_enabled

    def get_telemetry(self) -> Dict[str, float]:
        """UI alias for get_system_metrics()."""
        return self.get_system_metrics()

    # -----------------------------------------------------------------------
    # JS API: Click-Through Toggle
    # -----------------------------------------------------------------------
    def toggle_click_through(self, enabled: bool) -> bool:
        """Toggle Win32 WS_EX_TRANSPARENT click pass-through on avatar overlay."""
        self.click_through_enabled = bool(enabled)

        if self.window_manager:
            self.window_manager.set_click_through(self.click_through_enabled)

        if self.avatar_win:
            if hasattr(self.avatar_win, "click_through"):
                self.avatar_win.click_through = self.click_through_enabled
            Win32Utils.set_click_through(self.avatar_win, self.click_through_enabled)

        return self.click_through_enabled

    # -----------------------------------------------------------------------
    # JS API: Speech Synthesis (TTS) & Lipsync
    # -----------------------------------------------------------------------
    def speak_text(self, text: str, voice_id: Optional[str] = None) -> Dict[str, Any]:
        if text is None or not str(text).strip():
            raise ValueError("Text cannot be empty")
        if self.tts_speaker:
            return self.tts_speaker(str(text), voice_id)
        if not self._runtime:
            return {"queued": False, "error": "Голосовой сервис не запущен"}
        if voice_id:
            self._voices.validate(voice_id)
        try:
            return self._runtime.submit(str(text), voice_id, speak_only=True)
        except RuntimeError:
            return {"queued": False, "error": "Голосовой сервис недоступен"}

    def speak(self, text: str, voice_id: Optional[str] = None) -> Dict[str, Any]:
        """UI alias for speak_text()."""
        return self.speak_text(text, voice_id)

    # -----------------------------------------------------------------------
    # JS API: Workflow DAG Execution
    # -----------------------------------------------------------------------
    def execute_flow(self, flow_data: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a workflow scenario graph.

        Returns:
            Dict containing success status and execution log.
        """
        try:
            if not self.flow_engine:
                raise RuntimeError("Исполнитель сценариев недоступен.")
            if self.flow_executor:
                return self.flow_executor(self.flow_engine.prepare(flow_data))
            return self.flow_engine.execute(flow_data)
        except Exception as exc:
            return {"success": False, "error": str(exc), "failed_node": getattr(exc, "node_id", None),
                    "executed_nodes": [], "log": [f"Сценарий отклонён. {exc}"]}

    def run_flow(self, flow_id: str) -> Dict[str, Any]:
        """UI alias to execute a registered workflow by ID."""
        if self.flow_engine:
            return self.flow_engine.run_flow_by_id(flow_id)
        return {"success": False, "error": "Flow engine not initialized"}

    # -----------------------------------------------------------------------
    # JS API: Window Orchestration
    # -----------------------------------------------------------------------
    def toggle_window(self, window_name: str) -> None:
        """Toggle visibility of 'avatar' or 'dashboard'."""
        if window_name not in ("avatar", "dashboard"):
            logger.debug(f"toggle_window ignored for unknown window '{window_name}'")
            return

        if self.window_manager:
            self.window_manager.toggle_window(window_name)
            return

        target = self.avatar_win if window_name == "avatar" else self.dashboard_win
        if target:
            is_vis = getattr(target, "visible", True)
            if is_vis:
                if hasattr(target, "hide"):
                    target.hide()
                if hasattr(target, "visible"):
                    target.visible = False
            else:
                if hasattr(target, "show"):
                    target.show()
                if hasattr(target, "visible"):
                    target.visible = True

    def on_avatar_click(self) -> None:
        if self.window_manager:
            self.window_manager.show_window("dashboard")
        if self.dashboard_win and hasattr(self.dashboard_win, "evaluate_js"):
            self.dashboard_win.evaluate_js("window.dispatchEvent(new Event('astra-open-chat'))")

    def open_avatar_pc(self) -> bool:
        """Focus the desktop command bar, with the chat as a fallback."""
        if not self.dashboard_win:
            return False
        if getattr(self.window_manager, "command_bar", None):
            self.window_manager.command_bar._show()
            return True
        if self.window_manager:
            self.window_manager.show_window("dashboard")
        self.dashboard_win.evaluate_js("window.dispatchEvent(new Event('astra-open-pc'))")
        return True

    def get_avatar_pc_state(self) -> Dict[str, bool]:
        rt = self._runtime
        return {"mic": bool(rt and rt.core.capture_running()),
                "active": bool(rt and rt.services.pc.active)}

    def toggle_avatar(self) -> None:
        """Toggle avatar overlay window."""
        self.toggle_window("avatar")

    def toggle_dashboard(self) -> None:
        """Toggle dashboard window."""
        self.toggle_window("dashboard")

    def window_minimize(self) -> None:
        """Minimize the dashboard window."""
        if self.window_manager:
            self.window_manager.minimize_window("dashboard")
        elif self.dashboard_win and hasattr(self.dashboard_win, "minimize"):
            self.dashboard_win.minimize()

    def window_maximize(self) -> None:
        """Maximize / restore the dashboard window."""
        if self.window_manager:
            self.window_manager.maximize_window("dashboard")
        elif self.dashboard_win and hasattr(self.dashboard_win, "restore"):
            self.dashboard_win.restore()

    def window_close(self) -> None:
        """Hide the dashboard window on close button click."""
        if self.window_manager:
            self.window_manager.hide_window("dashboard")
        elif self.dashboard_win and hasattr(self.dashboard_win, "hide"):
            self.dashboard_win.hide()

    def trigger_avatar_expression(self, expression_name: str, weight: float = 1.0) -> None:
        if self._runtime:
            self._runtime.pipeline.emit("avatar.cue", emotion=expression_name, gesture="none")

    def process_user_message(self, text: str) -> Dict[str, Any]:
        if not self._runtime or not isinstance(text, str) or not text.strip():
            return {"handled": False, "message": "Чат недоступен или ввод пуст"}
        try:
            result = self._runtime.submit(text)
        except RuntimeError:
            return {"handled": False, "message": "Чат недоступен"}
        return {"handled": result.get("queued") is True, **result}

    def execute_jarvis_action(self, action_id: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute a specific action by ID from the Jarvis catalog."""
        if not self.jarvis:
            return {"success": False, "error": "Jarvis engine not initialized"}

        method_map = {
            "mute_volume": self.jarvis.executor.mute_volume,
            "volume_up": lambda: self.jarvis.executor.volume_up(4),
            "volume_down": lambda: self.jarvis.executor.volume_down(4),
            "set_volume": lambda: self.jarvis.executor.set_volume_approx((params or {}).get("level", 50)),
            "lock_workstation": self.jarvis.executor.lock_workstation,
            "empty_recycle_bin": self.jarvis.executor.empty_recycle_bin,
            "task_manager": self.jarvis.executor.open_task_manager,
            "take_screenshot": self.jarvis.executor.take_screenshot,
            "minimize_all": self.jarvis.executor.minimize_all,
            "open_browser": lambda: self.jarvis.executor.open_browser((params or {}).get("url", "https://google.com")),
            "open_calculator": self.jarvis.executor.open_calculator,
            "tell_joke": self.jarvis.executor.tell_joke,
            "greeting": self.jarvis.executor.jarvis_greeting,
        }

        func = method_map.get(action_id)
        if not func:
            return {"success": False, "error": f"Unknown action: {action_id}"}

        try:
            res = func()
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        if res.get("error"):
            return {"success": False, "error": res["error"]}
        self._on_jarvis_event(res)
        if res.get("message") and self._runtime:
            self.speak_text(res["message"])
        return {"success": True, "result": res}

    def toggle_mute(self) -> Dict[str, Any]:
        """Toggle system volume mute state via Jarvis executor."""
        return self.execute_jarvis_action("mute_volume")

    def get_jarvis_catalog(self) -> List[Dict[str, Any]]:
        """Return catalog of all Jarvis automation commands for UI display."""
        if self.jarvis:
            return self.jarvis.get_catalog()
        return []

    def get_assistant_persona(self) -> str:
        """Return current persona ('astra', 'jarvis', 'hybrid')."""
        if self.jarvis:
            return self.jarvis.persona
        return "astra"

    def set_assistant_persona(self, persona: str) -> str:
        """Switch persona ('astra', 'jarvis', 'hybrid')."""
        if self.jarvis and persona in ("astra", "jarvis", "hybrid"):
            self.jarvis.persona = persona
            logger.info(f"Assistant persona switched to: {persona}")
        return self.get_assistant_persona()

    # Aliases for persona management
    get_persona = get_assistant_persona
    set_persona = set_assistant_persona

    def get_jarvis_voice_packs(self) -> List[str]:
        """Return list of available voice packs (e.g. ['jarvis-howdy', 'jarvis-remaster'])."""
        if self.jarvis:
            return self.jarvis.sound.available_packs
        return []

    def set_jarvis_voice_pack(self, pack_name: str) -> bool:
        """Switch active Jarvis voice pack."""
        if self.jarvis:
            return self.jarvis.sound.set_pack(pack_name)
        return False

    def play_jarvis_sound(self, cue_name: str) -> bool:
        """Play requested Jarvis sound cue natively or via avatar overlay."""
        if not self.jarvis:
            return False
        return self.jarvis.sound.play_native(cue_name)

    def toggle_offline_stt(self, enabled: bool) -> bool:
        if not isinstance(enabled, bool):
            raise ValueError("Expected a boolean")
        ok = bool(self._runtime and self._runtime.capture(enabled))
        if ok:
            bar = getattr(getattr(self, "window_manager", None), "command_bar", None)
            if bar is not None:
                bar._signal()
        return ok

    def get_offline_stt_state(self) -> Dict[str, Any]:
        rt = self._runtime
        return {"available": rt is not None, "running": bool(rt and rt.core.capture_running()),
                "error": (rt.capture_error or rt.core.audio_error()) if rt else "Ядро не запущено"}

    def _on_jarvis_event(self, res: Dict[str, Any]) -> None:
        if self._runtime:
            self._runtime.pipeline.emit("action.done", action=res.get("action"), message=res.get("message"))

    def get_ws_config(self):
        if not self._runtime:
            raise RuntimeError("Локальный сервис не запущен")
        return {"url": self._runtime.url, "token": self._runtime.token}

    def get_voice_access(self):
        return self._voices.status()

    def set_voice_access(self, provider, enabled, key="", forget=False):
        try:
            state = self._voices.change(provider, enabled, key, forget)
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Windows не удалось сохранить ключ в профиле пользователя."}
        if forget or not enabled:
            if self._runtime:
                self._runtime.revoke_voice(provider)
            with self._settings_lock:
                if config.voice_id.startswith(provider + ":"):
                    config.voice_id = "xenia"
                    try:
                        config.save()
                    except OSError:
                        logger.warning("Cannot save fallback voice after disconnect")
        return state

    def search_fish_voices(self, title="", page=1, mine=False):
        try:
            return asyncio.run(self._voices.search(title, page, mine))
        except Exception:
            return {"error": "Не удалось открыть каталог Fish Audio."}

    def get_settings(self):
        return {"theme": config.theme, "mode": config.mode,
                "voice": self._voices.effective(config.voice_id)}

    def save_settings(self, settings: dict):
        if not isinstance(settings, dict) or set(settings) != {"theme", "mode", "voice"}:
            raise ValueError("Нужны тема, режим и голос")
        if settings["theme"] not in ("obsidian","titan","ember","steel","aurora","pearl"):
            raise ValueError("Неизвестная тема")
        if settings["mode"] not in ("chat","task","code","game"):
            raise ValueError("Неизвестный режим")
        self._voices.validate(settings["voice"])
        with self._settings_lock:
            new = replace(config, mode=settings["mode"], theme=settings["theme"], voice_id=settings["voice"])
            new.save()
            config.mode, config.theme, config.voice_id = new.mode, new.theme, new.voice_id
            return self.get_settings()

    def quit_app(self) -> None:
        """Cleanly terminate application stack and background workers."""
        logger.info("AstraBridge: quit_app requested")
        self.stop_background_workers()

        if self.window_manager:
            self.window_manager.close_all()

        if HAS_CORE and core_ffi and hasattr(core_ffi, "shutdown_system"):
            try:
                core_ffi.shutdown_system()
            except Exception as e:
                logger.debug(f"core_ffi.shutdown_system error: {e}")

    # -----------------------------------------------------------------------
    # Push Events to UI
    # -----------------------------------------------------------------------
    def push_telemetry(self, metrics: Dict[str, float]) -> None:
        """Dispatch 'astra-telemetry' CustomEvent to both UI windows."""
        detail_json = json.dumps(metrics)
        script = f"window.dispatchEvent(new CustomEvent('astra-telemetry', {{ detail: {detail_json} }}));"
        if self.dashboard_win and hasattr(self.dashboard_win, "evaluate_js"):
            self.dashboard_win.evaluate_js(script)
        if self.avatar_win and hasattr(self.avatar_win, "evaluate_js"):
            self.avatar_win.evaluate_js(script)

    def push_hotkey(self, action: str = "toggle") -> None:
        """Dispatch 'astra-hotkey' CustomEvent to both UI windows."""
        detail_json = json.dumps({"action": action})
        script = f"window.dispatchEvent(new CustomEvent('astra-hotkey', {{ detail: {detail_json} }}));"
        if self.dashboard_win and hasattr(self.dashboard_win, "evaluate_js"):
            self.dashboard_win.evaluate_js(script)
        if self.avatar_win and hasattr(self.avatar_win, "evaluate_js"):
            self.avatar_win.evaluate_js(script)

    # -----------------------------------------------------------------------
    # Background Workers: Telemetry Pusher, Hotkeys, Tray
    # -----------------------------------------------------------------------
    def _bind_avatar_controls(self, runtime):
        runtime.pipeline.avatar_controls = bool(self.avatar_win)
        runtime.pipeline.avatar_caption = self._queue_caption if self.avatar_win else None
        runtime.pipeline.dashboard_window = self.dashboard_win
        runtime.services.pc.show_review = self._show_pc_review if self.dashboard_win else None

    def _show_pc_review(self):
        # A voice command can arrive while the dashboard is minimized.
        if self.window_manager:
            self.window_manager.show_window("dashboard")
        else:
            self.dashboard_win.show()

    def _queue_caption(self, caption):
        # Called on the runtime loop. Coalesce missed phrases if the WebView is
        # busy and keep its synchronous native call off the playback path.
        self._pending_caption = caption
        if self._caption_task is None or self._caption_task.done():
            self._caption_task = asyncio.create_task(self._deliver_captions())

    async def _deliver_captions(self):
        while self._pending_caption is not None:
            caption, self._pending_caption = self._pending_caption, None
            window = self.avatar_win
            send = getattr(window, "run_js", None) or getattr(window, "evaluate_js", None)
            if not callable(send):
                continue
            payload = json.dumps({"type": "avatar.overlay", "caption": caption})
            try:
                await asyncio.to_thread(send, f"window.avatarController?.receive({payload})")
            except Exception:
                # The avatar can be reloaded or closed while the voice continues.
                logger.debug("Avatar caption unavailable")

    def start_background_workers(self) -> None:
        if self._runtime is not None:
            return
        from .runtime import Runtime
        runtime = Runtime(core_ffi.streaming_core() if HAS_CORE else None, self._system_event)
        self._voices = runtime.access
        self._bind_avatar_controls(runtime)
        if self.window_manager and getattr(self.window_manager, "command_bar", None):
            self.window_manager.command_bar._bind(runtime)
        runtime.start()
        self._runtime = runtime
        if self.window_manager and hasattr(self.window_manager, "overlay"):
            self.window_manager.overlay.restore(runtime.services.avatar_anchor, runtime.services.avatar_scale)
        if self.jarvis:
            self.jarvis.executor.core = runtime.core

    def stop_background_workers(self) -> None:
        runtime, self._runtime = self._runtime, None
        if runtime:
            runtime.close()

    def _system_event(self, kind: str) -> None:
        if kind == "hotkey":
            for _ in core_ffi.poll_hotkey_events():
                if getattr(self.window_manager, "command_bar", None):
                    self.window_manager.command_bar._toggle()
                elif self.window_manager:
                    self.window_manager.toggle_all()
                else:
                    self.toggle_avatar()
            return
        for action in core_ffi.poll_tray_events():
            if action == "toggle_overlay":
                self.toggle_avatar()
            elif action == "toggle_dashboard":
                self.toggle_dashboard()
            elif action == "toggle_persona":
                order = ["hybrid", "jarvis", "astra"]
                current = self.get_persona()
                self.set_persona(order[(order.index(current) + 1) % len(order)])
            elif action == "toggle_mute":
                self.toggle_mute()
            elif action == "quit":
                threading.Thread(target=self.quit_app, daemon=True).start()
                break


BridgeAPI = AstraBridge

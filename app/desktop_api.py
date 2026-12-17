"""WebView endpoints for desktop preferences and explicitly invoked tools."""
import asyncio
import json
import os
from urllib.parse import urlsplit

from .assistant_services import AssistantError, weather, web_url, normalize
from .voice_access import offline
from .overlay import ANCHORS, initial_pose


class DesktopAPI:
    def _wasapi_inputs(self, refresh: bool = False):
        rt = getattr(self, "_runtime", None)
        if not rt or rt.native:
            return [], ""
        import sounddevice as sd

        if refresh and not rt.core.capture_running():
            io_lock = getattr(rt.core, "_io", None)
            with rt.capture_lock:
                if not rt.core.capture_running():
                    can_reinit = False
                    if io_lock is not None:
                        with io_lock:
                            can_reinit = getattr(rt.core, "_out", None) is None
                            if can_reinit and hasattr(sd, "_terminate") and hasattr(sd, "_initialize"):
                                try:
                                    sd._terminate()
                                    sd._initialize()
                                except Exception:
                                    pass
                    elif getattr(rt.core, "_out", None) is None and hasattr(sd, "_terminate") and hasattr(sd, "_initialize"):
                        try:
                            sd._terminate()
                            sd._initialize()
                        except Exception:
                            pass

        host = next((h for h in sd.query_hostapis() if h.get("name") == "Windows WASAPI"), None)
        if not host:
            return [], ""
        devices = sd.query_devices()
        default_idx = host.get("default_input_device", -1)
        default_name = ""
        if isinstance(default_idx, int) and 0 <= default_idx < len(devices):
            if devices[default_idx].get("max_input_channels"):
                default_name = devices[default_idx]["name"]
        names = []
        seen = set()
        for i in host.get("devices", ()):
            if not (0 <= i < len(devices)):
                continue
            dev = devices[i]
            if dev.get("max_input_channels"):
                name = dev["name"]
                if name not in seen:
                    seen.add(name)
                    names.append(name)
        return names, default_name

    def save_note_markdown(self, tab, content):
        from .note_export import export_markdown
        return export_markdown(getattr(self, "dashboard_win", None), tab, content)

    def get_avatar(self):
        if not getattr(self, "_runtime", None):
            return {"kind": "3d", "custom": False}
        svc = self._runtime.services
        with svc.lock:
            try:
                entry = svc.avatars.resolve(svc.avatar, svc.avatar_model)
            except (ValueError, OSError):
                entry = svc.avatars.preferred(svc.avatar)
            return {**entry, "custom": entry["model"] == "white-haired-girl"}

    def get_avatar_library(self):
        if not getattr(self, "_runtime", None):
            return []
        return self._runtime.services.avatars.entries()

    def choose_avatar_file(self):
        win = getattr(self, "dashboard_win", None)
        if not win or not getattr(self, "_runtime", None):
            return None
        from webview import FileDialog
        selected = win.create_file_dialog(FileDialog.OPEN, allow_multiple=False,
                                          file_types=("Аватар (*.vrm;*.png;*.jpg;*.jpeg;*.webp)",))
        if not selected:
            return None
        try:
            return self._runtime.services.avatars.install(selected[0])
        except ValueError as exc:
            return {"error": str(exc)}
        except OSError:
            return {"error": "Не удалось прочитать или сохранить аватар."}

    def get_avatar_chunk(self, model, offset):
        return self._runtime.services.avatars.read_chunk(model, offset)

    def set_avatar(self, kind, model=None):
        if not getattr(self, "_runtime", None):
            raise RuntimeError("Локальный сервис не запущен")
        svc = self._runtime.services
        with svc.lock:
            previous_anchor = svc.avatar_anchor
            svc.save(avatar=kind, avatar_model=model)
            anchor = svc.avatar_anchor
            state = self.get_avatar()
        # Switching away from Kujira keeps the same ledge, in a supported pose.
        wm = getattr(self, "window_manager", None)
        if anchor != previous_anchor and wm and hasattr(wm, "set_avatar_anchor"):
            wm.set_avatar_anchor(anchor, feet=.97)
        self._runtime.pipeline.emit("avatar.cue", **state)
        return state

    def avatar_gesture(self, emotion, gesture):
        if emotion not in ("happy", "sad", "angry", "surprised", "neutral") or gesture not in ("none", "wave"):
            raise ValueError("Неизвестная эмоция")
        if getattr(self, "_runtime", None):
            self._runtime.pipeline.emit("avatar.cue", emotion=emotion, gesture=gesture)

    def get_overlay_state(self):
        wm = getattr(self, "window_manager", None)
        if wm and hasattr(wm, "get_overlay_state"):
            return wm.get_overlay_state()
        return {
            "anchor": "free",
            "pose": "standing",
            "hotkey": "Alt+Z",
            "hotkey_active": False,
            "visible": True,
            "fullscreen": False,
            "running": False,
            "click_through": bool(getattr(self, "click_through_enabled", False)),
        }

    def set_avatar_anchor(self, anchor, feet=None):
        if anchor not in ANCHORS:
            raise ValueError("Неизвестная позиция")
        if feet is not None:
            if isinstance(feet, bool) or not isinstance(feet, (int, float)) or not (0.3 <= float(feet) <= 1.0):
                raise ValueError("Некорректное смещение по высоте")
            feet = float(feet)
        rt = getattr(self, "_runtime", None)
        if rt:
            rt.services.save(avatar_anchor=anchor)
        wm = getattr(self, "window_manager", None)
        if wm and hasattr(wm, "set_avatar_anchor"):
            state = wm.set_avatar_anchor(anchor, feet=feet)
        else:
            state = self.get_overlay_state()
            state["anchor"] = anchor
            state["pose"] = initial_pose(anchor)
        if rt and getattr(rt, "pipeline", None):
            rt.pipeline.emit("avatar.overlay", anchor=state["anchor"], pose=state["pose"],
                             hotkey=state.get("hotkey", ""))
        return state

    def set_avatar_scale(self, scale):
        if not getattr(self, "_runtime", None):
            raise RuntimeError("Локальный сервис не запущен")
        self._runtime.services.save(avatar_scale=scale)
        wm = getattr(self, "window_manager", None)
        if wm and hasattr(wm, "overlay"):
            wm.overlay.set_scale(scale)
        return scale

    def hold_avatar(self, active):
        wm = getattr(self, "window_manager", None)
        if wm and hasattr(wm, "overlay"):
            wm.overlay.hold(active)

    def move_avatar(self, x, y):
        if not all(type(v) in (float, int) and 0 <= v <= 1 for v in (x, y)):
            raise ValueError("Некорректная позиция")
        wm = getattr(self, "window_manager", None)
        if not wm or not wm.overlay.move_to_cursor(x, y):
            return False
        rt = getattr(self, "_runtime", None)
        if rt and rt.services.avatar_anchor != "free":
            rt.services.save(avatar_anchor="free")
        return True

    def get_profile(self):
        if not getattr(self, "_runtime", None):
            return {"error": "Локальный сервис не запущен."}
        s = self._runtime.services
        return dict(s.profile, offline=offline(), keys=s.keys.status(), native=bool(self._runtime.native))

    def get_microphones(self, refresh: bool = False):
        names, _ = self._wasapi_inputs(refresh=bool(refresh))
        return names

    def get_audio_input_state(self, refresh: bool = False):
        rt = getattr(self, "_runtime", None)
        if not rt:
            return {
                "devices": [],
                "default": "",
                "selected": "",
                "active": "",
                "running": False,
                "available": False,
                "native": False,
                "error": "Ядро не запущено",
            }
        error = ""
        try:
            devices, default_name = self._wasapi_inputs(refresh=bool(refresh))
        except Exception:
            devices, default_name = [], ""
            error = "Не удалось получить список микрофонов Windows WASAPI."
        selected = rt.services.profile["microphone"]
        active = selected or default_name
        running = bool(rt.core.capture_running()) if hasattr(rt.core, "capture_running") else False
        capture_err = (getattr(rt, "capture_error", "") or (rt.core.audio_error() if hasattr(rt.core, "audio_error") else ""))
        return {
            "devices": devices,
            "default": default_name,
            "selected": selected,
            "active": active,
            "running": running,
            "available": not bool(rt.native),
            "native": bool(rt.native),
            "error": capture_err or error,
        }

    def save_profile(self, profile):
        r = getattr(self, "_runtime", None)
        if not r:
            return {"error": "Локальный сервис не запущен."}
        try:
            p = r.services.validate(profile, check_folder=not isinstance(profile, dict)
                                    or profile.get("folder") != r.services.profile["folder"])
            if not offline() and p["provider"] != "none":
                r.services.keys.require(p["provider"])
            should_cancel = False
            with r.capture_lock:
                old = r.services.profile["microphone"]
                changed = not r.native and old != p["microphone"]
                if changed and p["microphone"] and p["microphone"] not in self.get_microphones():
                    raise ValueError("Выбранный микрофон не найден.")
                restart = changed and r.core.capture_running()
                if restart:
                    if not r.capture(False):
                        raise ValueError("Не удалось освободить микрофон.")
                try:
                    if changed:
                        r.core.microphone = p["microphone"]
                    if restart and not r.capture(True):
                        raise ValueError("Не удалось открыть выбранное устройство.")
                    previous = r.services.thread_id
                    r.services.save(profile=p)
                    if hasattr(r.core, "set_speech_pause"):
                        r.core.set_speech_pause(p["pause_ms"])
                    if not r.native:
                        r.core.wake_only = p["wake_only"]
                    should_cancel = previous != r.services.thread_id or (changed and restart)
                except Exception:
                    if changed:
                        r.core.microphone = old
                    if restart and r.capture(False):
                        r.capture(True)
                    raise
            if should_cancel and hasattr(r, "cancel_dialogue"):
                try:
                    r.cancel_dialogue()
                except Exception:
                    pass
            return {"ok": True}
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Проверьте устройство и права записи профиля."}

    def new_conversation(self, history=None):
        if not getattr(self, "_runtime", None):
            return False
        try:
            self._runtime.services.reset_thread(history)
        except ValueError:
            return False
        if hasattr(self._runtime, "cancel_dialogue"):
            self._runtime.cancel_dialogue()
        return True

    def memory_records(self, scope="user", offset=0):
        try:
            entries = asyncio.run(self._runtime.pipeline.memory.records(scope, offset))
            return {"records": entries[:10], "more": len(entries) > 10}
        except Exception:
            return {"error": "Не удалось прочитать сохранённые записи."}

    def forget_record(self, scope, row_id, text):
        try:
            if asyncio.run(self._runtime.pipeline.memory.forget(scope, row_id, text)):
                return {"ok": True}
        except Exception:
            pass
        return {"error": "Запись не найдена или изменилась. Обновите список."}

    def get_commands(self):
        if not getattr(self, "_runtime", None):
            return []
        return list(self._runtime.services.commands.values())

    def run_command(self, phrase, announce=False):
        runtime = getattr(self, "_runtime", None)
        if not runtime:
            return {"error": "Локальный сервис не запущен."}
        row = runtime.services.commands.get(normalize(phrase)) if isinstance(phrase, str) else None
        if not row or not row["enabled"]:
            return {"error": "Команда не найдена или отключена."}
        if row["action"] == "say":
            try:
                result = runtime.submit(row["target"], speak_only=True)
            except (RuntimeError, ValueError):
                return {"error": "Голосовой сервис недоступен."}
            if not isinstance(result, dict) or result.get("queued") is not True:
                return {"error": "Не удалось поставить фразу в очередь."}
            return {"ok": True, "message": "Фраза передана на озвучку."}
        if announce and row.get("reply") != "" and runtime.services.profile["volume"]:
            launch = runtime.services.prepare_launch(row)
            if isinstance(launch, str):
                return {"error": launch}
            try:
                result = runtime.submit(launch.reply, speak_only=True, launch=launch)
            except (RuntimeError, ValueError):
                return {"error": "Голосовой сервис недоступен."}
            if not isinstance(result, dict) or result.get("queued") is not True:
                return {"error": "Не удалось поставить команду в очередь."}
            return {"ok": True, "message": "Запуск после озвучки.", "id": result.get("id")}
        message = runtime.services.execute(row)
        return {"ok": True, "message": message} if message == "Готово." else {"error": message}

    def choose_command_file(self):
        win = getattr(self, "dashboard_win", None)
        if not win:
            return ""
        from webview import FileDialog
        selected = win.create_file_dialog(FileDialog.OPEN, allow_multiple=False,
                                          file_types=("Программа (*.exe)",))
        return str(selected[0]) if selected else ""

    def media_key(self, action):
        if not getattr(self, "_runtime", None):
            return False
        media = {"prev": "previous", "next": "next", "toggle": "toggle"}.get(action)
        return bool(media and self._runtime.core.media_control(media))

    def save_commands(self, commands):
        if not getattr(self, "_runtime", None):
            return {"error": "Локальный сервис не запущен."}
        try:
            self._runtime.services.save(commands=commands)
            return {"ok": True}
        except ValueError as exc:
            return {"error": str(exc)}
        except OSError:
            return {"error": "Не удалось записать команды."}

    def set_ai_key(self, provider, key, forget=False):
        if not getattr(self, "_runtime", None):
            return {"error": "Локальный сервис не запущен."}
        try:
            services = self._runtime.services
            reset = False
            with services.lock:
                keys = services.keys.change(provider, not forget, key, forget)
                if provider == services.profile["provider"]:
                    if forget:
                        reset = True
                        services.save(profile=dict(services.profile, provider="none", model=""))
                    elif key:
                        services.reset_thread()
                    if hasattr(self._runtime, "cancel_dialogue"):
                        self._runtime.cancel_dialogue()
            return {"keys": keys, "reset": reset}
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Windows не удалось сохранить ключ."}

    def list_models(self, provider):
        if not getattr(self, "_runtime", None):
            return {"error": "Локальный сервис не запущен."}
        from . import cloud_ai
        try:
            key = self._runtime.services.keys.require(provider)
            return {"models": asyncio.run(cloud_ai.models(provider, key))}
        except Exception:
            return {"error": "Каталог недоступен. Проверьте ключ или введите ID вручную."}

    def get_weather(self):
        if not getattr(self, "_runtime", None):
            return {"error": "Локальный сервис не запущен."}
        try:
            return asyncio.run(weather(self._runtime.services.profile))
        except AssistantError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Сервис погоды временно недоступен."}

    def open_search_once(self, token):
        runtime = getattr(self, "_runtime", None)
        return bool(runtime and isinstance(token, str) and runtime.services.open_search_once(token))

    def open_source(self, url):
        if not getattr(self, "_runtime", None) or offline() or not self._runtime.services.profile["web"]:
            return False
        try:
            os.startfile(web_url(url))
            return True
        except (OSError, ValueError, TypeError):
            return False

    def mcp_request(self, tool="", arguments=None):
        if not getattr(self, "_runtime", None):
            return {"error": "Локальный сервис не запущен."}
        from .mcp_manager import MCPManager, MCPServerConfig
        p = self._runtime.services.profile
        url = p["mcp_url"]
        if not url or not p["mcp_tools"].strip():
            return {"error": "Сохраните адрес и имена разрешённых инструментов."}
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1") and (offline() or not p["web"]):
            return {"error": "Для удалённого MCP разрешите интернет."}

        async def request():
            names = frozenset(n.strip() for n in p["mcp_tools"].split(",") if n.strip())
            cfg = MCPServerConfig(allowed_tools=names, transport="streamable_http", url=url,
                                  require_cloud_opt_in=False)
            async with MCPManager({"custom": cfg}) as m:
                if tool:
                    return await m.call_tool("custom", tool, {} if arguments is None else arguments)
                return await m.list_tools("custom")

        try:
            result = asyncio.run(request())
            return {"result": json.dumps(result, ensure_ascii=False, indent=2)[:8000]}
        except Exception:
            return {"error": "Проверьте адрес MCP, список инструментов и параметры вызова."}

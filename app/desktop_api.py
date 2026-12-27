"""WebView endpoints for desktop preferences and explicitly invoked tools."""
import asyncio
import json
import os
import sqlite3
import time
from urllib.parse import urlsplit

from .assistant_services import AssistantError, weather, web_url, normalize
from .attachments import FileError, ScreenView
from .voice_access import offline, sync_wake_only
from .overlay import ANCHORS, initial_pose


class DesktopAPI:
    def _wasapi_inputs(self, refresh: bool = False):
        rt = getattr(self, "_runtime", None)
        if not rt:
            return [], ""
        if rt.native:
            inputs = getattr(rt.core, "audio_inputs", None)
            return inputs() if callable(inputs) else ([], "")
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

    def resolve_pc_review(self, token, index, independent=False):
        rt = getattr(self, "_runtime", None)
        return bool(rt and isinstance(token, str) and rt.services.pc.resolve(token, index, independent))

    def pc_review_pending(self, token):
        """A click can race a voice response before WebView receives review.done."""
        rt = getattr(self, "_runtime", None)
        return bool(rt and isinstance(token, str)
                    and token == rt.services.pc.review_token(rt.services.thread_id))

    def allow_pc_model(self, token):
        rt = getattr(self, "_runtime", None)
        return bool(rt and isinstance(token, str) and rt.services.pc.remember_model(token))

    def pc_preferences(self):
        rt = getattr(self, "_runtime", None)
        if rt and rt.services.pc.live:
            svc = rt.services
            return dict(mode=svc.pc_mode, cloud=svc.pc_cloud, model=svc.profile["model"])

    def command_bar_connected(self, ready):
        bar = getattr(getattr(self, "window_manager", None), "command_bar", None)
        if bar and type(ready) is bool:
            bar._connection(ready)

    def _change_pc(self, **changes):
        rt = getattr(self, "_runtime", None)
        if not rt or not rt.services.pc.live:
            return False
        try:
            rt.services.save(**changes)
        except (ValueError, OSError):
            return False
        manager = getattr(self, "window_manager", None)
        if manager and manager.command_bar:
            manager.command_bar._signal()
        return True

    def set_pc_mode(self, mode):
        return mode in ("direct", "background", "review") and self._change_pc(pc_mode=mode)

    def set_wake_only(self, enabled):
        if type(enabled) is not bool:
            return False
        rt = getattr(self, "_runtime", None)
        if not rt:
            return False
        svc = rt.services
        try:
            svc.save(profile=dict(svc.profile, wake_only=enabled))
        except (ValueError, OSError):
            return False
        sync_wake_only(rt.core, enabled)
        if getattr(svc.pc, "live", None) is not None:
            svc.pc.live.hands_free = (not enabled) and bool(rt.core.capture_running())
        manager = getattr(self, "window_manager", None)
        if manager and manager.command_bar:
            manager.command_bar._signal()
        return True

    def forget_pc_model(self):
        return self._change_pc(pc_cloud=False)

    def start_pc_task(self, token, indices, independent=False):
        """Grant one automatic run using only choices from its initial review."""
        rt = getattr(self, "_runtime", None)
        return bool(rt and isinstance(token, str) and rt.services.pc.start_task(token, indices, independent))

    def pc_preview(self, token):
        rt = getattr(self, "_runtime", None)
        if rt and isinstance(token, str):
            return rt.services.pc.preview(token)

    def stop_pc_control(self):
        rt = getattr(self, "_runtime", None)
        if not rt:
            return False
        bar = getattr(getattr(self, "window_manager", None), "command_bar", None)
        registering = bool(bar and bar._cancel_registration() is True)
        if hasattr(rt, "stop_pc"):
            return bool(rt.stop_pc()) or registering
        return bool(rt.services.pc.stop()) or registering

    def prepare_chat_file(self, name, data):
        from .attachments import FileError, prepare
        try:
            svc = self._runtime.services
            thread = svc.thread_id
            file = prepare(name, data)
            return file.preview(svc.attachments.put(thread, file))
        except FileError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Не удалось прочитать файл. Проверьте формат и содержимое."}

    def capture_chat_screen(self):
        from .attachments import screenshot
        try:
            svc = self._runtime.services
            thread, view = svc.thread_id, svc.screen
            file = screenshot(getattr(self, "dashboard_win", None), display_id=view.display_id)
            with svc.lock:
                if thread != svc.thread_id or view is not svc.screen:
                    return {"error": "Чат или экран изменился. Сделайте снимок заново."}
                return file.preview(svc.attachments.put(thread, file))
        except FileError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Не удалось снять экран."}

    def screen_preview(self, token):
        svc = self._runtime.services
        try:
            return svc.attachments.get(svc.thread_id, token).preview(token)
        except (TypeError, ValueError):
            return None

    def screen_cloud_status(self):
        svc = self._runtime.services
        return {"enabled": svc.screen.cloud and not offline(), "offline": offline()}

    def set_screen_cloud(self, enabled):
        svc = self._runtime.services
        with svc.lock:
            cloud = enabled is True and not offline() and svc.profile["provider"] != "none"
            display_id = svc.screen.display_id
            if cloud:
                state = self._screen_settings()
                if state.get("error"):
                    return False
                display_id = state["selected"] or state["displays"][0]["id"]
            svc.screen = ScreenView(display_id, cloud)
            return cloud

    def _screen_settings(self, *, select=None, start=False):
        from . import displays
        svc = self._runtime.services
        with svc.lock:
            rows, error = [], ""
            try:
                rows = displays.list_displays()
                if not rows:
                    raise FileError("Не найден доступный экран.")
                current = svc.screen
                selected = current.display_id if select is None else select
                if selected == "":
                    selected = rows[0]["id"]
                if not any(d["id"] == selected for d in rows):
                    raise FileError("Набор экранов изменился. Выберите экран заново.")
                if select is not None:
                    svc.screen = ScreenView(selected)
                elif start:
                    svc.screen = ScreenView(selected, current.cloud, time.monotonic() + 600)
            except FileError as exc:
                error = str(exc)
            except Exception:
                error = "Не удалось получить список экранов."
            if error:
                # After a hot-plug never apply an existing grant to a different monitor.
                svc.screen = ScreenView(svc.screen.display_id)
            view = svc.screen
            return dict(displays=rows, selected=view.display_id, remaining=view.remaining,
                        **self.screen_cloud_status(), **({"error": error} if error else {}))

    def screen_status(self):
        return self._screen_settings()

    def select_screen(self, display_id):
        return self._screen_settings(select=display_id)

    def set_screen_mode(self, enabled):
        if enabled is not True:
            self._runtime.services.stop_screen_mode()
        return self._screen_settings(start=enabled is True)

    def send_chat_files(self, turn_id, text, mode, tokens, chat_id):
        import re
        from .attachments import MAX_FILES
        from .pipeline import MODES
        rt = self._runtime
        try:
            if (not isinstance(tokens, list) or not 1 <= len(tokens) <= MAX_FILES
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", turn_id) or mode not in MODES):
                raise ValueError
            with rt.services.lock:
                if chat_id != rt.services.chat_id:
                    raise ValueError
                files = tuple(rt.services.attachments.get(rt.services.thread_id, token) for token in tokens)
                return rt.submit(text, files=files, turn_id=turn_id, mode=mode)
        except (RuntimeError, TypeError, ValueError):
            return {"error": "Не удалось отправить вложения. Прикрепите их заново."}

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
        if getattr(wm, "command_bar", None):
            wm.command_bar._signal()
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

    def position_pc_bar(self, x, y):
        """Only the avatar's normalized head anchor, never a screen coordinate."""
        wm = getattr(self, "window_manager", None)
        if not getattr(wm, "command_bar", None):
            return False
        if not all(type(v) in (float, int) and 0 <= v <= 1 for v in (x, y)):
            return False
        wm.overlay.position_bar(x, y)
        return True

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
        selectable = not rt.native or callable(getattr(rt.core, "audio_inputs", None))
        active = (selected or default_name) if selectable else ""
        running = bool(rt.core.capture_running()) if hasattr(rt.core, "capture_running") else False
        if rt.native and running and callable(getattr(rt.core, "active_input", None)):
            active = rt.core.active_input()
        elif rt.native and selected and selected not in devices:
            active = ""
        capture_err = (getattr(rt, "capture_error", "") or (rt.core.audio_error() if hasattr(rt.core, "audio_error") else ""))
        return {
            "devices": devices,
            "default": default_name,
            "selected": selected,
            "active": active,
            "running": running,
            "available": selectable,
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
                changed = old != p["microphone"]
                if changed:
                    if r.native and not callable(getattr(r.core, "audio_inputs", None)):
                        raise ValueError("Для выбора микрофона обновите звуковой модуль Астры.")
                    if p["microphone"] and p["microphone"] not in self.get_microphones():
                        raise ValueError("Выбранный микрофон не найден.")
                    if r.native and callable(getattr(r.core, "audio_input_info", None)):
                        try:
                            name, _, _ = r.core.audio_input_info(p["microphone"])
                        except Exception:
                            raise ValueError("Не удалось проверить микрофон. Обновите список устройств.") from None
                        if p["microphone"] and name != p["microphone"]:
                            raise ValueError("Выбранный микрофон изменился. Обновите список устройств.")
                restart = changed and r.core.capture_running()
                if restart:
                    if not r.capture(False):
                        raise ValueError("Не удалось освободить микрофон.")
                try:
                    if changed and not r.native:
                        r.core.microphone = p["microphone"]
                    if restart:
                        started = r.capture(True, microphone=p["microphone"]) if r.native else r.capture(True)
                        if not started:
                            raise ValueError("Не удалось открыть выбранное устройство.")
                    previous = r.services.thread_id
                    r.services.save(profile=p)
                    if hasattr(r.core, "set_speech_pause"):
                        r.core.set_speech_pause(p["pause_ms"])
                    sync_wake_only(r.core, p["wake_only"])
                    if getattr(r.services.pc, "live", None) is not None:
                        if p["wake_only"]:
                            r.services.pc.live.hands_free = False
                        elif r.core.capture_running():
                            r.services.pc.live.hands_free = True
                    should_cancel = previous != r.services.thread_id or (changed and restart)
                except Exception:
                    if changed and not r.native:
                        r.core.microphone = old
                    if restart and r.capture(False):
                        if r.native:
                            r.capture(True, microphone=old)
                        else:
                            r.capture(True)
                    raise
            if should_cancel and hasattr(r, "cancel_dialogue"):
                try:
                    r.cancel_dialogue()
                except Exception:
                    pass
            wm = getattr(self, "window_manager", None)
            if getattr(wm, "command_bar", None):
                wm.command_bar._signal()
            return {"ok": True}
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "Проверьте устройство и права записи профиля."}

    def new_conversation(self, history=None, chat_id=None):
        if not getattr(self, "_runtime", None):
            return False
        try:
            services = self._runtime.services
            stored = None
            if chat_id is not None and services.profile["memory"]:
                try:
                    stored = self._runtime.pipeline.memory.load_chat(chat_id)
                except (OSError, sqlite3.Error):
                    # The UI may still have the completed pairs if the disk is unavailable.
                    pass
            services.reset_thread(history, chat_id, stored)
        except ValueError:
            return False
        if hasattr(self._runtime, "cancel_dialogue"):
            self._runtime.cancel_dialogue()
        return True

    def delete_conversation(self, chat_id):
        try:
            if chat_id == self._runtime.services.chat_id:
                self.new_conversation()
            self._runtime.pipeline.memory.delete_chat(chat_id)
            return True
        except (OSError, sqlite3.Error, ValueError):
            return False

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
            bar = getattr(getattr(self, "window_manager", None), "command_bar", None)
            if bar:
                bar._signal()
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

"""Small, local-only WebView for desktop commands, voice and interruption."""
from __future__ import annotations

from collections import deque
import json
import threading
import uuid

from .pc_live import LiveDesktop
from .voice_access import offline, sync_wake_only


class CommandBar:
    """The bar gets no socket credentials, screenshot bytes, HWNDs or review tokens."""

    def __init__(self, manager, bridge):
        self._manager = manager
        self._bridge = bridge
        self._window = None
        self._hwnd = 0
        self._expanded = self._held = False
        self._extra_height = 0
        self._lock = threading.RLock()
        self._ready = self._closing = False
        self._connected = False
        self._visible = True
        self._id = None
        self._registering = None
        self._retired = deque(maxlen=64)
        self._message = ""
        self._level = 0
        self._changed = threading.Event()
        self._version = 0
        self._permission = self._review_token = None

    def _attach(self, window):
        self._window = window
        window.events.loaded += self._loaded
        window.events.closed += self._shutdown
        threading.Thread(target=self._deliver, daemon=True, name="Astra command bar").start()

    def _loaded(self, window):
        from .window_manager import Win32Utils
        self._hwnd = Win32Utils.get_hwnd(window)
        self._manager.overlay._schedule()

    def _bind(self, runtime):
        def last_window():
            overlay = self._manager.overlay
            return getattr(overlay, "external_identity", overlay.last_external)

        runtime.services.pc.live = LiveDesktop(last_window,
                                                getattr(self._manager.overlay, "make_room", None),
                                                self._offer_permission)
        runtime.pipeline.command_bar = self._event

    def _shutdown(self):
        self._closing = True
        self._changed.set()

    def _connection(self, ready):
        """Bar navigation and the hidden chat transport can finish in either order."""
        with self._lock:
            if self._connected != ready:
                self._connected = ready
                self._signal()

    def _signal(self):
        with self._lock:
            self._version += 1
            if self._ready and self._visible:
                self._changed.set()

    def _deliver(self):
        # Coalesce meter ticks and status bursts. Never wait for WinForms
        # on the audio, input-hook or model loop.
        while True:
            self._changed.wait()
            self._changed.clear()
            if self._closing:
                return
            try:
                state = self.state()
                self._window.run_js("window.astraBar?.update(" + json.dumps(state) + ")")
            except Exception:
                # A reload asks for a fresh snapshot on pywebviewready.
                if self._closing:
                    return

    def _event(self, event, data):
        with self._lock:
            tid = data.get("id")
            if event in ("chat.user", "pc.status", "pc.review", "chat.done", "error"):
                # The pipeline and WebView deliver on different threads. A late
                # status for a stopped turn must never take over a newer Stop.
                if not tid or tid in self._retired:
                    return
                if self._id and self._id != tid:
                    return
            if event == "mic.level":
                level = round(min(1, max(0, data.get("level", 0))) ** .5 * 12)
                if self._level == level:
                    return
                self._level = level
            elif event == "mic.state":
                self._level = 0
                if data.get("running") is False:
                    rt = getattr(self._bridge, "_runtime", None)
                    if rt and getattr(rt.services.pc, "live", None) is not None:
                        rt.services.pc.live.hands_free = False
            elif event == "chat.user" and data.get("local_preview"):
                self._id, self._message = tid, "Выполняю…"
            elif event in ("pc.status", "pc.review"):
                self._id = tid
                if event == "pc.review":
                    self._message = ("Жду подтверждения голосом или в чате" if data.get("voiceApproval")
                                     else "Жду подтверждения в чате")
                else:
                    self._message = data.get("message", "Выполняю…")
            elif event in ("chat.done", "error") and tid and tid == self._id:
                self._end_turn()
                if data.get("cancelled"):
                    self._message = "Остановлено. Управление у вас."
                elif event == "error":
                    self._message = "Не удалось завершить задачу. Подробнее в чате."
                else:
                    self._message = data.get("text", "").strip()[:480]
            else:
                return
            self._signal()

    def _end_turn(self):
        if self._id:
            self._retired.append(self._id)
        self._id = None
        self._registering = None
        if self._permission:
            self._permission = self._review_token = None
            self._expanded = False
            self._manager.overlay._schedule()

    def state(self):
        rt = self._bridge._runtime
        if not rt:
            return {"ready": False}
        svc = rt.services
        wake_only = bool(svc.profile.get("wake_only", False))
        hands_free = bool(not wake_only and getattr(svc.pc.live, "hands_free", False))
        with self._lock:
            self._ready = True
            return dict(ready=self._connected, version=self._version, mode=svc.pc_mode,
                        mic=bool(rt.core.capture_running()), hands_free=hands_free, wake_only=wake_only,
                        level=self._level,
                        active=self._id is not None, message=self._message,
                        permission=self._permission if self._visible and self._id else None,
                        wake=svc.profile["wake_name"], cloud=svc.pc_cloud,
                        kujira=svc.avatar_model == "kujira",
                        model="" if offline() or svc.profile["provider"] == "none" else svc.profile["model"])

    def _can_prompt(self):
        if not self._hwnd or not self._ready or not self._visible or self._closing or not self._id:
            return False
        from .window_manager import user32
        return bool(user32 and user32.IsWindowVisible(self._hwnd) and self._manager.overlay.running)

    def _offer_permission(self, token, notice, description):
        """Use the visible bar only for model consent, never for arbitrary actions."""
        with self._lock:
            if self._permission or not self._can_prompt() or self._manager.is_window_visible("dashboard"):
                return None
            self._review_token = token
            self._permission = dict(revision=self._version + 1, notice=notice, details=description)
            self._expanded = True
            self._signal()
        self._manager.overlay._schedule()

        def dismiss():
            with self._lock:
                if token != self._review_token:
                    return
                self._permission = self._review_token = None
                self._expanded = False
                self._signal()
            self._manager.overlay._schedule()

        return dismiss

    def resolve_permission(self, revision, choice):
        """The browser can only answer the exact disclosure it is displaying."""
        with self._lock:
            if (type(revision) is not int or not self._permission or revision != self._permission["revision"]
                    or choice not in ("once", "remember", "deny") or not self._can_prompt()):
                return False
            token = self._review_token
        if choice == "remember":
            return self._bridge.allow_pc_model(token)
        return self._bridge.resolve_pc_review(token, 0 if choice == "once" else None)

    def submit(self, text):
        """Register the private turn in chat, then queue it behind the native Stop fence."""
        from .pipeline import local_information_request
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf8")) > 8000:
            return {"error": "Введите команду покороче."}
        rt = self._bridge._runtime
        if not rt or self._closing or (self._window and not self._connected):
            return {"error": "Астра запускается. Повторите через секунду."}
        _, line = rt.services.addressed(text)
        if not line:
            return {"error": "Добавьте команду после имени."}
        command = line if local_information_request(line) or rt.services.pc_query(line) is not None else "ПК, " + line
        tid = uuid.uuid4().hex
        thread_id = rt.services.thread_id
        with self._lock:
            if self._id is not None:
                return {"error": "Завершите задачу или нажмите «Стоп»."}
            self._registering = tid
            self._id, self._message = tid, "Выполняю…"
            self._signal()
        registered = False
        try:
            args = json.dumps([tid, text.strip()])
            registered = self._bridge.dashboard_win.evaluate_js(f"window.astraPCStart?.(...{args})") is True
            if registered:
                # The WebView call above can block. A Stop received in the
                # meantime must also cancel work that has not been queued yet.
                with self._lock:
                    if self._id == tid and not self._closing and rt.services.thread_id == thread_id:
                        rt.submit(command, turn_id=tid)
                        self._registering = None
                        return {"queued": True}
        except Exception:
            pass
        with self._lock:
            stopped = self._id != tid
            if self._id == tid:
                self._end_turn()
                self._message = "Чат ещё не подключён. Повторите команду."
                self._signal()
        if registered:
            rt.pipeline.emit("chat.done", id=tid, text="", cancelled=True)
        if stopped:
            return {"queued": True}
        return {"error": "Проверьте подключение в чате Астры."}

    def _cancel_registration(self):
        # The chat can already display Stop while its JavaScript call is
        # still returning to submit(). At this point no runtime task exists.
        with self._lock:
            if not self._id or self._id != self._registering:
                return False
            self._end_turn()
            self._message = "Остановлено. Управление у вас."
            self._signal()
            return True

    def stop(self):
        rt = self._bridge._runtime
        with self._lock:
            if self._id is None and not (rt and rt.services.pc.active):
                return True
            self._end_turn()
            self._message = "Остановлено. Управление у вас."
            if rt:
                rt.cancel_dialogue()
            self._signal()
        return True

    def microphone(self, enabled):
        if type(enabled) is not bool or not self._bridge.toggle_offline_stt(enabled):
            return {"error": "Микрофон недоступен. Проверьте настройки голоса."}
        rt = getattr(self._bridge, "_runtime", None)
        if rt and getattr(rt.services.pc, "live", None) is not None:
            rt.services.pc.live.hands_free = enabled and not rt.services.profile.get("wake_only", False)
        with self._lock:
            if self._id is None:
                self._message = ""
        self._signal()
        return self.state()

    def set_wake_only(self, enabled):
        if type(enabled) is not bool:
            return False
        setter = getattr(self._bridge, "set_wake_only", None)
        if callable(setter):
            return bool(setter(enabled))
        rt = getattr(self._bridge, "_runtime", None)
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
        self._signal()
        return True

    def set_mode(self, mode):
        if mode not in ("direct", "background", "review"):
            return False
        return self._bridge.set_pc_mode(mode)

    def forget_model(self):
        return self._bridge.forget_pc_model()

    def expand(self, expanded):
        if type(expanded) is bool and self._window:
            from .overlay import BAR_EXPANDED, BAR_HEIGHT
            with self._lock:
                if self._permission:
                    return
                self._expanded = expanded
                if expanded:
                    self._extra_height = 0
            if self._manager.overlay.running:
                self._manager.overlay._schedule()
            else:
                self._window.resize(self._width, BAR_EXPANDED if expanded else BAR_HEIGHT)

    def note_height(self, extra):
        """Grow or shrink the compact bar slightly when showing a multi-line message."""
        if not isinstance(extra, (int, float)) or isinstance(extra, bool):
            return False
        clamped = max(0, min(88, int(round(extra))))
        with self._lock:
            if self._expanded or self._permission:
                clamped = 0
            if self._extra_height == clamped:
                return True
            self._extra_height = clamped
        if self._manager and getattr(self._manager, "overlay", None):
            if self._manager.overlay.running:
                self._manager.overlay._schedule()
            elif self._window:
                from .overlay import BAR_HEIGHT
                self._window.resize(self._width, BAR_HEIGHT + clamped)
        return True

    def hold(self, active):
        if type(active) is bool:
            self._held = active
            self._manager.overlay._schedule()

    def open_chat(self, settings=False):
        if settings is True:
            self._manager.show_window("dashboard")
            self._bridge.dashboard_win.run_js("window.dispatchEvent(new Event('astra-open-ai'))")
        else:
            self._bridge.on_avatar_click()

    def show_avatar(self):
        """Bring back the chosen character without changing its model, pose or scale."""
        self._manager.show_window("avatar")
        self._bridge.avatar_gesture("happy", "wave")
        return True

    def hide(self):
        if self._id:
            self.stop()
        with self._lock:
            self._visible = False
            self._held = self._expanded = False
            self._extra_height = 0
            self._message = ""
        self._window.hide()
        self._manager.overlay._schedule()

    def _show(self):
        self._visible = True
        self._manager.show_window("avatar")
        self._window.show()
        self._window.run_js("window.astraBar?.focus()")
        self._signal()

    def _toggle(self):
        from .window_manager import Win32Utils, user32
        if self._id:
            self.stop()
        elif self._visible and user32 and user32.GetForegroundWindow() == Win32Utils.get_hwnd(self._window):
            self.hide()
        else:
            self._show()

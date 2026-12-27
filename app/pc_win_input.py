"""Short-lived Windows input guard. Observe origin only, never retain or block input."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import logging
import secrets
import threading
import time

from .pc_commands import ControlError

# Win32 INPUT / KEYBDINPUT / MOUSEINPUT. ULONG_PTR follows the caller's word size.
class _Keyboard(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("tag", ct.c_size_t)]


class _Mouse(ct.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG), ("data", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD), ("tag", ct.c_size_t)]


class _Payload(ct.Union):
    _fields_ = [("key", _Keyboard), ("mouse", _Mouse)]


class _Input(ct.Structure):
    _fields_ = [("kind", wt.DWORD), ("event", _Payload)]


class _KeyOrigin(ct.Structure):
    _fields_ = [("_unused", wt.DWORD * 2), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("tag", ct.c_size_t)]


class _MouseOrigin(ct.Structure):
    _fields_ = [("_unused", wt.DWORD * 3), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("tag", ct.c_size_t)]


_KEY = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "f5": 0x74, "f11": 0x7A, "enter": 13, "tab": 9, "escape": 27, "space": 32,
        "backspace": 8, "delete": 46, "home": 36, "end": 35, "pageup": 33,
        "pagedown": 34, "left": 37, "up": 38, "right": 39, "down": 40}
_GUARD_ERROR = "Контроль вмешательства недоступен. Управление ПК остановлено."


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError


def _absolute(value, start, length):
    if not start <= value < start + length or length > 65536:
        raise ControlError("Точка вне рабочего стола.")
    return ((value - start) * 65536 + length - 1) // length


class WinInput:
    def __init__(self):
        import win32api
        self.api = win32api
        self.tag = secrets.randbits(31) + 1
        self.user = user = ct.WinDLL("user32", use_last_error=True)
        self.callback_type = ct.WINFUNCTYPE(ct.c_ssize_t, ct.c_int, wt.WPARAM, wt.LPARAM)
        user.SetWindowsHookExW.argtypes = [ct.c_int, self.callback_type, wt.HINSTANCE, wt.DWORD]
        user.SetWindowsHookExW.restype = wt.HHOOK
        user.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
        user.CallNextHookEx.argtypes = [wt.HHOOK, ct.c_int, wt.WPARAM, wt.LPARAM]
        user.CallNextHookEx.restype = ct.c_ssize_t
        user.SendInput.argtypes = [wt.UINT, ct.POINTER(_Input), ct.c_int]
        user.SendInput.restype = wt.UINT
        user.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
        user.GetMessageW.argtypes = [ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        user.PeekMessageW.argtypes = [*user.GetMessageW.argtypes, wt.UINT]
        user.SetTimer.argtypes = [wt.HWND, ct.c_size_t, wt.UINT, ct.c_void_p]
        user.SetTimer.restype = ct.c_size_t
        user.KillTimer.argtypes = [wt.HWND, ct.c_size_t]
        user.DispatchMessageW.argtypes = [ct.POINTER(wt.MSG)]
        user.DispatchMessageW.restype = ct.c_ssize_t
        user.GetForegroundWindow.restype = wt.HWND

    @contextmanager
    def watch(self, cancel, *, independent=()):
        """Only live during execution, including waits for a model. Never suppress a message."""
        _check(cancel)
        ready, closing = threading.Event(), threading.Event()
        user = self.user

        def callback(origin, injected):
            @self.callback_type
            def notify(code, message, pointer):
                if code == 0:
                    if independent:
                        # Only Esc. No mouse hook and no recording of other keys.
                        if message in (0x100, 0x104) and wt.DWORD.from_address(pointer).value == 27:
                            cancel.set()
                    elif not self._ours(origin.from_address(pointer), injected):
                        cancel.set()
                return user.CallNextHookEx(None, code, message, pointer)
            return notify

        def worker():
            hooks = []
            timer = 0
            try:
                monitor = [(13, callback(_KeyOrigin, 0x10))]
                if not independent:
                    monitor.append((14, callback(_MouseOrigin, 1)))
                msg = wt.MSG()
                user.PeekMessageW(ct.byref(msg), None, 0, 0, 0)
                for kind, proc in monitor:
                    hook = user.SetWindowsHookExW(kind, proc, self.api.GetModuleHandle(None), 0)
                    if not hook:
                        return
                    hooks.append(hook)
                # Windows can silently drop a timed-out hook. Keep a second
                # path for a held Esc on this message pump, including while
                # the model is slow. It never intercepts a physical key.
                if hasattr(user, "SetTimer"):
                    timer = user.SetTimer(None, 0, 30, None)
                if independent and not timer:
                    return
                escape_down = False
                ready.set()
                while not closing.is_set() and user.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
                    if timer and msg.message == 0x0113 and msg.wParam == timer:  # WM_TIMER
                        pressed = self.api.GetAsyncKeyState(_KEY["escape"]) < 0
                        if (pressed and escape_down) or (independent and user.GetForegroundWindow() in independent):
                            cancel.set()
                        escape_down = pressed
                        continue
                    user.DispatchMessageW(ct.byref(msg))
            finally:
                if not closing.is_set():
                    cancel.set()
                if timer:
                    user.KillTimer(None, timer)
                for hook in hooks:
                    user.UnhookWindowsHookEx(hook)
                ready.set()

        # A physically held modifier could turn an innocent action into a shortcut.
        keys = (1, 2, 4, 5, 6, 18, 91, 92, *_KEY.values(), *range(48, 58), *range(65, 91))
        if independent:
            keys = (_KEY["escape"],)
        if not independent and any(self.api.GetAsyncKeyState(vk) < 0 for vk in keys):
            # Wait BEFORE installing LL hooks so releasing Enter or clicking Send
            # never fires WM_KEYUP / WM_LBUTTONUP into WH_KEYBOARD_LL / WH_MOUSE_LL.
            if self.api.GetAsyncKeyState(_KEY["escape"]) >= 0:
                grace = getattr(self, "release_grace", .45)
                deadline = time.monotonic() + grace
                while (any(self.api.GetAsyncKeyState(vk) < 0 for vk in keys)
                       and time.monotonic() < deadline):
                    if self.api.GetAsyncKeyState(_KEY["escape"]) < 0:
                        break
                    if cancel.wait(.01):
                        raise InterruptedError

        monitor = threading.Thread(name="Astra • отмена ввода", target=worker, daemon=True)
        monitor.start()
        try:
            if not ready.wait(1) or not monitor.is_alive() or cancel.is_set():
                raise ControlError(_GUARD_ERROR)
            # Final instant check after hook setup: any key still held or pressed
            # during hook initialization fails closed and cleans up hooks in finally.
            if any(self.api.GetAsyncKeyState(vk) < 0 for vk in keys):
                raise ControlError("Отпустите кнопки мыши и клавиши и повторите запрос.")
            yield
        finally:
            closing.set()
            if monitor.is_alive():
                user.PostThreadMessageW(monitor.native_id, 0x0012, 0, 0)  # WM_QUIT
                monitor.join(.5)
                if monitor.is_alive():
                    cancel.set()

    def _ours(self, event, injected):
        return event.flags & injected and event.tag == self.tag

    def _mouse(self, flags, x=0, y=0, data=0):
        return _Input(0, _Payload(mouse=_Mouse(x, y, data, flags, 0, self.tag)))

    def _key(self, vk, flags=0, scan=0):
        return _Input(1, _Payload(key=_Keyboard(vk, scan, flags, 0, self.tag)))

    def _send(self, events):
        array = (_Input * len(events))(*events)
        return self.user.SendInput(len(events), array, ct.sizeof(_Input))

    def _press(self, pairs):
        """One atomic chord or click. Never retry a partial press."""
        events = [event for event, _ in pairs] + [up for _, up in reversed(pairs)]
        sent = self._send(events)
        if sent != len(events):
            held = min(sent, len(events) - sent)
            if held > 0:
                self._send([up for _, up in reversed(pairs[:held])])
            raise ControlError("Windows отклонила ввод. Проверьте окно и права приложения.")

    def _single(self, event):
        if self._send([event]) != 1:
            raise ControlError("Не удалось выполнить действие мышью.")

    def perform(self, action, check, cancel):
        kind = action["action"]
        if kind == "key":
            pairs = []
            for key in action["keys"]:
                vk = ord(key.upper()) if len(key) == 1 else _KEY[key]
                flags = int(33 <= vk <= 46)  # extended navigation keys
                pairs.append((self._key(vk, flags), self._key(vk, flags | 2)))
            check()
            self._press(pairs)
        elif kind == "type":
            # VK_PACKET supports Unicode independently of keyboard layout or clipboard.
            for char in action["text"]:
                raw = char.encode("utf-16-le")
                events = []
                for i in range(0, len(raw), 2):
                    scan = int.from_bytes(raw[i:i+2], "little")
                    events.extend((self._key(0, 4, scan), self._key(0, 6, scan)))
                # Keep both halves of a surrogate pair in the same SendInput call.
                check()
                sent = self._send(events)
                if sent != len(events):
                    if sent % 2:
                        self._send([events[sent]])
                    raise ControlError("Windows отклонила ввод. Проверьте окно и права приложения.")
        else:
            self._pointer(action, check, cancel)

    def _pointer(self, action, check, cancel):
        left, top, width, height = (self.api.GetSystemMetrics(k) for k in (76, 77, 78, 79))

        def at_point(x, y):
            if self.api.GetCursorPos() != (x, y):
                raise ControlError("Положение курсора изменилось. Управление у вас.")
            _check(cancel)

        def move(x, y):
            event = self._mouse(0xC001, _absolute(x, left, width), _absolute(y, top, height))
            check((x, y))
            self._single(event)
            # A queued absolute move can reach the cursor asynchronously.
            # Read back the position, never issue a compensating move or
            # click a neighbouring pixel. Physical intervention still wins.
            for _ in range(3):
                if self.api.GetCursorPos() == (x, y):
                    break
                if cancel.wait(.004):
                    raise InterruptedError
            at_point(x, y)

        x, y, kind = action["x"], action["y"], action["action"]
        if kind == "drag":
            check((action["to_x"], action["to_y"]))
        move(x, y)
        if kind == "move":
            return
        if kind == "scroll":
            check((x, y))
            at_point(x, y)
            self._single(self._mouse(0x0800, data=action["amount"] * 120))
        elif kind == "drag":
            check((x, y))
            at_point(x, y)
            self._single(self._mouse(2))
            try:
                # Absolute deadlines keep Windows timer rounding from accumulating.
                # Still check all 12 points, including after a delayed wake-up.
                started = time.perf_counter()
                for step in range(1, 13):
                    if cancel.wait(max(0, started + .004 * step - time.perf_counter())):
                        raise InterruptedError
                    move(x + round((action["to_x"] - x) * step / 12),
                         y + round((action["to_y"] - y) * step / 12))
            except BaseException:
                try:
                    self._single(self._mouse(4))
                except ControlError:
                    logging.getLogger(__name__).warning("Windows rejected mouse release on cancellation")
                raise
            else:
                self._single(self._mouse(4))
        else:
            down = 8 if kind == "right_click" else 2
            for _ in range(2 if kind == "double_click" else 1):
                check((x, y))
                at_point(x, y)
                self._press([(self._mouse(down), self._mouse(down * 2))])

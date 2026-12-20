"""Windows backend for one PC request. No window handles are accepted from a model."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
from functools import wraps
import os
import time

from .pc_commands import ControlError
from .pc_win_input import WinInput, _check

_CHANGED = "Выбранное окно изменилось. Управление у вас."
_EXCLUDED = {
    "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe", "windowsterminal.exe",
    "conhost.exe", "regedit.exe", "taskmgr.exe", "consent.exe", "credentialuibroker.exe",
    "logonui.exe", "mmc.exe", "mstsc.exe", "conemu64.exe", "wsl.exe", "wt.exe",
}


def _window_call(fn):
    """A window can disappear between any two Win32 calls."""
    @wraps(fn)
    def guarded(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except InterruptedError:
            raise
        except (self.gui.error, OSError):
            raise ControlError(_CHANGED) from None
    return guarded


class _ThreadInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD), ("active", wt.HWND),
                ("focus", wt.HWND), ("others", wt.HWND * 4), ("caret", wt.RECT)]


@contextmanager
def _physical_pixels(user):
    previous = user.SetThreadDpiAwarenessContext(-4)  # per-monitor v2, only on this worker
    if not previous:
        raise ControlError("Не удалось определить масштаб окна.")
    try:
        yield
    finally:
        user.SetThreadDpiAwarenessContext(previous)


class WindowsDesktop:
    def __init__(self):
        if os.name != "nt":
            raise ControlError("Управление ПК доступно на Windows.")
        import win32gui
        import win32process
        self.gui, self.process = win32gui, win32process
        self.input = WinInput()
        self.user = user = self.input.user
        user.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
        user.SetThreadDpiAwarenessContext.restype = ct.c_void_p
        user.GetGUIThreadInfo.argtypes = [wt.DWORD, ct.POINTER(_ThreadInfo)]
        user.ShowWindowAsync.argtypes = [wt.HWND, ct.c_int]
        self.targets = {}
        self._observed_field = None

    def watch(self, cancel):
        return self.input.watch(cancel)

    @_window_call
    def windows(self, *, only=None):
        import psutil
        import win32con
        gui = self.gui
        targets = {}
        owners = {}
        rows = []

        def collect(hwnd, _):
            try:
                if (not gui.IsWindowVisible(hwnd) or not gui.IsWindowEnabled(hwnd)
                        or gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOOLWINDOW):
                    return
                tid, pid = self.process.GetWindowThreadProcessId(hwnd)
                if pid == os.getpid() or not pid:
                    return
                title = gui.GetWindowText(hwnd).strip()
                if not title or gui.GetClassName(hwnd) in {
                    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                    "ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"
                }:
                    return
                if pid not in owners:
                    process = psutil.Process(pid)
                    owners[pid] = process.name(), process.create_time()
                exe, born = owners[pid]
                if exe.casefold() in _EXCLUDED:
                    return
                targets[hwnd] = (tid, pid, born, title)
                rows.append(dict(id=hwnd, pid=pid, title=title[:200], app=exe))
            except (gui.error, psutil.Error, OSError):
                pass  # raced with close, or the process does not permit inspection

        if only is None:
            gui.EnumWindows(collect, None)
        elif only:
            collect(only, None)
        self.targets = targets
        return rows

    def foreground(self):
        return self.gui.GetForegroundWindow()

    @_window_call
    def check(self, hwnd, cancel, *, active=True):
        _check(cancel)
        identity = self.targets.get(hwnd)
        if (not identity or (active and self.foreground() != hwnd)
                or not self.gui.IsWindow(hwnd) or not self.gui.IsWindowVisible(hwnd)
                or not self.gui.IsWindowEnabled(hwnd) or (active and self.gui.IsIconic(hwnd))
                or self.process.GetWindowThreadProcessId(hwnd) != identity[:2]):
            raise ControlError(_CHANGED)
        _check(cancel)

    @_window_call
    def focus(self, hwnd, cancel):
        import psutil
        self.check(hwnd, cancel, active=False)
        _, pid, born, title = self.targets[hwnd]
        try:
            if psutil.Process(pid).create_time() != born or self.gui.GetWindowText(hwnd).strip() != title:
                raise ControlError(_CHANGED)
        except (psutil.Error, self.gui.error, OSError):
            raise ControlError(_CHANGED) from None
        if self.gui.IsIconic(hwnd):
            _check(cancel)
            self.user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
        if self.foreground() != hwnd:
            _check(cancel)
            try:
                self.gui.SetForegroundWindow(hwnd)
            except self.gui.error:
                raise ControlError("Windows не разрешила переключиться на это окно.") from None
        deadline = time.monotonic() + .4
        while (self.foreground() != hwnd or self.gui.IsIconic(hwnd)) and time.monotonic() < deadline:
            if cancel.wait(.005):
                raise InterruptedError
        self.check(hwnd, cancel)

    def field(self, hwnd):
        identity = self.targets.get(hwnd)
        if not identity:
            raise ControlError(_CHANGED)
        info = _ThreadInfo(ct.sizeof(_ThreadInfo))
        if (not self.user.GetGUIThreadInfo(identity[0], ct.byref(info))
                or info.active != hwnd or not info.focus):
            raise ControlError(_CHANGED)
        return info.focus

    @_window_call
    def area(self, hwnd):
        """Visible client rectangle, clipped to the display that contains most of the window."""
        with _physical_pixels(self.user):
            return self._area(hwnd)

    def _area(self, hwnd):
        api = self.input.api
        monitor = api.GetMonitorInfo(api.MonitorFromWindow(hwnd, 2))["Monitor"]
        left, top = self.gui.ClientToScreen(hwnd, (0, 0))
        _, _, width, height = self.gui.GetClientRect(hwnd)
        x, y = max(left, monitor[0]), max(top, monitor[1])
        w, h = min(left + width, monitor[2]) - x, min(top + height, monitor[3]) - y
        if w <= 0 or h <= 0:
            raise ControlError(_CHANGED)
        return x, y, w, h

    @_window_call
    def capture(self, hwnd, cancel):
        """Capture the selected HWND only. Never fall back to sharing the desktop."""
        from PIL import ImageGrab

        with _physical_pixels(self.user):
            self.check(hwnd, cancel)
            area = self._area(hwnd)
            left, top, right, bottom = self.gui.GetWindowRect(hwnd)
            self.check(hwnd, cancel)
            self._observed_field = (hwnd, self.field(hwnd))
            frame = ImageGrab.grab(window=hwnd)
            try:
                self.check(hwnd, cancel)
                if self._area(hwnd) != area:
                    raise ControlError(_CHANGED)
                if frame.size != (right - left, bottom - top):
                    left, top = self.gui.ClientToScreen(hwnd, (0, 0))
                    if frame.size != self.gui.GetClientRect(hwnd)[2:]:
                        raise ControlError("Не удалось сопоставить снимок с размером окна.")
                x, y, w, h = area
                if not (0 <= x-left <= frame.width-w and 0 <= y-top <= frame.height-h):
                    raise ControlError(_CHANGED)
                if (x, y, w, h) == (left, top, frame.width, frame.height):
                    result, frame = frame, None
                    return result, area
                return frame.crop((x-left, y-top, x-left+w, y-top+h)), area
            finally:
                if frame is not None:
                    frame.close()

    @_window_call
    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        with _physical_pixels(self.user):
            keyboard = action["action"] in {"key", "type"}
            field = self.field(hwnd) if keyboard else None
            observed = getattr(self, "_observed_field", None)
            if keyboard and observed and observed != (hwnd, field):
                raise ControlError(_CHANGED)

            def guard(point=None):
                self.check(hwnd, cancel)
                if self._area(hwnd) != area or (keyboard and self.field(hwnd) != field):
                    raise ControlError(_CHANGED)
                if point is not None:
                    target = self.gui.WindowFromPoint(point)
                    if not target or self.gui.GetAncestor(target, 2) != hwnd:  # GA_ROOT
                        raise ControlError("Точка перекрыта другим окном. Управление у вас.")
                _check(cancel)

            self.input.perform(action, guard, cancel)
            _check(cancel)
            # A legitimate edit can change the title (e.g. an unsaved document).
            if self.foreground() == hwnd:
                self.targets[hwnd] = (*self.targets[hwnd][:3], self.gui.GetWindowText(hwnd).strip())

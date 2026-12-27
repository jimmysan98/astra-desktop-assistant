"""Windows backend for one PC request. No window handles are accepted from a model."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import ctypes as ct
from ctypes import wintypes as wt
from functools import wraps
import os
import re
import struct
import time

from .pc_commands import ControlError
from .pc_independent import _Editor
from .pc_notepad import Document
from .pc_win_input import WinInput, _check

_CHANGED = "Выбранное окно изменилось. Управление у вас."
_EXCLUDED = {
    "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe", "windowsterminal.exe",
    "conhost.exe", "regedit.exe", "taskmgr.exe", "consent.exe", "credentialuibroker.exe",
    "logonui.exe", "mmc.exe", "mstsc.exe", "conemu64.exe", "wsl.exe", "wt.exe",
    "keepass.exe", "keepassxc.exe", "1password.exe", "bitwarden.exe", "credentialui.exe",
    "securityhealthsystray.exe", "sechealthui.exe", "useraccountcontrolsettings.exe",
}


def _window_call(fn):
    """A window can disappear between any two Win32 calls."""
    @wraps(fn)
    def guarded(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except (InterruptedError, ControlError):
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


def _render_window(hwnd, width, height):
    """Ask only the granted HWND to render, including covered DirectComposition content."""
    import win32gui as gui
    from PIL import Image

    if not (0 < width and 0 < height and width * height <= 25_000_000):
        raise ControlError("Размер окна недоступен для фонового снимка.")
    render = ct.windll.user32.PrintWindow
    render.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    gdi = ct.windll.gdi32
    create = gdi.CreateDIBSection
    create.argtypes = [wt.HDC, ct.c_void_p, wt.UINT, ct.POINTER(ct.c_void_p), wt.HANDLE, wt.DWORD]
    create.restype = wt.HBITMAP
    bits = ct.c_void_p()
    header = struct.pack("<IiiHH24x", 40, width, -height, 1, 32)
    with ExitStack() as cleanup:
        dc = gui.CreateCompatibleDC(0)
        cleanup.callback(gui.DeleteDC, dc)
        bitmap = create(dc, header, 0, ct.byref(bits), None, 0)
        if not bitmap or not bits.value:
            raise ControlError(_CHANGED)
        cleanup.callback(gui.DeleteObject, bitmap)
        previous = gui.SelectObject(dc, bitmap)
        cleanup.callback(gui.SelectObject, dc, previous)
        ct.memset(bits, 0, width * height * 4)
        if not render(hwnd, dc, 2) or not gdi.GdiFlush():  # PW_RENDERFULLCONTENT
            raise ControlError("Приложение не предоставило снимок окна в фоне.")
        data = (ct.c_ubyte * (width * height * 4)).from_address(bits.value)
        return Image.frombytes("RGB", (width, height), data, "raw", "BGRX")


class WindowsDesktop:
    independent = None

    def __init__(self):
        if os.name != "nt":
            raise ControlError("Управление ПК доступно на Windows.")
        import win32gui
        import win32process
        self.gui, self.process = win32gui, win32process
        self.input = WinInput()
        # SendInput queues events. A successful return is not a paint notification.
        self.repaint_timeout = .15
        self.user = user = self.input.user
        user.SetThreadDpiAwarenessContext.argtypes = [ct.c_void_p]
        user.SetThreadDpiAwarenessContext.restype = ct.c_void_p
        user.GetGUIThreadInfo.argtypes = [wt.DWORD, ct.POINTER(_ThreadInfo)]
        user.GetLastActivePopup.argtypes = [wt.HWND]
        user.GetLastActivePopup.restype = wt.HWND
        get_window = getattr(user, "GetWindow", None)
        if get_window is not None:
            try:
                get_window.argtypes = [wt.HWND, wt.UINT]
                get_window.restype = wt.HWND
            except (AttributeError, TypeError):
                pass
        user.ShowWindowAsync.argtypes = [wt.HWND, ct.c_int]
        user.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user.PostMessageW.restype = wt.BOOL
        self._dwm = ct.WinDLL("dwmapi").DwmGetWindowAttribute
        self._dwm.argtypes = [wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD]
        self._dwm.restype = ct.c_long
        self.targets = {}
        self._hosted = {}
        self._observed_field = None
        self._notepads = set()
        self._editing = None
        self._recent_edit = None

    def _cloaked(self, hwnd):
        # IsWindowVisible also returns true for apps on another virtual desktop.
        dwm = getattr(self, "_dwm", None)
        if dwm is None:
            return False
        value = wt.DWORD()
        return dwm(hwnd, 14, ct.byref(value), ct.sizeof(value)) != 0 or bool(value.value)

    def watch(self, cancel):
        if self.independent:
            return self.input.watch(cancel, independent=tuple(self.targets))
        return self.input.watch(cancel)

    def use_independent_input(self, ids):
        """Choose the input route once, using only this review's window grant."""
        from .pc_independent import IndependentInput
        if self.independent or not ids or any(hwnd not in self.targets for hwnd in ids):
            raise ControlError(_CHANGED)
        self._restrict(ids)
        self.independent = IndependentInput(self)

    def _restrict(self, ids):
        self.targets = {hwnd: self.targets[hwnd] for hwnd in ids}
        self._hosted = {k: v for k, v in getattr(self, "_hosted", {}).items() if k in ids}

    @_window_call
    def windows(self, *, only=None):
        import psutil
        import win32con
        gui = self.gui
        targets = {}
        hosted = {}
        owners = {}
        rows = []

        def collect(hwnd, _):
            try:
                if not gui.IsWindowVisible(hwnd) or not gui.IsWindowEnabled(hwnd) or self._cloaked(hwnd):
                    return
                exstyle = gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                transparent = getattr(win32con, "WS_EX_TRANSPARENT", 0x00000020)
                no_activate = getattr(win32con, "WS_EX_NOACTIVATE", 0x08000000)
                if (exstyle & win32con.WS_EX_TOOLWINDOW
                        or ((exstyle & transparent) and (exstyle & no_activate))):
                    return
                if not gui.IsIconic(hwnd):
                    wl, wt_, wr, wb = gui.GetWindowRect(hwnd)
                    if wr <= wl or wb <= wt_:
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
                if exe.casefold() == "applicationframehost.exe":
                    # UWP apps such as Calculator have a frame owned by Windows.
                    # Keep both identities, but present the app that owns the contents.
                    child = gui.FindWindowEx(hwnd, 0, "Windows.UI.Core.CoreWindow", None)
                    if not child or not gui.IsWindowVisible(child):
                        return
                    child_tid, child_pid = self.process.GetWindowThreadProcessId(child)
                    child_process = psutil.Process(child_pid)
                    exe = child_process.name()
                    hosted[hwnd] = (child, child_tid, child_pid, child_process.create_time())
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
        self._hosted = hosted
        self._notepads = {r["id"] for r in rows if r["app"].casefold() == "notepad.exe"}
        self._recent_edit = None
        return rows

    def foreground(self):
        return self.gui.GetForegroundWindow()

    @_window_call
    def prepare_live(self, previous, cancel):
        """Pin focus *before* enumerating. Only Astra itself may obscure the user's app."""
        _check(cancel)
        current = self.foreground()
        self._live_origin = current
        if not current or self.process.GetWindowThreadProcessId(current)[1] != os.getpid():
            return current
        # A form can submit on Enter keydown or Send button mousedown. Wait briefly
        # for release so normal submission succeeds and genuinely held keys still block.
        deadline = time.monotonic() + .6
        while ((self.input.api.GetAsyncKeyState(13) < 0 or self.input.api.GetAsyncKeyState(1) < 0)
               and time.monotonic() < deadline):
            if cancel.wait(.01):
                raise InterruptedError
        if self.input.api.GetAsyncKeyState(13) < 0:
            raise ControlError("Отпустите Enter и повторите команду.")
        if self.input.api.GetAsyncKeyState(1) < 0:
            raise ControlError("Отпустите кнопку мыши и повторите команду.")
        if previous:
            hwnd, tid, pid, *birth = previous
            if (not self.gui.IsWindow(hwnd) or self.gui.IsIconic(hwnd) or self._cloaked(hwnd)
                    or not self.gui.IsWindowVisible(hwnd) or not self.gui.IsWindowEnabled(hwnd)
                    or tuple(self.process.GetWindowThreadProcessId(hwnd)) != (tid, pid)):
                return None
            if birth:
                import psutil
                try:
                    if psutil.Process(pid).create_time() != birth[0]:
                        return None
                except (OSError, psutil.Error):
                    return None
            return hwnd
        return None

    def begin_task(self, ids, cancel):
        """Discard ungranted targets before the first frame or activation."""
        _check(cancel)
        if not ids or len(set(ids)) != len(ids) or any(hwnd not in self.targets for hwnd in ids):
            raise ControlError(_CHANGED)
        self._restrict(ids)
        self._automatic = True
        self.focus(ids[0], cancel)

    @_window_call
    def switch(self, source, hwnd, cancel):
        if not getattr(self, "_automatic", False) or source == hwnd:
            raise ControlError(_CHANGED)
        self.check(source, cancel)
        self._check_popup(source)
        if getattr(self, "_observed_field", None) != (source, self.field(source)):
            raise ControlError(_CHANGED)
        self.focus(hwnd, cancel, source=source)
        self._observed_field = None
        self._pending_edit = None
        self._recent_edit = None

    def _wait_for_field(self, hwnd, cancel):
        # The input queue may not have assigned a focused child yet just
        # after activation. Never substitute the top-level HWND for a null focus.
        start = time.monotonic()
        deadline = start + .35
        candidate = None
        while True:
            self.check(hwnd, cancel)
            try:
                field = self.field(hwnd)
                # A native editor can briefly focus its frame on activation,
                # then its child on the next message-pump tick. Do not type
                # during this transition. Some apps only have a root HWND.
                if field == candidate and (field != hwnd or time.monotonic() - start >= .075):
                    return
                candidate = field
            except ControlError:
                candidate = None
            if time.monotonic() >= deadline:
                raise ControlError("Не удалось определить активное поле окна. Управление у вас.")
            if cancel.wait(.015):
                raise InterruptedError

    @_window_call
    def pointer(self):
        """Bind the point to its top-level window before the review steals focus."""
        with _physical_pixels(self.user):
            point = self.input.api.GetCursorPos()
            hit = self.gui.WindowFromPoint(point)
            if not hit:
                raise ControlError("Под курсором нет доступного окна.")
            return self.gui.GetAncestor(hit, 2), point

    @_window_call
    def check(self, hwnd, cancel, *, active=True):
        _check(cancel)
        identity = self.targets.get(hwnd)
        if self.independent and self.foreground() in self.targets:
            raise ControlError("Вы перешли в выбранное окно. Фоновый ввод остановлен.")
        current = self.independent.current if self.independent else (self.foreground() if active else None)
        if (not identity or (active and current != hwnd)
                or not self.gui.IsWindow(hwnd) or not self.gui.IsWindowVisible(hwnd)
                or not self.gui.IsWindowEnabled(hwnd) or (active and self.gui.IsIconic(hwnd))
                # pywin32 returns a list on some builds and a tuple on others.
                or tuple(self.process.GetWindowThreadProcessId(hwnd)) != identity[:2]):
            raise ControlError(_CHANGED)
        hosted = getattr(self, "_hosted", {}).get(hwnd)
        if hosted:
            import psutil
            child, tid, pid, born = hosted
            if (not self.gui.IsChild(hwnd, child) or not self.gui.IsWindowVisible(child)
                    or tuple(self.process.GetWindowThreadProcessId(child)) != (tid, pid)):
                raise ControlError(_CHANGED)
            try:
                if psutil.Process(pid).create_time() != born:
                    raise ControlError(_CHANGED)
            except psutil.Error:
                raise ControlError(_CHANGED) from None
        title = self.gui.GetWindowText(hwnd).strip()
        if self._cloaked(hwnd) or not title:
            raise ControlError(_CHANGED)
        recent = getattr(self, "_recent_edit", None)
        if recent and (not isinstance(recent[0], Document) or time.monotonic() - recent[3] > 2.5):
            self._recent_edit = recent = None
        if active and recent and recent[0].identity[0] == hwnd:
            if (self.field(hwnd) != recent[0].field
                    or (self.independent and self._editor_handles(hwnd, visible=True) != (recent[0].field,))):
                raise ControlError(_CHANGED)
        if title.removeprefix("*").strip() != identity[3].removeprefix("*").strip():
            if not active or not self._own_edit_title(hwnd, identity, title):
                raise ControlError(_CHANGED)
            self.targets[hwnd] = (*identity[:3], title)
        _check(cancel)

    def _document(self, hwnd, field):
        """Never substitute a search box, another tab, or a similarly titled window."""
        import psutil
        gui = self.gui
        tid, pid, born, _ = self.targets[hwnd]
        # Win11 Notepad hosts RichEdit on its own UI thread in the same process.
        field_tid, field_pid = self.process.GetWindowThreadProcessId(field)
        if (hwnd not in self._notepads or not gui.IsChild(hwnd, field)
                or not gui.IsWindowVisible(field) or not gui.IsWindowEnabled(field)
                or gui.GetClassName(field).casefold() not in {"edit", "richeditd2dpt", "richedit50w"}
                or not field_tid or field_pid != pid):
            raise ControlError(_CHANGED)
        try:
            if psutil.Process(pid).create_time() != born:
                raise ControlError(_CHANGED)
        except psutil.Error:
            raise ControlError(_CHANGED) from None
        editor = _Editor.native(field)
        if not editor.newline:
            raise ControlError("В Блокноте выберите поле документа.")
        text, selection = editor.read(stable=True)
        return Document((hwnd, tid, pid, born, field_tid), field, text, selection,
                        rich_edit=gui.GetClassName(field).casefold().startswith("richedit"))

    @_window_call
    def notepad_document(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self._check_popup(hwnd)
        field = self.field(hwnd)
        doc = self._document(hwnd, field)
        self.check(hwnd, cancel)
        if self.field(hwnd) != field:
            raise ControlError(_CHANGED)
        return doc

    @_window_call
    def notepad_fields(self, hwnd, cancel, *, visible=False):
        """Identify existing editor tabs before launching, without reading their text."""
        if hwnd not in self._notepads:
            raise ControlError(_CHANGED)
        self.check(hwnd, cancel, active=False)
        return self._editor_handles(hwnd, visible=visible)

    def _editor_handles(self, hwnd, *, visible):
        fields = []

        def collect(child, _):
            if ((not visible or self.gui.IsWindowVisible(child))
                    and self.gui.GetClassName(child).casefold() in {"edit", "richeditd2dpt", "richedit50w"}
                    and self.gui.GetWindowLong(child, -16) & 4):  # GWL_STYLE, ES_MULTILINE
                fields.append(child)

        self.gui.EnumChildWindows(hwnd, collect, None)
        return tuple(fields)

    @_window_call
    def notepad_binding(self, hwnd, cancel):
        """Pin the visible tab across an Astra prompt, even when the bar has focus."""
        fields = self.notepad_fields(hwnd, cancel, visible=True)
        self._check_popup(hwnd)
        if len(fields) != 1:
            raise ControlError("Не удалось однозначно определить вкладку Блокнота.")
        if self.foreground() == hwnd and self.field(hwnd) != fields[0]:
            raise ControlError("В Блокноте выберите поле документа.")
        doc = self._document(hwnd, fields[0])
        self.check(hwnd, cancel, active=False)
        return doc

    def is_own_window(self, hwnd):
        return bool(hwnd and self.gui.IsWindow(hwnd)
                    and self.process.GetWindowThreadProcessId(hwnd)[1] == os.getpid())

    def _own_edit_title(self, hwnd, identity, title):
        editing = getattr(self, "_editing", None)
        expected = None
        if editing:
            before, value = editing
        else:
            recent = getattr(self, "_recent_edit", None)
            if not recent:
                return False
            before, value, expected, recorded_at = recent
            if time.monotonic() - recorded_at > 2.5:
                self._recent_edit = None
                return False

        def same_target():
            if self.independent:
                return (self.independent.current == hwnd and self.foreground() not in self.targets
                        and self.field(hwnd) == before.field
                        and self._editor_handles(hwnd, visible=True) == (before.field,))
            return self.foreground() == hwnd and self.field(hwnd) == before.field

        if before.identity[:4] != (hwnd, *identity[:3]) or not same_target():
            return False
        self._check_popup(hwnd)
        current = self._document(hwnd, before.field)
        # Windows 11 derives an untitled tab's caption from the first line,
        # sometimes several characters behind the asynchronous input queue.
        if before.identity != current.identity:
            return False
        if expected is not None:
            if current.text != expected.text:
                return False
        elif not before.inserted(current.text, value):
            return False
        first = " ".join(current.text.lstrip().partition("\n")[0].split())
        marked = re.fullmatch(r"\*\s*(.+?)\s+[—–-]\s+(?:Блокнот|Notepad)", title, re.I)
        if not marked:
            return False
        caption = " ".join(marked[1].removesuffix("…").removesuffix("...").split())
        if not (caption and first.startswith(caption) and same_target()):
            return False
        if expected is not None and caption == first:
            self._recent_edit = None
        return True

    def _perform_document(self, action, hwnd, field, guard, cancel):
        before = self.notepad_document(hwnd, cancel)
        if field != before.field:
            raise ControlError(_CHANGED)
        expected = before.after(action)
        value = action.get("text") or ("\n" if action.get("keys") == ["enter"] else "")
        guard()
        sent = 0

        def wait_for(wanted, *, settle=False):
            deadline = time.monotonic() + 1.2
            matched = False
            while True:
                guard()
                current = self.notepad_document(hwnd, cancel)
                if current == wanted:
                    if matched or not settle:
                        return
                    matched = True
                else:
                    matched = False
                if time.monotonic() >= deadline and not matched:
                    count = before.inserted(current.text, value)
                    raise ControlError(f"Блокнот не подтвердил результат. Подтверждено символов: {count} из {len(value)}."
                                       if value else "Блокнот не подтвердил перемещение или выделение.")
                if cancel.wait(.055 if matched else .008):
                    raise InterruptedError

        def next_character():
            nonlocal sent
            # VK_PACKET must be consumed before another packet can overwrite
            # the pending character. Never resend a partially applied string.
            if sent:
                wait_for(before.after(dict(action="type", text=value[:sent])))
            else:
                guard()
            sent += 1

        succeeded = False
        if value:
            self._editing = before, value
        try:
            if (action.get("keys") == ["end"] and before.rich_edit
                    and getattr(cancel, "logical_end", False)):
                # A physical End on a wrapped line only reaches the edge of
                # the screen. The insertion request refers to the logical line.
                editor = _Editor.native(field)
                if self.notepad_document(hwnd, cancel) != before:
                    raise ControlError(_CHANGED)
                guard()
                editor.place_caret(before.text, expected.selection[0])
            elif action["action"] == "type" and before.rich_edit:
                # Win11 RichEdit can lose VK_PACKET characters even when SendInput
                # reports success. Keep the real selection, consent and input hook.
                # Address exactly this field once. Never retry via global input.
                editor = _Editor.native(field)
                if self.notepad_document(hwnd, cancel) != before:
                    raise ControlError(_CHANGED)
                guard()
                editor.replace_selection(value)
            else:
                self.input.perform(action, next_character if action["action"] == "type" else guard, cancel)
            wait_for(expected, settle=bool(value))
            if value:
                self._recent_edit = (before, value, expected, time.monotonic())
                succeeded = True
        finally:
            self._editing = None
            if value and not succeeded:
                self._recent_edit = None

    @_window_call
    def refresh_title(self, hwnd, cancel):
        """Re-verify the same process/HWND after intentional navigation and sync its title."""
        import psutil
        _check(cancel)
        identity = self.targets.get(hwnd)
        if self.independent and self.foreground() in self.targets:
            raise ControlError("Вы перешли в выбранное окно. Фоновый ввод остановлен.")
        current = self.independent.current if self.independent else self.foreground()
        if (not identity or current != hwnd
                or not self.gui.IsWindow(hwnd) or not self.gui.IsWindowVisible(hwnd)
                or not self.gui.IsWindowEnabled(hwnd) or self.gui.IsIconic(hwnd)
                or tuple(self.process.GetWindowThreadProcessId(hwnd)) != identity[:2]):
            raise ControlError(_CHANGED)
        tid, pid, born, _ = identity
        try:
            if psutil.Process(pid).create_time() != born:
                raise ControlError(_CHANGED)
        except psutil.Error:
            raise ControlError(_CHANGED) from None
        hosted = getattr(self, "_hosted", {}).get(hwnd)
        if hosted:
            child, ctid, cpid, cborn = hosted
            if (not self.gui.IsChild(hwnd, child) or not self.gui.IsWindowVisible(child)
                    or tuple(self.process.GetWindowThreadProcessId(child)) != (ctid, cpid)):
                raise ControlError(_CHANGED)
            try:
                if psutil.Process(cpid).create_time() != cborn:
                    raise ControlError(_CHANGED)
            except psutil.Error:
                raise ControlError(_CHANGED) from None
        title = self.gui.GetWindowText(hwnd).strip()
        if self._cloaked(hwnd) or not title:
            raise ControlError(_CHANGED)
        self.targets[hwnd] = (tid, pid, born, title)
        _check(cancel)
        return title

    sync_title = refresh_title

    @_window_call
    def focus(self, hwnd, cancel, *, source=None):
        import psutil
        self.check(hwnd, cancel, active=False)
        tid, pid, born, title = self.targets[hwnd]
        try:
            actual = self.gui.GetWindowText(hwnd).strip()
            if (psutil.Process(pid).create_time() != born or self._cloaked(hwnd)
                    or (not self.independent and (
                        not actual
                        or actual.removeprefix("*").strip() != title.removeprefix("*").strip()))):
                raise ControlError(_CHANGED)
            if not self.independent and actual != title:
                self.targets[hwnd] = (tid, pid, born, actual)
        except (psutil.Error, self.gui.error, OSError):
            raise ControlError(_CHANGED) from None
        if self.independent:
            if source is not None:
                self.check(source, cancel)
            self._check_popup(hwnd)
            if self.gui.IsIconic(hwnd):
                raise ControlError("Разверните окно перед запуском фонового ввода.")
            self.independent.current = hwnd
            self.check(hwnd, cancel)
            return
        # After a preview, the only legitimate interruption is Astra's own
        # review dialog. Never take focus back from a newly opened search box.
        current = self.foreground()
        if (getattr(cancel, "live", None) and source is None and current not in (hwnd, self._live_origin)
                and (not current or self.process.GetWindowThreadProcessId(current)[1] != os.getpid())):
            raise ControlError("Активное приложение сменилось. Ввод отменён.")
        if source is not None:
            self.check(source, cancel)
            if current != source:
                raise ControlError(_CHANGED)
        elif getattr(self, "_observed_field", None) and current != hwnd:
            if not current or self.process.GetWindowThreadProcessId(current)[1] != os.getpid():
                raise ControlError("Фокус перешёл в другое окно. Выберите нужное окно заново.")
        self._check_popup(hwnd)
        if self.gui.IsIconic(hwnd):
            _check(cancel)
            self.user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
        if self.foreground() != hwnd:
            if source is not None:
                self.check(source, cancel)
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
        self._check_popup(hwnd)
        if getattr(self, "_automatic", False) or getattr(cancel, "live", None):
            self._wait_for_field(hwnd, cancel)

    @_window_call
    def point(self, hwnd, point, cancel, *, box=None, label=""):
        """A guide never moves or clicks the system mouse."""
        from .pc_cursor import show_cursor
        with _physical_pixels(self.user), self._uncover(cancel, dict(x=point[0], y=point[1])):
            self.check(hwnd, cancel)
            if not show_cursor(hwnd, point, cancel, dwell=1.6, box=box, label=label):
                raise ControlError("Надпись перекрыта другим окном. Освободите её и попробуйте снова.")
            self.check(hwnd, cancel)

    @_window_call
    def close_window(self, hwnd, cancel, *, allow_unsaved=False):
        """Politely request window close via WM_CLOSE (never TerminateProcess)."""
        import psutil
        _check(cancel)
        identity = self.targets.get(hwnd)
        if (not identity or not self.gui.IsWindow(hwnd)
                or tuple(self.process.GetWindowThreadProcessId(hwnd)) != identity[:2]):
            raise ControlError(_CHANGED)
        _, pid, born, _ = identity
        try:
            if psutil.Process(pid).create_time() != born:
                raise ControlError(_CHANGED)
        except psutil.Error:
            raise ControlError(_CHANGED) from None
        hosted = getattr(self, "_hosted", {}).get(hwnd)
        if hosted:
            child, ctid, cpid, cborn = hosted
            if (not self.gui.IsChild(hwnd, child)
                    or tuple(self.process.GetWindowThreadProcessId(child)) != (ctid, cpid)):
                raise ControlError(_CHANGED)
            try:
                if psutil.Process(cpid).create_time() != cborn:
                    raise ControlError(_CHANGED)
            except psutil.Error:
                raise ControlError(_CHANGED) from None
        title = self.gui.GetWindowText(hwnd).strip()
        if title.startswith("*") and not allow_unsaved:
            return "unsaved"
        _check(cancel)
        if not self.user.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE
            raise ControlError("Windows отклонила запрос на закрытие окна.")
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            if not self.gui.IsWindow(hwnd):
                return "closed"
            if hosted and not self.gui.IsWindowVisible(hwnd):
                return "closed"
            popup = self.user.GetLastActivePopup(hwnd)
            if popup and popup != hwnd and self.gui.IsWindowVisible(popup):
                return "prompt"
            if cancel.wait(.05):
                raise InterruptedError
        if not self.gui.IsWindow(hwnd) or (hosted and not self.gui.IsWindowVisible(hwnd)):
            return "closed"
        popup = self.user.GetLastActivePopup(hwnd)
        if popup and popup != hwnd and self.gui.IsWindowVisible(popup):
            return "prompt"
        return "still_open"

    @_window_call
    def window_action(self, hwnd, op: str, cancel) -> str:
        """Safely minimize, maximize, or restore a verified target window."""
        commands = {"minimize": 6, "maximize": 3, "restore": 9}
        key = op.strip().casefold() if isinstance(op, str) else ""
        cmd = commands.get(key)
        if cmd is None:
            raise ControlError("Неподдерживаемое действие с окном.")
        if hwnd not in self.targets:
            raise ControlError(_CHANGED)
        self.check(hwnd, cancel, active=False)
        _check(cancel)
        self.gui.ShowWindow(hwnd, cmd)
        return key

    @_window_call
    def read_calculator_result(self, hwnd, cancel):
        """Read the displayed value from Windows Calculator via UIA AutomationId."""
        import re
        from .pc_independent import _automation, _client

        self.check(hwnd, cancel)
        with _physical_pixels(self.user):
            try:
                with _client() as client:
                    uia = _automation()
                    root = client.ElementFromHandle(hwnd)
                    if not root or root.CurrentNativeWindowHandle != hwnd:
                        return None
                    cond = client.CreatePropertyCondition(uia.UIA_AutomationIdPropertyId, "CalculatorResults")
                    el = root.FindFirst(uia.TreeScope_Descendants, cond)
                    if not el:
                        return None
                    raw = (el.CurrentName or "").strip()
                    if not raw:
                        return None
                    cleaned = re.sub(
                        r"^(?:отображать\s+как|дисплей(?:\s+показывает)?|результат|display\s+is)\s*[:：]?\s*",
                        "",
                        raw,
                        flags=re.I,
                    ).strip()
                    return cleaned or None
            except InterruptedError:
                raise
            except Exception:
                return None

    @contextmanager
    def _uncover(self, cancel, action):
        make_room = getattr(getattr(cancel, "live", None), "make_room", None)
        if self.independent or not make_room or "x" not in action:
            yield
            return
        points = ((action["x"], action["y"]),)
        if "to_x" in action:
            points += ((action["to_x"], action["to_y"]),)
        try:
            make_room(points, cancel)
            _check(cancel)
            yield
        finally:
            make_room((), cancel)

    def has_active_dialog(self, hwnd) -> bool:
        """Return True if hwnd owns a visible modal/popup dialog (including Chromium Views prompts)."""
        if not hwnd:
            return False
        user = getattr(self, "user", None)
        gui = getattr(self, "gui", None)
        if user is None or gui is None:
            return False
        gui_err = getattr(gui, "error", OSError)
        try:
            popup = user.GetLastActivePopup(hwnd)
            if popup and popup != hwnd and gui.IsWindowVisible(popup):
                return True
        except (gui_err, OSError, AttributeError, TypeError):
            return True

        get_window = getattr(user, "GetWindow", None)
        enum_windows = getattr(gui, "EnumWindows", None)
        if get_window is None or enum_windows is None:
            return False

        found = [False]

        def check_owned(candidate, _):
            if found[0] or not candidate or candidate == hwnd:
                return True
            try:
                if (not gui.IsWindowVisible(candidate)
                        or not gui.IsWindowEnabled(candidate)
                        or self._cloaked(candidate)):
                    return True
                if get_window(candidate, 4) == hwnd:  # GW_OWNER = 4
                    found[0] = True
            except (gui_err, OSError):
                pass
            return True

        try:
            enum_windows(check_owned, None)
        except (gui_err, OSError):
            return True
        return found[0]

    def open_browser_url(self, url: str, *, app: str | None = None, new_tab: bool = True) -> bool:
        """Open a validated http(s) URL in a new browser tab via OS/browser IPC.

        Never overwrites an existing tab or sends keyboard input into an active modal dialog.
        """
        import subprocess
        from .pc_apps import find_app_executable, validate_http_url

        if not isinstance(url, str):
            raise ControlError("Недопустимый адрес сайта.")
        resolved = validate_http_url(url)
        if not resolved:
            raise ControlError("Недопустимый адрес сайта.")
        safe_url = resolved[0]
        if (not safe_url.startswith(("http://", "https://"))
                or any(ch in safe_url for ch in ('"', "<", ">", "`", "|", "\r", "\n", "\x00"))):
            raise ControlError("Недопустимый адрес сайта.")
        if not new_tab:
            return False
        app_key = app.strip().casefold() if isinstance(app, str) else ""
        named = {
            "chrome": "chrome", "chrome.exe": "chrome",
            "edge": "edge", "msedge": "edge", "msedge.exe": "edge",
            "firefox": "firefox", "firefox.exe": "firefox",
        }.get(app_key)
        if named is not None:
            cmd = find_app_executable(named)
            if not cmd or len(cmd) != 1:
                return False
            try:
                subprocess.Popen(
                    [cmd[0], safe_url],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True
            except OSError:
                raise ControlError("Не удалось открыть ссылку в браузере.") from None
        if not app_key or app_key in {"браузер", "browser"}:
            try:
                os.startfile(safe_url)
                return True
            except OSError:
                raise ControlError("Не удалось открыть ссылку в браузере.") from None
        return False

    def _check_popup(self, hwnd):
        if self.has_active_dialog(hwnd):
            raise ControlError("Открыт отдельный диалог. Выберите его для новой команды.")

    def field(self, hwnd):
        identity = self.targets.get(hwnd)
        if not identity:
            raise ControlError(_CHANGED)
        if self.independent:
            return self.independent.field(hwnd)
        info = _ThreadInfo(ct.sizeof(_ThreadInfo))
        if (not self.user.GetGUIThreadInfo(identity[0], ct.byref(info))
                or info.active != hwnd or not info.focus):
            raise ControlError(_CHANGED)
        return info.focus

    @_window_call
    def selected_text(self, hwnd, cancel):
        from .pc_access import selected_text
        self.check(hwnd, cancel)
        with _physical_pixels(self.user):
            area = self._area(hwnd)
            try:
                text = selected_text(hwnd, area)
            except Exception:
                # Most games and some custom controls don't publish TextPattern.
                text = ""
        self.check(hwnd, cancel)
        return text

    @_window_call
    def conversation_controls(self, hwnd, cancel):
        from .pc_access import conversation_controls
        self.check(hwnd, cancel)
        self._check_popup(hwnd)
        with _physical_pixels(self.user):
            area = self._area(hwnd)
            try:
                controls = conversation_controls(hwnd, area, cancel)
            except (ControlError, InterruptedError):
                raise
            except Exception:
                raise ControlError("Мессенджер не открыл элементы окна для проверки в Windows.") from None
            if self._area(hwnd) != area:
                raise ControlError(_CHANGED)
        self.check(hwnd, cancel)
        return controls

    @_window_call
    def find_label(self, hwnd, label, cancel):
        from .pc_access import find_control_by_label
        self.check(hwnd, cancel)
        self._check_popup(hwnd)
        with _physical_pixels(self.user):
            area = self._area(hwnd)
            try:
                found = find_control_by_label(hwnd, area, label, cancel)
            except (ControlError, InterruptedError):
                raise
            except Exception:
                found = None
            if found is not None and self._area(hwnd) != area:
                raise ControlError(_CHANGED)
        self.check(hwnd, cancel)
        return found

    @_window_call
    def area(self, hwnd):
        """Visible client rectangle, clipped to the display that contains most of the window."""
        with _physical_pixels(self.user):
            return self._area(hwnd)

    def _client(self, hwnd):
        # Map both corners. The size reported in client units is not always
        # the physical extent on a monitor with a different DPI.
        width, height = self.gui.GetClientRect(hwnd)[2:]
        left, top = self.gui.ClientToScreen(hwnd, (0, 0))
        right, bottom = self.gui.ClientToScreen(hwnd, (width, height))
        return left, top, right, bottom

    def _area(self, hwnd):
        api = self.input.api
        monitor = api.GetMonitorInfo(api.MonitorFromWindow(hwnd, 2))["Monitor"]
        left, top, right, bottom = self._client(hwnd)
        x, y = max(left, monitor[0]), max(top, monitor[1])
        w, h = min(right, monitor[2]) - x, min(bottom, monitor[3]) - y
        if w <= 0 or h <= 0:
            raise ControlError(_CHANGED)
        return x, y, w, h

    @_window_call
    def capture(self, hwnd, cancel):
        """Capture the selected HWND only. Never fall back to sharing the desktop."""
        from PIL import ImageGrab

        with _physical_pixels(self.user):
            self.check(hwnd, cancel)
            self._check_popup(hwnd)
            if getattr(cancel, "live", None) and not self.independent:
                self._guard_control(None, cancel, inspecting=True, hwnd=hwnd)
            if getattr(self, "_pending_edit", None) == hwnd:
                # A delayed repaint can add Notepad's unsaved marker. Bind
                # it before the next preview, never while returning from one.
                self._pending_edit = None
                meta = self.targets[hwnd]
                title = self.gui.GetWindowText(hwnd).strip()
                if title.removeprefix("*").strip() != meta[3].removeprefix("*").strip():
                    raise ControlError(_CHANGED)
                self.targets[hwnd] = (*meta[:3], title)
            area = self._area(hwnd)
            left, top, right, bottom = self.gui.GetWindowRect(hwnd)
            self.check(hwnd, cancel)
            self._observed_field = (hwnd, self.field(hwnd))
            rendered = bool(self.independent)
            if self.independent:
                frame = _render_window(hwnd, right - left, bottom - top)
            else:
                frame = None
                try:
                    frame = ImageGrab.grab(window=hwnd)
                except Exception:
                    frame = None
                black = False
                if frame is not None:
                    rgb = frame if frame.mode == "RGB" else frame.convert("RGB")
                    try:
                        black = rgb.getbbox() is None
                    finally:
                        if rgb is not frame:
                            rgb.close()
                if frame is None or black:
                    if frame is not None:
                        frame.close()
                        frame = None
                    # Chromium/Electron GPU surfaces (Discord, Chrome, Edge) can
                    # return an all-black frame from ImageGrab; fall back cleanly
                    # to PrintWindow (PW_RENDERFULLCONTENT) on the exact granted HWND.
                    frame = _render_window(hwnd, right - left, bottom - top)
                    rendered = True
            try:
                self.check(hwnd, cancel)
                if self.independent:
                    self._check_popup(hwnd)
                if self._area(hwnd) != area:
                    raise ControlError(_CHANGED)
                cx, cy, cr, cb = self._client(hwnd)
                is_client = not rendered and frame.size == (cr - cx, cb - cy)
                is_window = frame.size == (right - left, bottom - top)
                if is_client and is_window and (cx, cy) != (left, top):
                    raise ControlError("Не удалось определить границы снимка окна.")
                if is_client:
                    left, top = cx, cy
                elif not is_window:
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

    def _is_chromium(self, hwnd):
        if not hwnd:
            return False
        try:
            return self.gui.GetClassName(hwnd) == "Chrome_WidgetWin_1"
        except Exception:
            return False

    def _guard_control(self, action, cancel, *, inspecting=False, hwnd=None):
        """Check the focused field or actual hit target without reading its value."""
        from .pc_independent import _client, _automation
        from .pc_live import sensitive

        _check(cancel)
        target_hwnd = hwnd or self.foreground()
        chromium = False
        if target_hwnd and (inspecting or (action and action.get("action") in {"key", "type"})):
            if target_hwnd == self.foreground() and self._is_chromium(target_hwnd):
                try:
                    self.field(target_hwnd)
                    chromium = True
                except ControlError:
                    chromium = False
        try:
            with _client() as client:
                uia = _automation()
                element = None
                if action and "x" in action:
                    element = client.ElementFromPoint(uia.tagPOINT(action["x"], action["y"]))
                else:
                    try:
                        element = client.GetFocusedElement()
                    except Exception:
                        if not chromium:
                            raise
                        element = None
                    if not element and chromium:
                        # Waking Chromium's lazy UIA tree via ElementFromHandle often
                        # makes the real focused element (including password fields) visible.
                        root_el = None
                        try:
                            root_el = client.ElementFromHandle(target_hwnd)
                        except Exception:
                            root_el = None
                        if root_el is not None:
                            if root_el.CurrentIsPassword:
                                raise ControlError("Защищённое или недоступное поле. Управление у вас.")
                            try:
                                element = client.GetFocusedElement()
                            except Exception:
                                element = None
                        if not element:
                            if inspecting:
                                _check(cancel)
                                return
                            if root_el is not None:
                                element = root_el
                if not element or element.CurrentIsPassword:
                    raise ControlError("Защищённое или недоступное поле. Управление у вас.")
                if inspecting or getattr(cancel, "verified_input", False):
                    return
                role = element.CurrentControlType
                if role in (uia.UIA_ButtonControlTypeId, uia.UIA_HyperlinkControlTypeId, uia.UIA_MenuItemControlTypeId):
                    if sensitive((element.CurrentName or "")[:150]):
                        raise ControlError("Проверьте действие на экране и подтвердите его самостоятельно.")
                if action and action.get("keys") == ["enter"] and role == uia.UIA_EditControlTypeId:
                    import re
                    if re.search(r"сообщени|message|reply|chat|отправ", element.CurrentName or "", re.I):
                        raise ControlError("Для отправки сообщения используйте «Мессенджер» с проверкой текста.")
        except (ControlError, InterruptedError):
            raise
        except Exception:
            if inspecting and chromium:
                _check(cancel)
                return
            raise ControlError("Windows не смогла проверить поле. Попробуйте режим «С проверкой».") from None
        _check(cancel)

    @_window_call
    def perform(self, action, hwnd, area, cancel):
        allow_sync = (getattr(cancel, "allow_title_change", False) or getattr(self, "_allow_title_sync", False))
        # A general navigation grant must never disable the document checks.
        if hwnd in getattr(self, "_notepads", ()):
            if action.get("keys") != ["ctrl", "n"]:
                allow_sync = False
        else:
            self._recent_edit = None
        if allow_sync:
            self.refresh_title(hwnd, cancel)
        else:
            self.check(hwnd, cancel)
        with _physical_pixels(self.user), self._uncover(cancel, action):
            if allow_sync:
                self.refresh_title(hwnd, cancel)
            else:
                self.check(hwnd, cancel)
            keyboard = action["action"] in {"key", "type"}
            field = self.field(hwnd) if keyboard else None
            observed = getattr(self, "_observed_field", None)
            if keyboard and observed and observed != (hwnd, field):
                raise ControlError(_CHANGED)

            def guard(point=None):
                if allow_sync:
                    self.refresh_title(hwnd, cancel)
                else:
                    self.check(hwnd, cancel)
                if keyboard or self.independent:
                    self._check_popup(hwnd)
                if self._area(hwnd) != area or (keyboard and self.field(hwnd) != field):
                    raise ControlError(_CHANGED)
                if point is not None and not self.independent:
                    target = self.gui.WindowFromPoint(point)
                    if not target or self.gui.GetAncestor(target, 2) != hwnd:  # GA_ROOT
                        raise ControlError("Точка перекрыта другим окном. Управление у вас.")
                _check(cancel)

            if self.independent:
                observed_doc = (hwnd in getattr(self, "_notepads", ()) and
                                (action["action"] == "type" or action.get("keys") == ["enter"]))
                succeeded = False
                if observed_doc:
                    doc = self.notepad_binding(hwnd, cancel)
                    value = action.get("text") or "\n"
                    expected = doc.after(action)
                    self._editing = doc, value
                try:
                    self.independent.perform(action, hwnd, area, guard, cancel)
                    self.check(hwnd, cancel)
                    if observed_doc:
                        if self._document(hwnd, doc.field) != expected:
                            raise ControlError("Блокнот не подтвердил результат фонового ввода.")
                        self._recent_edit = (doc, value, expected, time.monotonic())
                        succeeded = True
                finally:
                    self._editing = None
                    if observed_doc and not succeeded:
                        self._recent_edit = None
                return
            if getattr(cancel, "live", None):
                if action["action"] not in {"scroll", "move"}:
                    self._guard_control(action, cancel, hwnd=hwnd)
                if "x" in action and action["action"] != "scroll":
                    from .pc_cursor import show_cursor
                    point = action["x"], action["y"]
                    guard(point)
                    show_cursor(hwnd, point, cancel, origin=self.input.api.GetCursorPos(), dwell=.08,
                                box=getattr(cancel, "_highlight_box", None))
            if (hwnd in getattr(self, "_notepads", ())
                    and (action["action"] == "type" or "+".join(action.get("keys", ())) in {
                        "ctrl+a", "ctrl+end", "ctrl+home", "end", "enter"})):
                self._perform_document(action, hwnd, field, guard, cancel)
            else:
                self.input.perform(action, guard, cancel)
            _check(cancel)
            # A legitimate edit or navigation can change the title.
            if self.foreground() == hwnd:
                if allow_sync:
                    self.refresh_title(hwnd, cancel)
                else:
                    self.check(hwnd, cancel)
                self._pending_edit = hwnd if keyboard and observed else None

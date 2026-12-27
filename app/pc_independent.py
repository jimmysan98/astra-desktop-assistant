"""Per-request virtual pointer, keyboard and selection for an approved HWND.

UI Automation resolves controls *under that root*, even under other windows.
No global input, focus calls, clipboard, coordinates from the system pointer,
or fallback to SendInput. Never keep a COM object across worker threads.
"""
from __future__ import annotations

import ctypes as ct
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import time

from .pc_commands import ControlError, independent_action
from .pc_cursor import show_cursor
from .pc_win_input import _check

_UNSUPPORTED = ("Приложение не поддерживает это действие в фоновом режиме. "
                "Проверьте доступность элемента и результат перед повтором.")
_NOT_ENABLED = ("Приложение отклонило фоновый ввод. Оставьте часть окна видимой, проверьте, "
                "что элемент доступен, и сверьте результат перед повтором.")
_FIELD_CHANGED = "Поле или выделение изменилось. Фоновый ввод остановлен."
_AMBIGUOUS = "Не удалось однозначно выбрать поле. Начните серию с клика по полю ввода."
_SCROLL_UNCONFIRMED = "Окно не подтвердило прокрутку. Проверьте положение страницы перед повтором."
_INPUT_UNCONFIRMED = "Приложение не подтвердило ввод. Проверьте результат перед повтором."
_UPDATE_TIMEOUT = 2.0
_LIMIT = 60_000  # EM_GETSEL packs two UTF-16 offsets into a DWORD.
_EDIT = {"Edit", "Document"}
_BUTTON = {"Button", "CheckBox", "RadioButton", "Hyperlink"}


@lru_cache(maxsize=1)
def _automation():
    import win32api
    import comtypes.client
    return comtypes.client.GetModule(str(Path(win32api.GetSystemDirectory()) / "UIAutomationCore.dll"))


@contextmanager
def _client():
    # asyncio's executor may reuse a thread already initialized by .NET or OCR.
    try:
        uia = _automation()
    except OSError as exc:
        if exc.winerror != -2147417850:  # RPC_E_CHANGED_MODE on first comtypes import
            raise
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as pool:
            uia = pool.submit(_automation).result()
    import comtypes.client
    ole32 = ct.windll.ole32
    hr = ole32.CoInitializeEx(None, 0)
    if hr not in (0, 1, -2147417850):
        raise ControlError(_UNSUPPORTED)
    try:
        client = comtypes.client.CreateObject(uia.CUIAutomation8, interface=uia.IUIAutomation2)
        client.AutoSetFocus = False
        client.ConnectionTimeout = 1000
        client.TransactionTimeout = 1500
        if client.AutoSetFocus:
            raise ControlError(_UNSUPPORTED)
        yield client
    finally:
        if hr in (0, 1):
            ole32.CoUninitialize()


def _pattern(element, name):
    uia = _automation()
    obj = element.GetCurrentPattern(getattr(uia, "UIA_" + name + "PatternId"))
    if not obj:
        raise ControlError(_UNSUPPORTED)
    return obj.QueryInterface(getattr(uia, "IUIAutomation" + name + "Pattern"))


def _box(rect):
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


@dataclass(frozen=True)
class _Target:
    element: object
    uid: tuple
    role: str
    box: tuple
    native: int

    def contains(self, point):
        x, y, w, h = self.box
        return x <= point[0] < x+w and y <= point[1] < y+h


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def _offset(text, units):
    """Reject a position inside a surrogate pair or past the end."""
    data = text.encode("utf-16-le")
    if not 0 <= 2 * units <= len(data):
        raise ControlError(_FIELD_CHANGED)
    try:
        return len(data[:2 * units].decode("utf-16-le"))
    except UnicodeDecodeError:
        raise ControlError(_FIELD_CHANGED) from None


def _line(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _native_selection(raw, separator, positions):
    """Map UTF-16 offsets without inventing CRLF pairs in mixed documents."""
    text = _line(raw)
    # RichEdit exposes CRLF via WM_GETTEXT but normally counts a single CR
    # per paragraph in EM_GETSEL. A plain Edit counts the actual code units.
    basis = text.replace("\n", "\r") if separator == "\r" else raw
    if separator == "\r" and "\r\n" in raw and "\r" in raw.replace("\r\n", ""):
        # An offset beyond the normalized length proves the raw layout.
        # Inside the ambiguous range we must not guess a caret location.
        if max(positions) > _units(basis):
            basis = raw
        elif any(pos > _units(raw.partition("\r\n")[0]) for pos in positions):
            raise ControlError("Не удалось однозначно определить выделение при смешанных переносах строк.")
    selection = []
    for pos in positions:
        index = _offset(basis, pos)
        if index and basis[index-1:index+1] == "\r\n":
            raise ControlError(_FIELD_CHANGED)
        selection.append(len(_line(basis[:index])))
    return text, tuple(selection), basis


def _native_position(text, position, basis):
    if _line(basis) != text or not 0 <= position <= len(text):
        raise ControlError(_FIELD_CHANGED)
    if "\r\n" not in basis:
        return _units(basis[:position])
    if position == len(text):
        return _units(basis)
    raw_position = position
    for match in re.finditer(r"\r\n", basis):
        if match.start() >= raw_position:
            break
        raw_position += 1
    return _units(basis[:raw_position])


def _word(text, at):
    for part in re.finditer(r"\w+|[^\w\s]+", text):
        if part.start() <= at < part.end():
            return part.span()
    raise ControlError("В этой точке не удалось выделить слово.")


def _keystroke(action, text, anchor, caret, newline):
    """Return a local directed selection and an optional replacement."""
    if action["action"] == "type":
        return anchor, caret, action["text"]
    chord = "+".join(action["keys"])
    if chord == "ctrl+a":
        return 0, len(text), None
    if chord in ("space", "enter", "shift+enter") or len(chord) == 1:
        if "enter" in chord and not newline:
            raise ControlError(_UNSUPPORTED)
        return anchor, caret, {"space": " ", "enter": newline, "shift+enter": newline}.get(chord, chord)
    if chord in ("backspace", "delete"):
        if anchor == caret:
            if chord == "delete":
                caret = min(len(text), caret + 1)
            else:
                anchor = max(0, anchor - 1)
        return anchor, caret, ""
    key = action["keys"][-1]
    shift = chord.startswith("shift+")
    if chord in ("ctrl+home", "ctrl+end"):
        dest = 0 if key == "home" else len(text)
    elif chord in ("ctrl+left", "ctrl+right", "ctrl+backspace"):
        starts = [m.start() for m in re.finditer(r"\w+|[^\w\s]+", text)]
        if key == "right":
            dest = next((i for i in starts if i > caret), len(text))
        else:
            dest = max((i for i in starts if i < caret), default=0)
        if key == "backspace":
            return anchor, dest if anchor == caret else caret, ""
    elif key in ("left", "right"):
        if anchor != caret and not shift:
            dest = min(anchor, caret) if key == "left" else max(anchor, caret)
        else:
            dest = max(0, min(len(text), caret + (1 if key == "right" else -1)))
    elif key in ("home", "end", "up", "down"):
        start = text.rfind("\n", 0, caret) + 1
        end = text.find("\n", caret)
        end = len(text) if end < 0 else end
        if key == "up":
            prev = text.rfind("\n", 0, max(0, start - 1)) + 1
            dest = max(0, min(start - 1, prev + caret - start))
        elif key == "down":
            next_end = text.find("\n", end + 1)
            dest = min(end + 1 + caret - start, len(text) if next_end < 0 else next_end)
        else:
            dest = start if key == "home" else end
    else:
        raise ControlError(_UNSUPPORTED)
    return anchor if shift else dest, dest, None


def _range_index(element, point, text):
    uia = _automation()
    pattern = _pattern(element, "Text")
    hit = pattern.RangeFromPoint(uia.tagPOINT(*point))
    prefix = pattern.DocumentRange
    prefix.MoveEndpointByRange(uia.TextPatternRangeEndpoint_End, hit, uia.TextPatternRangeEndpoint_Start)
    before = _line(prefix.GetText(_LIMIT + 1))
    if before == text + "\n":  # implicit final paragraph in RichEdit
        return len(text)
    if not text.startswith(before):
        raise ControlError(_FIELD_CHANGED)
    return len(before)


def _message(handle, message, wparam=0, lparam=0):
    import win32con as w
    import win32gui as gui
    ok, result = gui.SendMessageTimeout(handle, message, wparam, lparam,
                                        w.SMTO_ABORTIFHUNG | w.SMTO_BLOCK | 0x20, 500)
    if not ok:
        raise ControlError(_UNSUPPORTED)
    return result


def _wait_for_update(read, before, guard, cancel):
    """Background Chromium tabs can defer accessibility updates for a second.

    Only poll the approved target. Never retry the original input on timeout.
    """
    deadline = time.monotonic() + _UPDATE_TIMEOUT
    while True:
        guard()
        current = read()
        if current != before or time.monotonic() >= deadline:
            return current
        if cancel.wait(.04):
            raise InterruptedError


class _Editor:
    """Use the native selection in Edit/RichEdit, a private caret for UIA fields."""
    @classmethod
    def native(cls, handle):
        return cls(_Target(None, (), "Document", (), handle))

    def __init__(self, target):
        import win32con as w
        import win32gui as gui
        self.target = target
        self.handle = h = target.native
        self.newline = ""
        self.separator = "\n"
        if h:
            style = self._writable_style()
            self.separator = "\r\n" if gui.GetClassName(h).lower() == "edit" else "\r"
            if style & w.ES_MULTILINE:
                self.newline = "\n"
        else:
            if target.role != "Edit":
                raise ControlError(_UNSUPPORTED)
            self.value = _pattern(target.element, "Value")
            # Invoke/Value can activate a window even with AutoSetFocus off.
            # Use the accessibility provider's direct value/default action.
            self.pattern = _pattern(target.element, "LegacyIAccessible")

    def _writable_style(self):
        import win32con as w
        import win32gui as gui
        style = gui.GetWindowLong(self.handle, w.GWL_STYLE)
        if style & (w.ES_PASSWORD | w.ES_READONLY) or _message(self.handle, w.EM_GETPASSWORDCHAR):
            raise ControlError(_UNSUPPORTED)
        return style

    def read(self, *, stable=False):
        import win32con as w
        h = self.handle
        if not h:
            if self.target.element.CurrentIsPassword or self.value.CurrentIsReadOnly:
                raise ControlError(_UNSUPPORTED)
            value = self.pattern.CurrentValue
            if value is None or len(value) > _LIMIT or "\n" in value or "\r" in value:
                raise ControlError(_UNSUPPORTED)
            return value, None
        self._writable_style()
        if stable:
            # SendInput is asynchronous. Discard torn reads, never replay a key.
            for _ in range(5):
                pair = _message(h, w.EM_GETSEL)
                try:
                    result = self._read_native()
                except ControlError:
                    if pair == _message(h, w.EM_GETSEL):
                        raise
                else:
                    if pair == _message(h, w.EM_GETSEL):
                        return result
                time.sleep(.005)
            raise ControlError("Не удалось получить согласованное состояние документа.")
        return self._read_native()

    def _read_native(self):
        import win32con as w
        h = self.handle
        size = _message(h, w.WM_GETTEXTLENGTH)
        if not 0 <= size <= _LIMIT:
            raise ControlError("Для проверки ввода выберите документ короче 60 000 знаков.")
        buffer = ct.create_unicode_buffer(size + 1)
        count = _message(h, w.WM_GETTEXT, size + 1, ct.addressof(buffer))
        if count != _units(buffer.value) or (size and not count):
            raise ControlError(_FIELD_CHANGED)
        pair = _message(h, w.EM_GETSEL) & 0xffffffff
        value, selection, self._basis = _native_selection(
            buffer.value, self.separator, (pair & 65535, pair >> 16))
        return value, selection

    def place_caret(self, text, position):
        import win32con as w
        self._writable_style()
        if self._read_native()[0] != text:
            raise ControlError(_FIELD_CHANGED)
        offset = _native_position(text, position, self._basis)
        _message(self.handle, w.EM_SETSEL, offset, offset)

    def replace_selection(self, value):
        """One undoable native edit, addressed to the already approved field."""
        import win32con as w
        if not self.handle or not self.newline:
            raise ControlError(_UNSUPPORTED)
        self._writable_style()
        _message(self.handle, w.EM_REPLACESEL, 1, value.replace("\n", self.separator))

    def apply(self, text, start, end, replacement, before_edit, guard, cancel):
        import win32con as w
        a, b = sorted((start, end))
        expected = text if replacement is None else text[:a] + replacement + text[b:]
        if _units(expected.replace("\n", self.separator)) > _LIMIT:
            raise ControlError(_UNSUPPORTED)
        if self.handle:
            def native(pos):
                return _native_position(text, pos, getattr(self, "_basis", text.replace("\n", self.separator)))

            before_edit()
            _message(self.handle, w.EM_SETSEL, native(start), native(end))
            before_edit((a, b))
            if replacement is not None:
                _message(self.handle, w.EM_REPLACESEL, 1, replacement.replace("\n", self.separator))
            guard()
            _message(self.handle, w.EM_SCROLLCARET)
        elif replacement is not None:
            before_edit()
            self.pattern.SetValue(expected)
            if expected != text and _wait_for_update(lambda: self.read()[0], text, guard, cancel) != expected:
                raise ControlError(_INPUT_UNCONFIRMED)
        guard()
        if replacement is not None:
            start = end = a + len(replacement)
        value, selection = self.read()
        if value != expected or (selection is not None and selection != tuple(sorted((start, end)))):
            raise ControlError(_INPUT_UNCONFIRMED)
        return hash(value), start, end


class IndependentInput:
    def __init__(self, desktop):
        self.desktop = desktop
        self.current = None
        self.pointer = None
        self._fields = {}
        self._selections = {}

    def field(self, hwnd):
        return self._fields.get(hwnd, hwnd)

    def _targets(self, client, hwnd, area, cancel, *, scroll=False):
        uia = _automation()
        root = client.ElementFromHandle(hwnd)
        if not root or root.CurrentNativeWindowHandle != hwnd:
            raise ControlError(_FIELD_CHANGED)
        roles = {getattr(uia, "UIA_" + role + "ControlTypeId"): role for role in _BUTTON | _EDIT}
        kinds = [client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, role) for role in roles]
        if scroll:
            kinds.append(client.CreatePropertyCondition(uia.UIA_IsScrollPatternAvailablePropertyId, True))
        condition = client.CreateAndCondition(client.CreatePropertyCondition(uia.UIA_IsOffscreenPropertyId, False),
                                              client.CreateOrConditionFromArray(kinds))
        cache = client.CreateCacheRequest()
        for item in ("RuntimeId", "BoundingRectangle", "ControlType", "IsEnabled", "IsPassword",
                     "NativeWindowHandle", "AutomationId"):
            cache.AddProperty(getattr(uia, "UIA_" + item + "PropertyId"))
        items = root.FindAllBuildCache(uia.TreeScope_Descendants, condition, cache)
        if items.Length > 2000:
            raise ControlError(_UNSUPPORTED)
        x, y, width, height = area
        for index in range(items.Length):
            _check(cancel)
            element = items.GetElement(index)
            rect = element.CachedBoundingRectangle
            if (not element.CachedIsEnabled or element.CachedIsPassword
                    or max(rect.left, x) >= min(rect.right, x + width)
                    or max(rect.top, y) >= min(rect.bottom, y + height)
                    or element.CachedAutomationId in {"Close", "Minimize", "Maximize", "Restore"}):
                continue
            role = roles.get(element.CachedControlType, "Scroll")
            uid = tuple(element.GetCachedPropertyValue(uia.UIA_RuntimeIdPropertyId))
            h = element.CachedNativeWindowHandle
            if not h or role not in _EDIT or not self._native(hwnd, h):
                h = 0
            # An editor may span monitors. Keep its real bounds for the
            # identity check. Every point must still be in the granted crop.
            if not h and not (x <= rect.left and rect.right <= x + width
                              and y <= rect.top and rect.bottom <= y + height):
                continue
            if role == "Document" and not h and not scroll:
                continue  # a web page is not an input field
            yield _Target(element, uid, role, _box(rect), h)

    def _native(self, hwnd, h):
        gui = self.desktop.gui
        return (gui.IsChild(hwnd, h) and gui.GetAncestor(h, 2) == hwnd
                and self.desktop.process.GetWindowThreadProcessId(h)[1] == self.desktop.targets[hwnd][1]
                and gui.IsWindowEnabled(h) and gui.IsWindowVisible(h)
                and gui.GetClassName(h).lower() in {"edit", "richedit", "richedit20w", "richedit50w", "richeditd2dpt"})

    def _resolve(self, client, hwnd, area, cancel, point, scroll):
        items = self._targets(client, hwnd, area, cancel, scroll=scroll)
        if point is None:
            uid = self._fields.get(hwnd)
            # A direct keyboard command may use a single native editor. Never
            # guess between form fields, e.g. the page and a browser address bar.
            found = [t for t in items if t.role in _EDIT and (uid is None or t.uid == uid)]
            if len(found) != 1 or (uid is None and not found[0].native):
                raise ControlError(_FIELD_CHANGED if uid else _AMBIGUOUS)
            return found[0]
        found = [t for t in items if t.contains(point)]
        if scroll:
            uia = _automation()
            found = [t for t in found if t.native or t.element.GetCurrentPropertyValue(
                uia.UIA_IsScrollPatternAvailablePropertyId)]
            found.sort(key=lambda t: t.box[2] * t.box[3])
            if found:
                return found[0]
        if len(found) != 1:
            raise ControlError(_UNSUPPORTED)
        return found[0]

    def _verify(self, client, target, hwnd):
        uia = _automation()
        el = target.element
        if (not el.CurrentIsEnabled or el.CurrentIsPassword or el.CurrentIsOffscreen
                or _box(el.CurrentBoundingRectangle) != target.box
                or tuple(el.GetRuntimeId()) != target.uid
                or (target.role != "Scroll" and
                    el.CurrentControlType != getattr(uia, "UIA_" + target.role + "ControlTypeId"))
                or (target.native and (el.CurrentNativeWindowHandle != target.native
                                       or not self._native(hwnd, target.native)))):
            raise ControlError(_FIELD_CHANGED)
        walker = client.RawViewWalker
        hosted = self.desktop._hosted.get(hwnd)
        for _ in range(50):
            if not el:
                break
            if el.CurrentNativeWindowHandle == hwnd:
                return
            if (el.CurrentIsPassword or el.CurrentControlType == uia.UIA_TitleBarControlTypeId
                    or (el.CurrentControlType == uia.UIA_WindowControlTypeId
                        and (not hosted or el.CurrentNativeWindowHandle != hosted[0]))):
                break
            el = walker.GetParentElement(el)
        raise ControlError(_FIELD_CHANGED)

    def perform(self, action, hwnd, area, guard, cancel):
        try:
            with _client() as client:
                self._perform(client, action, hwnd, area, guard, cancel)
        except (ControlError, InterruptedError):
            raise
        except Exception as exc:
            # UIA provider errors can include private control values.
            if getattr(exc, "hresult", None) == -2147220992:  # UIA_E_ELEMENTNOTENABLED
                raise ControlError(_NOT_ENABLED) from None
            raise ControlError(_UNSUPPORTED) from None

    def _perform(self, client, action, hwnd, area, guard, cancel):
        guard()
        kind = action["action"]
        point = (action["x"], action["y"]) if "x" in action else None
        dest = (action["to_x"], action["to_y"]) if kind == "drag" else None
        for p in (point, dest):
            if p and not (area[0] <= p[0] < area[0]+area[2] and area[1] <= p[1] < area[1]+area[3]):
                raise ControlError("Точка за пределами окна.")
        if not independent_action(action):
            raise ControlError(_UNSUPPORTED)
        # Bind the target before feedback. A button or field appearing at the
        # same coordinates while the pointer animates must not receive input.
        if kind != "move":
            target = self._resolve(client, hwnd, area, cancel, point, kind == "scroll")
            guard()
        if point:
            previous = self.pointer[1] if self.pointer and self.pointer[0] == hwnd else None
            show_cursor(hwnd, point, cancel, origin=previous, dwell=.55 if kind == "move" else .14)
            self.pointer = (hwnd, point)
            guard()
        if kind == "move":
            return

        def check():
            guard()
            self._verify(client, target, hwnd)
            guard()

        check()
        if kind == "scroll":
            import win32con as w
            if target.native:
                before = _message(target.native, w.EM_GETFIRSTVISIBLELINE)
                guard()
                if not _message(target.native, w.EM_LINESCROLL, 0, -3 * action["amount"]):
                    raise ControlError(_UNSUPPORTED)
                after = _message(target.native, w.EM_GETFIRSTVISIBLELINE)
            else:
                # UIA Scroll() can bring the app to the foreground. Deliver
                # the wheel to the approved HWND only, never the global queue.
                pattern = _pattern(target.element, "Scroll")
                if not pattern.CurrentVerticallyScrollable or not all(-32768 <= n <= 32767 for n in point):
                    raise ControlError(_UNSUPPORTED)
                before = pattern.CurrentVerticalScrollPercent
                check()
                xy = (point[0] & 65535) | ((point[1] & 65535) << 16)
                _message(hwnd, w.WM_MOUSEWHEEL, (action["amount"] * 120 & 65535) << 16, xy)
                after = _wait_for_update(lambda: pattern.CurrentVerticalScrollPercent, before, guard, cancel)
            guard()
            if (before < 0 or after < 0 or (after - before) * action["amount"] >= 0):
                raise ControlError(_SCROLL_UNCONFIRMED)
            return
        if target.role in _BUTTON:
            if kind != "click":
                raise ControlError(_UNSUPPORTED)
            control = _pattern(target.element, "LegacyIAccessible")
            check()
            control.DoDefaultAction()
            self._fields.pop(hwnd, None)
            self._selections.pop(hwnd, None)
            return
        editor = _Editor(target)
        text, selection = editor.read()
        editing = getattr(self.desktop, "_editing", None)
        if editing:
            before, _ = editing
            if (target.native, text, selection) != (before.field, before.text, before.selection):
                raise ControlError(_FIELD_CHANGED)
        if point:
            if dest and not target.contains(dest):
                raise ControlError("В фоновом режиме можно выделить текст только внутри одного поля.")
            if dest:
                show_cursor(hwnd, dest, cancel, origin=point)
            if not text:
                start = end = 0
            elif target.native:
                start = end = _range_index(target.element, point, text)
                if kind == "double_click":
                    start, end = _word(text, start)
                elif dest:
                    end = _range_index(target.element, dest, text)
            elif kind == "click":
                start = end = len(text)
            else:
                raise ControlError(_UNSUPPORTED)
            replacement = None
        else:
            x, y, w, h = target.box
            left, top = max(x, area[0]), max(y, area[1])
            width = min(x+w, area[0]+area[2]) - left
            height = min(y+h, area[1]+area[3]) - top
            show_cursor(hwnd, (left + min(width // 2, 16), top + min(height // 2, 16)), cancel, keyboard=True)
            previous = self._selections.get(hwnd)
            if previous:
                fingerprint, start, end = previous
                if hash(text) != fingerprint or (selection and selection != tuple(sorted((start, end)))):
                    raise ControlError(_FIELD_CHANGED)
            else:
                start, end = selection or (len(text), len(text))
            start, end, replacement = _keystroke(action, text, start, end, editor.newline)

        def before_edit(expected_selection=selection):
            check()
            if editor.read() != (text, expected_selection):
                raise ControlError(_FIELD_CHANGED)
            guard()

        self._selections[hwnd] = editor.apply(text, start, end, replacement, before_edit, guard, cancel)
        self._fields[hwnd] = target.uid
        if dest:
            self.pointer = hwnd, dest

"""Read Windows accessibility data for one approved window. Never inject input here."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re

from .pc_commands import ControlError


@dataclass(frozen=True)
class Control:
    role: str
    name: str
    box: tuple[int, int, int, int]
    uid: tuple
    focused: bool = False
    value: str | None = None

    @property
    def centre(self):
        x, y, w, h = self.box
        return x + w // 2, y + h // 2


@lru_cache(maxsize=1)
def _automation():
    # pywebview already ships Python.NET. Load only the system assemblies and
    # defer starting the CLR until the user asks to inspect an eligible window.
    import clr
    from System.Runtime.InteropServices import RuntimeEnvironment

    wpf = Path(RuntimeEnvironment.GetRuntimeDirectory()) / "WPF"
    for assembly in ("WindowsBase", "UIAutomationTypes", "UIAutomationClient"):
        clr.AddReference(str(wpf / (assembly + ".dll")))
    import System.Windows.Automation as uia
    return uia


def _inside(rect, area):
    x, y, w, h = area
    return (not rect.IsEmpty and rect.Width > 0 and rect.Height > 0 and
            x <= rect.X and y <= rect.Y and rect.Right <= x + w and rect.Bottom <= y + h)


def selected_text(hwnd, area):
    """Only a visible selection inside the focused control of the approved HWND."""
    uia = _automation()
    return _selection(uia, uia.AutomationElement.FocusedElement, hwnd, area)


def _selection(uia, element, hwnd, area):
    path = []
    for _ in range(48):
        if element is None or element.Current.IsPassword or element.Current.IsOffscreen:
            return ""
        path.append(element)
        if element.Current.NativeWindowHandle == hwnd:
            break
        element = uia.TreeWalker.RawViewWalker.GetParent(element)
    else:
        return ""
    for element in path:
        if not element.GetCurrentPropertyValue(uia.AutomationElement.IsTextPatternAvailableProperty):
            continue
        pattern = element.GetCurrentPattern(uia.TextPattern.Pattern)
        ranges = pattern.GetSelection()
        if len(ranges) != 1:
            return ""
        rects = ranges[0].GetBoundingRectangles()
        if not len(rects) or not all(_inside(rect, area) for rect in rects):
            return ""
        return ranges[0].GetText(2000).strip()
    return ""


_MESSAGE_FIELD = re.compile(r"сообщени|написать|message|chat[-_ ]?(?:input|box|editor)|"
                            r"composer|compose[-_ ]?box|введите текст|write a reply|text[-_ ]?area", re.I)
_OTHER_FIELD = re.compile(r"поиск|найти|search|filter|фильтр|password|парол|address|адрес|логин", re.I)


def _read_value(uia, element):
    props = uia.AutomationElement
    if element.GetCurrentPropertyValue(props.IsValuePatternAvailableProperty):
        pattern = element.GetCurrentPattern(uia.ValuePattern.Pattern)
        if pattern.Current.IsReadOnly:
            return None
        return pattern.Current.Value[:1001]
    if element.GetCurrentPropertyValue(props.IsTextPatternAvailableProperty):
        pattern = element.GetCurrentPattern(uia.TextPattern.Pattern)
        # RichEdit exposes an implicit final paragraph through TextPattern.
        return pattern.DocumentRange.GetText(1003).removesuffix("\r\n").removesuffix("\r")
    return None


def conversation_controls(hwnd, area, cancel):
    """Read just the visible subtree of the approved window, without clipboard access.

    The return value contains plain Python data. No automation element is ever
    retained between calls or used as an alternative route to perform input.
    """
    uia = _automation()
    from System import Boolean, IntPtr
    prop = uia.AutomationElement
    root = prop.FromHandle(IntPtr(hwnd))
    if root is None or root.Current.NativeWindowHandle != hwnd:
        raise ControlError("Не удалось проверить окно мессенджера.")
    condition = uia.AndCondition(
        uia.PropertyCondition(prop.IsOffscreenProperty, Boolean(False)),
        uia.PropertyCondition(prop.IsPasswordProperty, Boolean(False)),
        uia.PropertyCondition(prop.IsEnabledProperty, Boolean(True)))
    cache = uia.CacheRequest()
    for item in (prop.ControlTypeProperty, prop.BoundingRectangleProperty, prop.NameProperty,
                 prop.HasKeyboardFocusProperty, prop.AutomationIdProperty, prop.HelpTextProperty,
                 prop.ClassNameProperty, prop.IsKeyboardFocusableProperty, prop.RuntimeIdProperty):
        cache.Add(item)
    cache.Push()
    try:
        items = root.FindAll(uia.TreeScope.Descendants, condition)
    finally:
        cache.Pop()
    if items.Count > 3000:
        raise ControlError("Слишком много элементов в окне. Откройте чат в отдельном окне.")
    controls = []
    for item in items:
        if cancel.is_set():
            raise InterruptedError
        info = item.Cached
        role = info.ControlType.ProgrammaticName.removeprefix("ControlType.")
        rect = info.BoundingRectangle
        if not _inside(rect, area):
            continue
        name = (info.Name or "").strip()
        value = None
        if role in {"Edit", "Document"}:
            hint = " ".join((name, info.HelpText or "", info.AutomationId or "", info.ClassName or ""))
            if (rect.Height > area[3] * .42 or rect.Width < 50 or not info.IsKeyboardFocusable
                    or _OTHER_FIELD.search(hint) or not _MESSAGE_FIELD.search(hint)):
                continue
            value = _read_value(uia, item)
            if value is None:
                continue
        elif not name or len(name) > 1200:
            continue
        box = tuple(round(v) for v in (rect.X, rect.Y, rect.Width, rect.Height))
        if min(box[2:]) < 2:
            continue
        uid = tuple(item.GetCachedPropertyValue(prop.RuntimeIdProperty))
        controls.append(Control(role, name, box, uid, info.HasKeyboardFocus, value))
    return controls


_INTERACTIVE_ROLES = (
    "Button", "Hyperlink", "TabItem", "MenuItem", "TreeItem",
    "ListItem", "Edit", "CheckBox", "RadioButton",
)


def _norm_label(text: str) -> str:
    return " ".join((text or "").casefold().replace("ё", "е").split())


def _visible_box(rect, area):
    ax, ay, aw, ah = area
    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    if right - left < 2 or bottom - top < 2:
        return None
    ix0, iy0 = max(left, ax), max(top, ay)
    ix1, iy1 = min(right, ax + aw), min(bottom, ay + ah)
    if ix1 - ix0 < 2 or iy1 - iy0 < 2:
        return None
    cx, cy = (ix0 + ix1) // 2, (iy0 + iy1) // 2
    if not (ax <= cx < ax + aw and ay <= cy < ay + ah):
        return None
    return int(cx), int(cy), (int(round(ix0)), int(round(iy0)), int(round(ix1 - ix0)), int(round(iy1 - iy0)))


def _unique_control(matches):
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    ordered = sorted(matches, key=lambda item: item[2][2] * item[2][3])
    distinct = []
    for item in ordered:
        cx, cy, (bx, by, bw, bh) = item
        if any((bx <= dcx < bx + bw and by <= dcy < by + bh)
               or (dx <= cx < dx + dw and dy <= cy < dy + dh)
               for dcx, dcy, (dx, dy, dw, dh) in distinct):
            continue
        distinct.append(item)
    return distinct[0] if len(distinct) == 1 else None


def find_control_by_label(hwnd, area, label, cancel):
    """Find one visible, enabled, non-password interactive UIA control matching label.

    Returns (center_x, center_y, (x, y, w, h)) in physical pixels, or None when
    not found, ambiguous, or UIA is transiently unavailable (allowing OCR fallback).
    """
    needle = _norm_label(label)
    if not needle:
        return None
    if cancel is not None and cancel.is_set():
        raise InterruptedError
    from .pc_independent import _automation, _client

    word_re = re.compile(rf"(?<!\w){re.escape(needle)}(?!\w)")
    try:
        with _client() as client:
            uia = _automation()
            root = client.ElementFromHandle(hwnd)
            if not root or root.CurrentNativeWindowHandle != hwnd:
                return None
            kinds = [
                client.CreatePropertyCondition(
                    uia.UIA_ControlTypePropertyId,
                    getattr(uia, f"UIA_{role}ControlTypeId"),
                )
                for role in _INTERACTIVE_ROLES
            ]
            cond = client.CreateAndCondition(
                client.CreatePropertyCondition(uia.UIA_IsOffscreenPropertyId, False),
                client.CreateAndCondition(
                    client.CreatePropertyCondition(uia.UIA_IsEnabledPropertyId, True),
                    client.CreateAndCondition(
                        client.CreatePropertyCondition(uia.UIA_IsPasswordPropertyId, False),
                        client.CreateOrConditionFromArray(kinds),
                    ),
                ),
            )
            cache = client.CreateCacheRequest()
            for prop_name in ("Name", "HelpText", "BoundingRectangle", "IsEnabled", "IsPassword", "IsOffscreen"):
                cache.AddProperty(getattr(uia, f"UIA_{prop_name}PropertyId"))
            items = root.FindAllBuildCache(uia.TreeScope_Descendants, cond, cache)
            if not items or items.Length > 4000:
                return None
            exact, whole, partial = [], [], []
            for idx in range(items.Length):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError
                el = items.GetElement(idx)
                if not el.CachedIsEnabled or el.CachedIsPassword or el.CachedIsOffscreen:
                    continue
                located = _visible_box(el.CachedBoundingRectangle, area)
                if located is None:
                    continue
                names = tuple(v for v in (_norm_label(el.CachedName), _norm_label(el.CachedHelpText)) if v)
                if not names:
                    continue
                if any(v == needle for v in names):
                    exact.append(located)
                elif any(word_re.search(v) for v in names):
                    whole.append(located)
                elif any(needle in v for v in names):
                    partial.append(located)
            if exact:
                return _unique_control(exact)
            if whole:
                return _unique_control(whole)
            if partial:
                return _unique_control(partial)
            return None
    except InterruptedError:
        raise
    except Exception:
        return None

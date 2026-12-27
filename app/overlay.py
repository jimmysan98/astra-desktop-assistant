"""Windows desktop overlay. All global actions are posted to a private message queue."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import json
import logging
import os
import sys
import threading
import time
from typing import Optional, Tuple

log = logging.getLogger("astra.overlay")
LYING_TO_SITTING = {"window_lie": "window", "taskbar_lie": "taskbar_sit"}
WINDOW_ANCHORS = ("window", "window_lie")
TASKBAR_REST = ("taskbar_sit", "taskbar_lie")
FOLLOW_FOCUS = (*WINDOW_ANCHORS, "auto")
REST_POSES = ("sitting", "lying")
ANCHORS = ("free", "taskbar", "walk", "auto", *WINDOW_ANCHORS, *TASKBAR_REST)
POSES = ("standing", "walking", *REST_POSES)
COLOR_KEY = (1, 2, 3)
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_NONE = 1
HOTKEY_ID = 0x4153
WM_REFRESH, WM_STOP, WM_HOTKEY = 0x8121, 0x8122, 0x0312
WM_TIMER = 0x0113
ALT_Z, ALT_SHIFT_Z = 0x4001, 0x4005
FOREGROUND, MOVESIZEEND, LOCATION = 3, 11, 0x800B
SWP_NOACTIVATE, SWP_NOSIZE, SWP_NOMOVE, SWP_ASYNCWINDOWPOS = 16, 1, 2, 0x4000
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOZORDER, SWP_FRAMECHANGED = 0x0004, 0x0020
MIN_WINDOW_HEADROOM = 108
WINDOWS = sys.platform == "win32"
_IGNORED_FOREGROUND_CLASSES = frozenset({
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "TaskListThumbnailWnd",
    "NotifyIconOverflowWindow",
    "MultitaskingViewFrame",
})
_IGNORED_COREWINDOW_EXES = frozenset({
    "textinputhost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "shellexperiencehost.exe",
})

Rect = Tuple[int, int, int, int]
SEAT_RATIO = 0.64
TASKBAR_SEAT_ZOOM = 2.5
# Contact lines also live in ui/avatar/avatar_motion.mjs. A prone figure
# occupies a wide, low rectangle inside the same transparent host window.
LYING_RATIO = 0.72
LYING_ASPECT = 1.65
WALK_HEIGHTS_PER_SECOND = 0.38
BAR_WIDTH, BAR_HEIGHT, BAR_EXPANDED = 548, 94, 318


def initial_pose(anchor: str) -> str:
    if anchor in ("walk", "auto"):
        return "walking"
    if anchor in LYING_TO_SITTING:
        return "lying"
    return "sitting" if anchor in ("window", "taskbar_sit") else "standing"


def _valid_window_rect(work: Rect, target: Optional[Rect]) -> bool:
    if not target or len(target) != 4:
        return False
    x0, y0, x1, y1 = work
    tx0, ty0, tx1, ty1 = target
    if tx1 <= tx0 or ty1 <= ty0:
        return False
    if ty0 > y1 or tx1 <= x0 or tx0 >= x1:
        return False
    return True


def dock_pose(work: Rect, target: Optional[Rect], anchor: str) -> str:
    """Rest only on a visible ledge with sufficient space for the character."""
    if anchor not in WINDOW_ANCHORS:
        return initial_pose(anchor)
    if (_valid_window_rect(work, target) and target[1] - work[1] >= MIN_WINDOW_HEADROOM
            and work[3] - target[1] >= 32):
        return initial_pose(anchor)
    return "standing"


def is_fullscreen_rect(window_rect: Optional[Rect], monitor_bounds: Rect) -> bool:
    """Return True when a foreground window completely covers the monitor bounds."""
    if not window_rect or len(window_rect) != 4:
        return False
    return (
        window_rect[0] <= monitor_bounds[0]
        and window_rect[1] <= monitor_bounds[1]
        and window_rect[2] >= monitor_bounds[2]
        and window_rect[3] >= monitor_bounds[3]
    )


def dock_rect(work: Rect, target: Optional[Rect], base: Tuple[int, int], anchor: str, feet: float,
              seated: float = SEAT_RATIO, *, bounds: Optional[Rect] = None,
              size_percent: int = 100) -> Rect:
    """Physical pixels. Leave a margin and never clip the face at the top of a monitor."""
    x0, y0, x1, y1 = work
    work_w = max(1, x1 - x0)
    work_h = max(1, y1 - y0)
    fit = min(1.0, work_w / max(1, base[0]), work_h / max(1, base[1]))
    width, height = (max(1, round(d * fit)) for d in base)
    right = x1 - 16
    pose = dock_pose(work, target, anchor)
    if pose in REST_POSES:
        if pose == "lying":
            seated = LYING_RATIO
            height = min(height, max(1, round(width / LYING_ASPECT)))
            width = min(width, max(1, round(height * LYING_ASPECT)))
        edge = y1 if anchor in TASKBAR_REST else target[1]
        bottom = bounds[3] if bounds else y1
        leg_room = bottom - edge
        if anchor == "taskbar_sit" and leg_room >= 32:
            # A 48 px bar used to cap the entire viewport at 133 px.
            # Enlarge the figure, then lift the seat instead of clipping feet.
            leg_room *= TASKBAR_SEAT_ZOOM * size_percent / 100
        if bottom - edge < 32:
            # Vertical or auto-hidden taskbar. Keep the entire figure visible.
            edge = bottom - round(height * (1.0 - seated))
            leg_room = bottom - edge
        scale = min(1.0, (edge - y0) / max(1, seated * height),
                    leg_room / max(1, (1.0 - seated) * height))
        if anchor in WINDOW_ANCHORS:
            start, end = max(x0, target[0]), min(x1, target[2])
            span = end - start
            if pose == "lying":
                # Keep the elbows over the window and spare the caption buttons.
                scale = min(scale, max(96, span - min(128, span // 4)) / width)
        width = max(1, round(width * scale))
        height = max(1, round(height * scale))
        if anchor == "window_lie":
            right = start + min(24, max(0, (span - width) // 4)) + width
        elif anchor == "window":
            # Keep the pelvis over the visible part of the title bar, clear
            # of the caption buttons, including windows straddling monitors.
            inset = max(width // 2 + 8, min(150, round(.23 * span)))
            centre = max(start + span // 2, end - inset)
            right = centre + width // 2
        top = min(bottom - height, edge - round(height * seated))
    else:
        top = y1 - round(height * min(1.0, max(0.4, float(feet))))
    left = max(x0, min(right - width, x1 - width))
    return left, max(y0, top), width, height


def taskbar_lift(figure: Rect, work: Rect, bounds: Rect, seat: Optional[str]) -> float:
    """Distance from the seat to the taskbar in fractions of the scene height."""
    if seat != "taskbar_sit" or bounds[3] - work[3] < 32:
        return 0.0
    _, top, _, height = figure
    return max(0.0, (work[3] - top - round(height * SEAT_RATIO)) / height)


def seat_viewport(figure: Rect, base: Tuple[int, int], bounds: Rect):
    """Place a resting figure inside a stable native WebView2 surface.

    Rapidly shrinking and growing a layered WebView2 swaps its compositor
    buffers, which can drop the GPU context. Resize only the inner scene.
    Normalized offsets also work when CSS and monitor pixels differ.
    """
    x, y, w, h = figure
    bounds_w = max(1, bounds[2] - bounds[0])
    bounds_h = max(1, bounds[3] - bounds[1])
    width = min(bounds_w, max(w, min(base[0], bounds_w)))
    height = min(bounds_h, max(h, min(base[1], bounds_h)))
    left = max(bounds[0], min(x - (width - w) // 2, bounds[2] - width))
    top = max(bounds[1], min(y, bounds[3] - height))
    return (left, top, width, height), ((x-left)/width, (y-top)/height, w/width, h/height)


def control_viewport(figure: Rect, base: Tuple[int, int], bounds: Rect, headroom: int,
                     min_width: int = 0, caption_space: int = 0):
    """Extend the transparent host above the figure, keeping the actual seat and feet fixed."""
    x, y, w, h = figure
    bounds_w = max(1, bounds[2] - bounds[0])
    bounds_h = max(1, bounds[3] - bounds[1])
    target_w = min(bounds_w, max(base[0], round(headroom * 4.6), min_width))
    # Give speech room in the transparent host without moving the figure,
    # changing the draggable bounds or resizing the WebView on every clause.
    headroom += caption_space
    target_h = min(bounds_h, base[1] + headroom)
    host, _ = seat_viewport((x, y - headroom, w, h + headroom), (target_w, target_h), bounds)
    left, top, width, height = host
    fx = max(0.0, min(1.0, (x - left) / width))
    fy = max(0.0, min(1.0, (y - top) / height))
    fw = max(0.0, min(1.0 - fx, w / width))
    fh = max(0.0, min(1.0 - fy, h / height))
    return host, (fx, fy, fw, fh)


def panel_height(work, scale, expanded, extra=0):
    space = work[3] - work[1]
    base = BAR_EXPANDED if expanded else (BAR_HEIGHT + max(0, min(88, int(extra))))
    height = round(base * scale)
    if expanded or extra > 0:
        # Even on a short, high-DPI display leave a visible part of the
        # avatar. The panel scrolls vertically where it cannot fit in full.
        height = min(height, max(round(205 * scale), space - round(118 * scale)))
    return min(height, max(1, space - 2 * round(6 * scale)))


def panel_headroom(work, scale, expanded, extra=0):
    return min(panel_height(work, scale, expanded, extra=extra) + round(12 * scale), max(1, work[3] - work[1] - 1))


def command_bar_rect(host, viewport, work, scale, anchor=None, expanded=False, extra=0):
    """Place a focusable companion window immediately above the rendered head.

    Both WebViews share physical desktop coordinates. The avatar reports only
    a relative point so neither a DPI change nor a negative monitor origin
    can move an interactive control off the screen.
    """
    left, top, right, bottom = work
    margin = round(6 * scale)
    width = min(round(BAR_WIDTH * scale), max(1, right - left - 2 * margin))
    height = panel_height(work, scale, expanded, extra=extra)
    x, y, w, h = host
    cx, above = anchor or (viewport[0] + viewport[2] * .5, viewport[1])
    px = round(x + cx * w - width * .5)
    py = round(y + above * h) - height
    if expanded:
        # A point reported by the previous WebView size may be in flight.
        py = min(py, round(y + viewport[1] * h) - height)
    return (max(left + margin, min(right - margin - width, px)),
            max(top + margin, min(bottom - margin - height, py)), width, height)


def clear_pointer_path(host, panel, bounds, points):
    """Move the two Astra surfaces together, without changing a saved position."""
    left = min(host[0], panel[0])
    top = min(host[1], panel[1])
    right = max(host[0] + host[2], panel[0] + panel[2])
    bottom = max(host[1] + host[3], panel[1] + panel[3])
    x, y = zip(*points)
    gap = 16
    for dx, dy in ((bounds[0] - left, 0), (bounds[2] - right, 0),
                   (0, bounds[1] - top), (0, bounds[3] - bottom)):
        if (right + dx <= min(x) - gap or left + dx > max(x) + gap or
                bottom + dy <= min(y) - gap or top + dy > max(y) + gap):
            return tuple((l + dx, t + dy, w, h) for l, t, w, h in (host, panel))
    # The input guard still rejects any covered point on a small monitor.
    return host, panel


class DesktopMotion:
    """Physical movement on one monitor. Time stops while the overlay is hidden."""

    def __init__(self):
        self.progress = 0.88
        self.direction = -1
        self.elapsed = 0.0
        self.last = None
        self.anchor = None
        self.seat = None

    def step(self, now, anchor, visible, work, bounds, target, base, feet, *, size_percent=100):
        if anchor != self.anchor:
            self.anchor, self.last, self.elapsed = anchor, None, 0.0
        dt = max(0, min(0.5, now - self.last)) if visible and self.last is not None else 0
        self.last = now if visible else None
        self.elapsed += dt
        mode = anchor
        if mode == "auto":
            # Pause at a suitable window or at the taskbar between walks.
            if self.elapsed % 21 < 13:
                mode = "walk"
            else:
                mode = "window" if dock_pose(work, target, "window") == "sitting" else "taskbar_sit"
        # A maximised window has no top ledge. Rest at the taskbar
        # until a window has enough headroom again. Preserve the user's mode.
        if mode in WINDOW_ANCHORS and dock_pose(work, target, mode) == "standing" and bounds[3] - work[3] >= 32:
            mode = "taskbar_lie" if mode == "window_lie" else "taskbar_sit"
        pose = dock_pose(work, target, mode)
        self.seat = mode if pose in REST_POSES else None
        left, top, width, height = dock_rect(work, target, base, mode, feet, bounds=bounds,
                                            size_percent=size_percent)
        if mode == "walk":
            margin = min(12, max(0, (work[2] - work[0] - width) // 2))
            span = work[2] - work[0] - width - 2 * margin
            if span > 0:
                delta = min(dt, 0.1) * height * WALK_HEIGHTS_PER_SECOND / span
                phase = self.progress if self.direction == 1 else 2 - self.progress
                phase = (phase + delta) % 2
                self.progress = 1 - abs(1 - phase)
                self.direction = 1 if phase < 1 else -1
                left = work[0] + margin + round(span * self.progress)
            if not visible or span <= 0:
                pose = "standing"
        elif mode in TASKBAR_REST:
            # Preserve the previous screen position when the character rests.
            left = work[0] + round(self.progress * (work[2] - work[0] - width))
        interval = 33 if pose == "walking" else 250 if anchor == "auto" else 0
        return (left, top, width, height), pose, interval if visible else 0


class MonitorInfo(ct.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("monitor", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


def _rect(r) -> Rect:
    return r.left, r.top, r.right, r.bottom


def _monitor_dpi(monitor, hwnd):
    """The destination monitor is authoritative during an asynchronous move."""
    if WINDOWS and _get_monitor_dpi and isinstance(monitor, int) and monitor:
        x, y = wt.UINT(), wt.UINT()
        if _get_monitor_dpi(monitor, 0, ct.byref(x), ct.byref(y)) == 0 and x.value:
            return x.value
    fallback = getattr(user, "GetDpiForWindow", None)
    return (fallback(wt.HWND(hwnd)) or 96) if fallback else 96


HWND_TOPMOST = wt.HWND(-1) if WINDOWS else None


def _configure_win32_apis(user_dll, kernel_dll) -> None:
    """Bind explicit 64-bit-safe ctypes argtypes/restype on user32 and kernel32."""
    wparam_t = ct.c_size_t
    lparam_t = ct.c_ssize_t
    lresult_t = ct.c_ssize_t

    user_dll.GetForegroundWindow.argtypes = ()
    user_dll.GetForegroundWindow.restype = wt.HWND
    user_dll.GetCursorPos.argtypes = (ct.POINTER(wt.POINT),)
    user_dll.GetCursorPos.restype = wt.BOOL
    user_dll.MonitorFromPoint.argtypes = (wt.POINT, wt.DWORD)
    user_dll.MonitorFromPoint.restype = wt.HANDLE

    user_dll.MonitorFromWindow.argtypes = (wt.HWND, wt.DWORD)
    user_dll.MonitorFromWindow.restype = wt.HANDLE

    user_dll.GetMonitorInfoW.argtypes = (wt.HANDLE, ct.POINTER(MonitorInfo))
    user_dll.GetMonitorInfoW.restype = wt.BOOL

    user_dll.GetWindowRect.argtypes = (wt.HWND, ct.POINTER(wt.RECT))
    user_dll.GetWindowRect.restype = wt.BOOL

    user_dll.GetWindowThreadProcessId.argtypes = (wt.HWND, ct.POINTER(wt.DWORD))
    user_dll.GetWindowThreadProcessId.restype = wt.DWORD

    user_dll.SetWindowPos.argtypes = (wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT)
    user_dll.SetWindowPos.restype = wt.BOOL

    user_dll.GetClassNameW.argtypes = (wt.HWND, wt.LPWSTR, ct.c_int)
    user_dll.GetClassNameW.restype = ct.c_int

    user_dll.ShowWindowAsync.argtypes = (wt.HWND, ct.c_int)
    user_dll.ShowWindowAsync.restype = wt.BOOL

    user_dll.IsIconic.argtypes = (wt.HWND,)
    user_dll.IsIconic.restype = wt.BOOL

    user_dll.IsWindow.argtypes = (wt.HWND,)
    user_dll.IsWindow.restype = wt.BOOL

    user_dll.IsWindowVisible.argtypes = (wt.HWND,)
    user_dll.IsWindowVisible.restype = wt.BOOL

    user_dll.SetWinEventHook.argtypes = (wt.DWORD, wt.DWORD, wt.HANDLE, _WinEvent, wt.DWORD, wt.DWORD, wt.DWORD)
    user_dll.SetWinEventHook.restype = wt.HANDLE

    user_dll.UnhookWinEvent.argtypes = (wt.HANDLE,)
    user_dll.UnhookWinEvent.restype = wt.BOOL

    user_dll.RegisterHotKey.argtypes = (wt.HWND, ct.c_int, wt.UINT, wt.UINT)
    user_dll.RegisterHotKey.restype = wt.BOOL

    user_dll.UnregisterHotKey.argtypes = (wt.HWND, ct.c_int)
    user_dll.UnregisterHotKey.restype = wt.BOOL

    user_dll.PostThreadMessageW.argtypes = (wt.DWORD, wt.UINT, wparam_t, lparam_t)
    user_dll.PostThreadMessageW.restype = wt.BOOL

    user_dll.PeekMessageW.argtypes = (ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
    user_dll.PeekMessageW.restype = wt.BOOL

    user_dll.GetMessageW.argtypes = (ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
    user_dll.GetMessageW.restype = ct.c_int

    user_dll.SetTimer.argtypes = (wt.HWND, wparam_t, wt.UINT, ct.c_void_p)
    user_dll.SetTimer.restype = wparam_t
    user_dll.KillTimer.argtypes = (wt.HWND, wparam_t)
    user_dll.KillTimer.restype = wt.BOOL

    user_dll.TranslateMessage.argtypes = (ct.POINTER(wt.MSG),)
    user_dll.TranslateMessage.restype = wt.BOOL

    user_dll.DispatchMessageW.argtypes = (ct.POINTER(wt.MSG),)
    user_dll.DispatchMessageW.restype = lresult_t

    get_long = getattr(user_dll, "GetWindowLongPtrW", user_dll.GetWindowLongW)
    get_long.argtypes = (wt.HWND, ct.c_int)
    get_long.restype = ct.c_ssize_t

    set_long = getattr(user_dll, "SetWindowLongPtrW", user_dll.SetWindowLongW)
    set_long.argtypes = (wt.HWND, ct.c_int, ct.c_ssize_t)
    set_long.restype = ct.c_ssize_t

    kernel_dll.GetCurrentThreadId.argtypes = ()
    kernel_dll.GetCurrentThreadId.restype = wt.DWORD


if WINDOWS:
    user = ct.WinDLL("user32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    dwm = ct.WinDLL("dwmapi")
    try:
        _get_monitor_dpi = ct.WinDLL("shcore").GetDpiForMonitor
        _get_monitor_dpi.argtypes = (wt.HANDLE, ct.c_int, ct.POINTER(wt.UINT), ct.POINTER(wt.UINT))
        _get_monitor_dpi.restype = ct.c_long
    except (OSError, AttributeError):
        _get_monitor_dpi = None
    dwm.DwmGetWindowAttribute.argtypes = (wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD)
    dwm.DwmGetWindowAttribute.restype = ct.c_long
    dwm.DwmSetWindowAttribute.argtypes = (wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD)
    dwm.DwmSetWindowAttribute.restype = ct.c_long
    _WinEvent = ct.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)
    _configure_win32_apis(user, kernel)
else:
    user = None
    dwm = None
    kernel = None
    _WinEvent = None


def _hide_from_taskbar(form) -> None:
    """Hide a WinForms window from the taskbar without setting ShowInTaskbar=False (which recreates HWND and aborts WebView2)."""
    if not user:
        return
    handle = getattr(form, "Handle", None)
    if handle is None:
        return
    try:
        hwnd = int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)
    except Exception:
        return
    if not hwnd:
        return
    get_long = getattr(user, "GetWindowLongPtrW", user.GetWindowLongW)
    set_long = getattr(user, "SetWindowLongPtrW", user.SetWindowLongW)
    ex_style = get_long(hwnd, GWL_EXSTYLE)
    new_style = (ex_style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW
    if new_style != ex_style:
        set_long(hwnd, GWL_EXSTYLE, new_style)
        user.SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )


def configure_webview_composition() -> None:
    """Let the WinForms colour key see WebView2 pixels, including WebGL."""
    if not WINDOWS:
        return
    name = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
    option = "--disable-direct-composition"
    current = os.environ.get(name, "")
    if option not in current.split():
        os.environ[name] = f"{current} {option}".strip()


def _disable_backdrop(form) -> None:
    # pywebview requests the system Mica backdrop on dark Windows themes.
    # It is opaque even where Win32 passes mouse events through the colour key.
    handle = getattr(form, "Handle", None)
    if dwm is None or handle is None:
        return
    hwnd = int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)
    if not hwnd:
        return
    value = ct.c_int(DWMSBT_NONE)
    result = dwm.DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, ct.byref(value), ct.sizeof(value))
    if result != 0 or not hasattr(form, "on_system_theme_changed"):
        return  # Older Windows versions do not support the backdrop attribute.
    try:
        # This overlay is frameless. The pywebview title-bar handler would
        # put the opaque system backdrop back on the next theme change.
        from Microsoft.Win32 import SystemEvents
        SystemEvents.UserPreferenceChanged -= form.on_system_theme_changed
    except (ImportError, AttributeError, TypeError, ValueError):
        log.debug("No WinForms title-bar theme handler to remove", exc_info=True)


def prepare_form(window):
    """Called on the WinForms UI thread before the first Show, not from JS."""
    if not WINDOWS:
        return
    form = getattr(window, "native", None)
    if form is None:
        return
    from System.Drawing import Color, Size
    key = Color.FromArgb(*COLOR_KEY)
    try:
        from System.Windows.Forms import FormBorderStyle
        border_none = getattr(FormBorderStyle, "None", None)
        if border_none is not None and getattr(form, "FormBorderStyle", None) != border_none:
            form.FormBorderStyle = border_none
    except Exception:
        pass
    form.TopMost = True
    form.MinimumSize = Size(48, 64)
    form.BackColor = key
    form.TransparencyKey = key
    _hide_from_taskbar(form)
    _disable_backdrop(form)
    webview_ctrl = getattr(getattr(form, "browser", None), "webview", None)
    if webview_ctrl is None:
        webview_ctrl = getattr(form, "webview", None)
    if webview_ctrl is not None:
        webview_ctrl.DefaultBackgroundColor = key
        webview_ctrl.BackColor = key
    # Transparent WebGL, SVG and other page content is composited on the same
    # key as the native parent. Win32 passes hit tests through those pixels.


class DesktopOverlay:
    def __init__(self, manager):
        self.manager = manager
        self.hwnd = None
        self.tid = None
        self.thread = None
        self.hotkey = ""
        self.anchor = "free"
        self.pose = "standing"
        self.feet = 0.97
        self.scale = 100
        self.motion = DesktopMotion()
        self.viewport = None
        self.seat_lift = 0.0
        self._timer = self._interval = 0
        self._free_origin = None
        self._figure_origin = None
        self._drag = None
        self._held = False
        self._bar_anchor = None
        self._bar_height = BAR_HEIGHT
        self._base_dpi = None
        self._bar_applied = None
        self._bar_shown = True
        self._avoid = ()
        self._desired = True
        self._shown = True
        self._full = False
        self._scheduled = False
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._ready = threading.Event()
        self._base = (420, 600)
        self._applied = None
        self._last_emitted = None
        # Only the identity of the last external foreground window. No
        # titles, screenshots, input events or foreground history.
        self.last_external = None
        self._external_process = None

    def _is_cloaked(self, hwnd) -> bool:
        if not WINDOWS or dwm is None or not hwnd:
            return False
        value = wt.DWORD()
        # DWMWA_CLOAKED = 14
        return dwm.DwmGetWindowAttribute(hwnd, 14, ct.byref(value), ct.sizeof(value)) == 0 and bool(value.value)

    @staticmethod
    def _process_name(pid: int) -> str:
        try:
            import psutil
            return psutil.Process(pid).name().casefold()
        except Exception:
            return ""

    def remember_foreground(self, hwnd=None):
        if not WINDOWS or user is None:
            return
        hwnd = hwnd or user.GetForegroundWindow()
        if not hwnd:
            return
        if not user.IsWindow(hwnd) or not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
            return
        pid = wt.DWORD()
        tid = user.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        if not tid or not pid.value or pid.value == os.getpid():
            return
        if self._is_cloaked(hwnd):
            return
        get_long = getattr(user, "GetWindowLongPtrW", None) or user.GetWindowLongW
        ex_style = get_long(hwnd, GWL_EXSTYLE)
        if ex_style & WS_EX_TOOLWINDOW:
            return
        if (ex_style & WS_EX_TRANSPARENT) and (ex_style & WS_EX_NOACTIVATE):
            return
        rect = wt.RECT()
        if user.GetWindowRect(hwnd, ct.byref(rect)):
            if rect.right <= rect.left or rect.bottom <= rect.top:
                return
        cls_buf = ct.create_unicode_buffer(128)
        user.GetClassNameW(hwnd, cls_buf, len(cls_buf))
        cls_name = cls_buf.value
        if cls_name in _IGNORED_FOREGROUND_CLASSES:
            return
        if cls_name == "Windows.UI.Core.CoreWindow":
            if self._process_name(pid.value) in _IGNORED_COREWINDOW_EXES:
                return
        target = (hwnd, tid, pid.value)
        if target != self.last_external or getattr(self, "_external_process", None) is None:
            import psutil
            try:
                self._external_process = (target, psutil.Process(pid.value).create_time())
            except (OSError, psutil.Error):
                self._external_process = None
            self.last_external = target

    @property
    def external_identity(self):
        target = self.last_external
        captured = self._external_process
        if captured and captured[0] == target:
            return (*target, captured[1])
        return None

    def start(self, window):
        if not WINDOWS or self.thread or getattr(window, "hidden", False):
            return
        from .window_manager import Win32Utils
        self.hwnd = Win32Utils.get_hwnd(window)
        if not self.hwnd:
            return
        rect = wt.RECT()
        if user.GetWindowRect(self.hwnd, ct.byref(rect)):
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w > 0 and h > 0:
                self._base = (w, h)
                self._base_dpi = _monitor_dpi(user.MonitorFromWindow(self.hwnd, 2), self.hwnd)
                self._free_origin = (rect.left, rect.top)
        self._stopping.clear()
        self._ready.clear()
        self.thread = threading.Thread(target=self._listen, daemon=True, name="Astra overlay")
        self.thread.start()
        self._ready.wait(1.0)
        Win32Utils.set_click_through(window, self.manager.click_through_enabled)

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive() and not self._stopping.is_set())

    def get_state(self) -> dict:
        bar = getattr(self.manager, "command_bar", None)
        with self._lock:
            return {
                "anchor": self.anchor,
                "pose": self.pose,
                "seat": self.motion.seat if self.pose in REST_POSES else None,
                "viewport": self.viewport,
                "seat_lift": self.seat_lift,
                "direction": self.motion.direction,
                "scale": self.scale,
                "hotkey": self.hotkey or "Alt+Z",
                "hotkey_active": bool(self.hotkey),
                "visible": self._desired,
                "fullscreen": self._full,
                "running": self.running,
                "command_bar": bar is not None,
                "bar_visible": bool(bar and bar._visible),
                "bar_height": self._bar_height,
            }

    def position_bar(self, x, y):
        with self._lock:
            self._bar_anchor = (x, y)
        self._schedule()

    def make_room(self, points, cancel):
        """Only move our own visible obstruction. Never move or hide the target app."""
        if not points:
            with self._lock:
                if not self._avoid:
                    return
                self._avoid = ()
            self._schedule()
            return
        if not self.running:
            return
        import win32gui
        surfaces = {self.hwnd, self.manager.command_bar._hwnd}

        def covered():
            for point in points:
                hit = win32gui.WindowFromPoint(point)
                if hit and win32gui.GetAncestor(hit, 2) in surfaces:
                    return True
            return False

        if not covered():
            return
        with self._lock:
            self._avoid = points
        self._schedule()
        deadline = time.monotonic() + .35
        while covered() and time.monotonic() < deadline:
            if cancel.wait(.01):
                raise InterruptedError

    def _emit_ui_state(self) -> None:
        payload = self.get_state()
        snapshot = tuple(payload.values())
        if snapshot == self._last_emitted:
            return
        self._last_emitted = snapshot
        script = f"window.dispatchEvent(new CustomEvent('astra-overlay', {{ detail: {json.dumps(payload)} }}));"
        for win in (getattr(self.manager, "avatar_win", None), getattr(self.manager, "dashboard_win", None)):
            if win is not None and hasattr(win, "evaluate_js"):
                try:
                    # WebViews obtain a fresh snapshot when their bridge starts.
                    # Never block the positioning thread on an unready sibling.
                    ready = getattr(getattr(win, "events", None), "_pywebviewready", None)
                    if ready is not None and not ready.is_set():
                        continue
                    win.evaluate_js(script)
                except Exception:
                    pass

    def _schedule(self) -> bool:
        with self._lock:
            tid = self.tid
            if not tid or self._scheduled:
                return False
            self._scheduled = True
        if not user or not user.PostThreadMessageW(tid, WM_REFRESH, 0, 0):
            with self._lock:
                self._scheduled = False
            return False
        return True

    def restore(self, anchor, scale):
        """Load saved preferences before creating the Win32 thread or calling JavaScript."""
        with self._lock:
            self.anchor = anchor
            self.scale = scale
            self.pose = initial_pose(anchor)

    def set_scale(self, scale):
        with self._lock:
            # Preserve the user's preferred free origin across temporary edge/DPI clamps.
            if self.anchor == "free" and self._free_origin is None and self._figure_origin:
                self._free_origin = self._figure_origin
            self.scale = scale
            self._bar_anchor = None
            self._applied = None
        self._schedule()
        self._emit_ui_state()

    def hold(self, active):
        with self._lock:
            self._held = bool(active)
        self._schedule()

    def move_to_cursor(self, x, y):
        if not self.running or not user:
            return False
        cursor = wt.POINT()
        if not user.GetCursorPos(ct.byref(cursor)):
            return False
        with self._lock:
            self.anchor, self.pose = "free", "standing"
            self._drag = (cursor.x, cursor.y, x, y)
            self._free_origin = (cursor.x - round(x * self._base[0] * self.scale / 100),
                                 cursor.y - round(y * self._base[1] * self.scale / 100))
            self._applied = None
        self._schedule()
        return True

    def place(self, anchor: str, feet: Optional[float] = None) -> dict:
        if anchor not in ANCHORS:
            raise ValueError("Неизвестная позиция")
        with self._lock:
            if self.anchor == "free" and anchor != "free" and self._free_origin is None and self._figure_origin:
                self._free_origin = self._figure_origin
            self.anchor = anchor
            self._drag = None
            self._bar_anchor = None
            if feet is not None and isinstance(feet, (int, float)) and 0.3 <= feet <= 1.0:
                self.feet = float(feet)
            self.pose = initial_pose(anchor)
            self._applied = None
            self.viewport = None
            self.seat_lift = 0.0
            self.motion.seat = None
        self._schedule()
        self._emit_ui_state()
        return self.get_state()

    def show(self, enabled: bool) -> None:
        with self._lock:
            self._desired = bool(enabled)
        self.manager._avatar_visible = bool(enabled)
        self._schedule()
        self._emit_ui_state()

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            tid = self.tid
        if tid and self.thread and self.thread.is_alive() and user:
            user.PostThreadMessageW(tid, WM_STOP, 0, 0)
            if self.thread is not threading.current_thread():
                self.thread.join(timeout=1.0)

    def _set_interval(self, interval):
        if self._interval == interval:
            return
        if self._timer:
            user.KillTimer(None, self._timer)
        self._timer = user.SetTimer(None, 0, interval, None) if interval else 0
        self._interval = interval if self._timer else 0

    def _update(self) -> None:
        bar = getattr(self.manager, "command_bar", None)
        bar_hwnd = bar._hwnd if bar else None
        with self._lock:
            anchor = self.anchor
            feet = self.feet
            desired = self._desired
            avoid = self._avoid
            held = self._held or avoid or (bar and (bar._held or bar._expanded))
            expanded = bool(bar and bar._visible and bar._expanded)
            extra = 0 if expanded else (getattr(bar, "_extra_height", 0) if bar and bar._visible else 0)
            bar_anchor = self._bar_anchor
            size_percent = self.scale
            base = tuple(round(d * size_percent / 100) for d in self._base)
            drag = self._drag
            origin = self._free_origin
        target = user.GetForegroundWindow()
        if bar_hwnd and target == bar_hwnd:
            # Clicking in the composer must not make the character sit on
            # its own panel and move it away from the pointer.
            target = self.last_external[0] if self.last_external else None
        useful = bool(target and target != self.hwnd and not user.IsIconic(target))
        window_rect = None
        if useful:
            name = ct.create_unicode_buffer(100)
            user.GetClassNameW(target, name, len(name))
            useful = name.value not in _IGNORED_FOREGROUND_CLASSES
        if useful:
            rect = wt.RECT()
            # Exclude the invisible resize border from a window's seating edge.
            if ((WINDOWS and dwm.DwmGetWindowAttribute(target, 9, ct.byref(rect), ct.sizeof(rect)) == 0)
                    or user.GetWindowRect(target, ct.byref(rect))):
                window_rect = _rect(rect)
        monitor = user.MonitorFromWindow(target if useful and anchor in FOLLOW_FOCUS else self.hwnd, 2)
        if anchor == "free" and origin:
            # SetWindowPos is asynchronous and MonitorFromWindow may still
            # report the old monitor for several successive refreshes.
            centre = (origin[0] + 1, origin[1] + 1)
            monitor = user.MonitorFromPoint(wt.POINT(*(drag[:2] if drag else centre)), 2)
        info = MonitorInfo()
        info.cbSize = ct.sizeof(info)
        if not user.GetMonitorInfoW(monitor, ct.byref(info)):
            return
        bounds = _rect(info.monitor)
        work = available = _rect(info.work)
        dpi = _monitor_dpi(monitor, self.hwnd)
        scale = dpi / 96
        if self._base_dpi and dpi != self._base_dpi:
            base = tuple(round(d * dpi / self._base_dpi) for d in base)
        headroom = (panel_headroom(work, scale, expanded, extra=extra) if bar
                    else min(round(56 * scale), (work[3] - work[1]) // 3))
        work = (work[0], work[1] + headroom, work[2], work[3])
        # A maximized app can cover the monitor when the taskbar auto-hides.
        # In the compact shell this would hide *both* the avatar and the only
        # command surface on startup. Let the user control them with Alt+Z.
        full = bar is None and is_fullscreen_rect(window_rect, bounds)
        show = desired and not full
        where, next_pose, interval = self.motion.step(
            time.monotonic(), anchor, show and not held, work, bounds, window_rect, base, feet,
            size_percent=size_percent)
        lift = taskbar_lift(where, work, bounds, self.motion.seat)
        if anchor == "free" and origin is not None:
            x, y = origin
            width, height = where[2:]
            if drag:
                # The new monitor may be shorter than the requested figure.
                x = drag[0] - round(drag[2] * width)
                y = drag[1] - round(drag[3] * height)
            where = (max(work[0], min(x, work[2] - width)),
                     max(work[1], min(y, work[3] - height)), width, height)
        elif next_pose not in REST_POSES:
            x, y, width, height = where
            where = (x, min(y, bounds[3] - height), width, height)
        figure_origin = where[:2]
        where, viewport = control_viewport(where, base, bounds, headroom, min_width=round(248 * scale),
                                           caption_space=round(96 * scale))
        self._set_interval(interval)
        with self._lock:
            if self._drag is not drag or self.anchor != anchor or self.scale != size_percent:
                return
            if drag:
                self._free_origin = figure_origin
                self._drag = None
            self._full = full
            self._bar_height = round(panel_height(available, scale, expanded, extra=extra) / scale)
            self.pose = next_pose
            self.viewport = viewport
            self._figure_origin = figure_origin
            self.seat_lift = lift
        if self._shown != show:
            user.ShowWindowAsync(self.hwnd, 4 if show else 0)  # SW_SHOWNOACTIVATE / SW_HIDE
            self._shown = show
        flags = SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
        if bar_hwnd:
            panel = command_bar_rect(where, viewport, available, scale, bar_anchor, expanded, extra=extra)
            if avoid:
                where, panel = clear_pointer_path(where, panel, available, avoid)
        if self._applied != where:
            self._applied = where
            user.SetWindowPos(self.hwnd, HWND_TOPMOST, *where, flags)
        if bar_hwnd:
            if panel != self._bar_applied:
                self._bar_applied = panel
                user.SetWindowPos(bar_hwnd, HWND_TOPMOST, *panel, flags)
            show_bar = bool(show and bar._visible)
            if self._bar_shown != show_bar:
                user.ShowWindowAsync(bar_hwnd, 4 if show_bar else 0)
                self._bar_shown = show_bar
        self._emit_ui_state()

    def _register_hotkey(self) -> str:
        for modifiers, label in ((ALT_Z, "Alt+Z"), (ALT_SHIFT_Z, "Alt+Shift+Z")):
            if user.RegisterHotKey(None, HOTKEY_ID, modifiers, ord("Z")):
                return label
        return ""

    def _listen(self) -> None:
        msg = wt.MSG()
        user.PeekMessageW(ct.byref(msg), None, 0, 0, 0)
        tid = kernel.GetCurrentThreadId()
        with self._lock:
            self.tid = tid
        hooks = []
        follow_hook = None
        follow_window = None
        registered_hotkey = ""

        @_WinEvent
        def notify(_, event, hwnd, obj, child, thread, when):
            if event == FOREGROUND:
                self.remember_foreground(hwnd)
            if hwnd != self.hwnd and (event != LOCATION or (hwnd == follow_window and obj == 0 and child == 0)):
                self._schedule()

        try:
            registered_hotkey = self._register_hotkey()
            with self._lock:
                self.hotkey = registered_hotkey
            for event in (FOREGROUND, MOVESIZEEND):
                hook = user.SetWinEventHook(event, event, None, notify, 0, 0, 0)
                if hook:
                    hooks.append(hook)
            self.remember_foreground()
            self._ready.set()
            self._schedule()
            self._emit_ui_state()
            while not self._stopping.is_set() and user.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_STOP:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    with self._lock:
                        next_visible = not self._desired
                    self.show(next_visible)
                elif msg.message == WM_TIMER and msg.wParam == self._timer:
                    self._update()
                elif msg.message == WM_REFRESH:
                    with self._lock:
                        self._scheduled = False
                        current_anchor = self.anchor
                    self._update()
                    current = user.GetForegroundWindow() if current_anchor in FOLLOW_FOCUS else None
                    if current != follow_window:
                        if follow_hook:
                            user.UnhookWinEvent(follow_hook)
                            follow_hook = None
                        follow_window = current
                        if current and current != self.hwnd:
                            fg_tid = user.GetWindowThreadProcessId(current, None)
                            if fg_tid:
                                follow_hook = user.SetWinEventHook(LOCATION, LOCATION, None, notify, 0, fg_tid, 0)
                else:
                    user.TranslateMessage(ct.byref(msg))
                    user.DispatchMessageW(ct.byref(msg))
        except Exception:
            log.exception("Overlay events stopped")
        finally:
            self._set_interval(0)
            for hook in (*hooks, follow_hook):
                if hook:
                    user.UnhookWinEvent(hook)
            if registered_hotkey:
                user.UnregisterHotKey(None, HOTKEY_ID)
            with self._lock:
                self.hotkey = ""
                self.tid = None
                self._scheduled = False
            self._ready.set()

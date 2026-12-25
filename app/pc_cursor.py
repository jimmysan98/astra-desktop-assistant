"""Transient click-through pointer for the assistant. Never move a Windows cursor."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import math
import os
from pathlib import Path
import threading

from .pc_commands import ControlError


def _font_path():
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return next((fonts / name for name in ("seguisb.ttf", "segoeui.ttf", "arial.ttf")
                 if (fonts / name).is_file()), None)


def _window_dpi(hwnd):
    try:
        user32 = ct.windll.user32
        dpi_for_window = user32.GetDpiForWindow
        dpi_for_window.argtypes = [wt.HWND]
        if hwnd:
            dpi = dpi_for_window(hwnd)
            if dpi:
                return int(dpi)
    except Exception:
        pass
    return 96


def _point_dpi(point):
    try:
        user32 = ct.windll.user32
        user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
        user32.MonitorFromPoint.restype = wt.HANDLE
        monitor = user32.MonitorFromPoint(wt.POINT(int(point[0]), int(point[1])), 2)
        if monitor:
            shcore = ct.WinDLL("shcore")
            fn = shcore.GetDpiForMonitor
            fn.argtypes = [wt.HANDLE, ct.c_int, ct.POINTER(wt.UINT), ct.POINTER(wt.UINT)]
            fn.restype = ct.c_long
            dx, dy = wt.UINT(), wt.UINT()
            if fn(monitor, 0, ct.byref(dx), ct.byref(dy)) == 0 and dx.value:
                return int(dx.value)
    except Exception:
        pass
    return 96


def _monitor_bounds_for_point(point):
    try:
        import win32api
        monitor = win32api.MonitorFromPoint((int(point[0]), int(point[1])), 2)
        return tuple(win32api.GetMonitorInfo(monitor)["Monitor"])
    except Exception:
        return None


@lru_cache(maxsize=12)
def _sprite(dpi, keyboard):
    """Premultiplied BGRA for UpdateLayeredWindow. No task text is ever drawn."""
    from PIL import Image, ImageDraw, ImageFont

    scale = max(1, min(dpi / 96, 3))
    size = (round(85 * scale), round(47 * scale))
    image = Image.new("RGBA", (size[0] * 3, size[1] * 3))
    draw = ImageDraw.Draw(image)
    unit = scale * 3

    def px(*coords):
        return tuple(round(n * unit) for n in coords)

    ink, cyan = "#072b37", "#60f5e2"
    draw.rounded_rectangle(px(19, 21, 83, 45), round(10 * unit), ink, cyan, round(unit))
    font_path = _font_path()
    if font_path is None:
        raise ControlError("Не найден шрифт Windows для курсора Астры.")
    font = ImageFont.truetype(str(font_path), round(13 * unit))
    draw.text(px(51, 32), "Астра", font=font, anchor="mm", fill="white")
    if keyboard:
        draw.rounded_rectangle(px(1, 2, 32, 21), round(4 * unit), cyan, ink, round(1.5 * unit))
        for x in (7, 12, 17, 22, 27):
            for y in (7, 11):
                draw.rectangle(px(x-1, y-1, x+1, y+1), fill=ink)
        draw.rounded_rectangle(px(10, 15, 23, 17), round(unit), ink)
    else:
        draw.polygon(px(1, 1, 26, 15, 15, 17, 10, 27), fill=cyan, outline=ink, width=round(1.6 * unit))
    image = image.resize(size, Image.Resampling.LANCZOS)
    return size, image.convert("RGBa").tobytes("raw", "BGRa")


def _highlight_sprite(width, height, dpi):
    """Premultiplied BGRA Skydive-style cyan highlight frame around a target box."""
    from PIL import Image, ImageDraw

    scale = max(1, min(dpi / 96, 3))
    pad = max(3, round(4 * scale))
    out_w, out_h = width + 2 * pad, height + 2 * pad
    image = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(4, round(6 * scale))
    glow_w = max(3, round(3.5 * scale))
    stroke_w = max(2, round(2 * scale))
    draw.rounded_rectangle(
        (1, 1, out_w - 2, out_h - 2),
        radius=radius + 1,
        outline=(96, 245, 226, 95),
        width=glow_w,
    )
    draw.rounded_rectangle(
        (pad - 1, pad - 1, out_w - pad, out_h - pad),
        radius=radius,
        fill=(96, 245, 226, 28),
        outline=(96, 245, 226, 235),
        width=stroke_w,
    )
    return pad, (out_w, out_h), image.convert("RGBa").tobytes("raw", "BGRa")


def _render_annotation(dpi, *, box=None, label="", arrow=None, stroke=None, monitor_bounds=None):
    """Render a click-through annotation layer (box, callout label, arrow, stroke) to premultiplied BGRA.

    Returns (origin_x, origin_y, (width, height), bgra_bytes) or None if nothing to draw.
    """
    from PIL import Image, ImageDraw, ImageFont

    scale = max(1.0, min(dpi / 96.0, 3.0))
    pad = max(4, round(6 * scale))
    clean_label = " ".join((label or "").strip().split())[:48]
    rects = []
    if box is not None and len(box) == 4:
        bx, by, bw, bh = (int(v) for v in box)
        if 2 <= bw <= 4096 and 2 <= bh <= 4096:
            rects.append((bx - pad, by - pad, bx + bw + pad, by + bh + pad))
        else:
            box = None
    if arrow is not None and len(arrow) == 4:
        ax1, ay1, ax2, ay2 = (int(v) for v in arrow)
        head = max(10, round(12 * scale))
        rects.append((min(ax1, ax2) - head, min(ay1, ay2) - head, max(ax1, ax2) + head, max(ay1, ay2) + head))
    else:
        arrow = None
    points = []
    if stroke:
        points = [(int(p[0]), int(p[1])) for p in stroke if len(p) == 2]
        if len(points) >= 2:
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            rects.append((min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad))
        else:
            points = []

    font = None
    label_rect = None
    if clean_label and (box is not None or arrow is not None or points):
        fp = _font_path()
        font = ImageFont.truetype(str(fp), max(11, round(13 * scale))) if fp else ImageFont.load_default()
        probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
        tb = probe.textbbox((0, 0), clean_label, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        px_pad, py_pad = round(10 * scale), round(5 * scale)
        lw, lh = tw + 2 * px_pad, th + 2 * py_pad
        gap = max(6, round(8 * scale))
        if box is not None:
            bx, by, bw, bh = (int(v) for v in box)
            # Place above box by default; move below if near monitor top; never cover target.
            lx = bx
            ly = by - lh - gap
            if monitor_bounds is not None:
                mx0, my0, mx1, my1 = monitor_bounds
                if ly < my0 + 4:
                    ly = by + bh + gap
                if ly + lh > my1 - 4:
                    ly = max(my0 + 4, by)
                    lx = bx + bw + gap if bx + bw + gap + lw <= mx1 - 4 else max(mx0 + 4, bx - lw - gap)
                lx = max(mx0 + 4, min(lx, mx1 - lw - 4))
            label_rect = (int(lx), int(ly), int(lx + lw), int(ly + lh))
        elif arrow is not None:
            lx, ly = int(arrow[0]), int(arrow[1]) - lh - gap
            label_rect = (lx, ly, lx + lw, ly + lh)
        else:
            lx, ly = points[0][0], points[0][1] - lh - gap
            label_rect = (lx, ly, lx + lw, ly + lh)
        rects.append((label_rect[0] - 2, label_rect[1] - 2, label_rect[2] + 2, label_rect[3] + 2))

    if not rects:
        return None
    x0 = min(r[0] for r in rects)
    y0 = min(r[1] for r in rects)
    x1 = max(r[2] for r in rects)
    y1 = max(r[3] for r in rects)
    out_w, out_h = x1 - x0, y1 - y0
    if not (2 <= out_w <= 4096 and 2 <= out_h <= 4096):
        return None

    image = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = max(4, round(6 * scale))
    glow_w = max(3, round(3.5 * scale))
    stroke_w = max(2, round(2 * scale))

    if box is not None:
        bx, by, bw, bh = (int(v) for v in box)
        rx0, ry0 = bx - x0, by - y0
        rx1, ry1 = rx0 + bw, ry0 + bh
        draw.rounded_rectangle(
            (rx0 - 2, ry0 - 2, rx1 + 2, ry1 + 2),
            radius=radius + 1,
            outline=(96, 245, 226, 95),
            width=glow_w,
        )
        draw.rounded_rectangle(
            (rx0, ry0, rx1, ry1),
            radius=radius,
            fill=(96, 245, 226, 28),
            outline=(96, 245, 226, 235),
            width=stroke_w,
        )

    if arrow is not None:
        ax1, ay1, ax2, ay2 = arrow[0] - x0, arrow[1] - y0, arrow[2] - x0, arrow[3] - y0
        draw.line((ax1, ay1, ax2, ay2), fill=(96, 245, 226, 235), width=max(2, round(2.5 * scale)))
        angle = math.atan2(ay2 - ay1, ax2 - ax1)
        head_len = max(9, round(11 * scale))
        spread = 0.45
        p1 = (ax2 - head_len * math.cos(angle - spread), ay2 - head_len * math.sin(angle - spread))
        p2 = (ax2 - head_len * math.cos(angle + spread), ay2 - head_len * math.sin(angle + spread))
        draw.polygon(((ax2, ay2), p1, p2), fill=(96, 245, 226, 245), outline=(7, 43, 55, 230))

    if points:
        shifted = [(px - x0, py - y0) for px, py in points]
        draw.line(shifted, fill=(96, 245, 226, 225), width=max(3, round(3 * scale)), joint="curve")

    if label_rect is not None and font is not None:
        lx0, ly0, lx1, ly1 = label_rect[0] - x0, label_rect[1] - y0, label_rect[2] - x0, label_rect[3] - y0
        draw.rounded_rectangle(
            (lx0, ly0, lx1, ly1),
            radius=max(6, round(8 * scale)),
            fill=(7, 43, 55, 235),
            outline=(96, 245, 226, 235),
            width=max(1, round(1.5 * scale)),
        )
        draw.text(((lx0 + lx1) / 2, (ly0 + ly1) / 2), clean_label, font=font, anchor="mm", fill=(246, 250, 255, 255))

    return x0, y0, (out_w, out_h), image.convert("RGBa").tobytes("raw", "BGRa")


_WM_ANN_WAKE = 0x8141
_WM_ANN_STOP = 0x8143
_WM_TIMER = 0x0113


class DesktopAnnotations:
    """Click-through temporary desktop annotation overlay on one dedicated Win32 HWND thread.

    All CreateWindowEx / UpdateLayeredWindow / ShowWindow / DestroyWindow / timer
    calls execute strictly on the owning Win32 message-pump thread (avoiding Win32
    cross-thread DestroyWindow ERROR_ACCESS_DENIED leaks).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self._tid = None
        self._ready = threading.Event()
        self._queue = []  # [("show", payload) | ("clear", threading.Event)]
        self._active = None  # (window, dc, bitmap, previous) — owned exclusively by worker thread
        self._timer_id = 0
        self._user = None
        self._kernel = None

    def _win32(self):
        if self._user is None:
            user = ct.WinDLL("user32", use_last_error=True)
            kernel = ct.WinDLL("kernel32", use_last_error=True)
            user.PeekMessageW.argtypes = [ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT]
            user.PeekMessageW.restype = wt.BOOL
            user.GetMessageW.argtypes = [ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
            user.GetMessageW.restype = ct.c_int
            user.DispatchMessageW.argtypes = [ct.POINTER(wt.MSG)]
            user.DispatchMessageW.restype = ct.c_ssize_t
            user.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, ct.c_size_t, ct.c_ssize_t]
            user.PostThreadMessageW.restype = wt.BOOL
            user.SetTimer.argtypes = [wt.HWND, ct.c_size_t, wt.UINT, ct.c_void_p]
            user.SetTimer.restype = ct.c_size_t
            user.KillTimer.argtypes = [wt.HWND, ct.c_size_t]
            user.KillTimer.restype = wt.BOOL
            kernel.GetCurrentThreadId.argtypes = []
            kernel.GetCurrentThreadId.restype = wt.DWORD
            self._user, self._kernel = user, kernel
        return self._user, self._kernel

    def _destroy_on_thread(self):
        if self._timer_id and self._user is not None:
            self._user.KillTimer(None, self._timer_id)
            self._timer_id = 0
        active, self._active = self._active, None
        if not active:
            return
        window, dc, bitmap, previous = active
        try:
            import win32gui as gui
            if previous and dc:
                gui.SelectObject(dc, previous)
            if bitmap:
                gui.DeleteObject(bitmap)
            if dc:
                gui.DeleteDC(dc)
            if window:
                gui.DestroyWindow(window)
        except Exception:
            pass

    def _apply_on_thread(self, payload):
        import win32con as w
        import win32gui as gui

        self._destroy_on_thread()
        if payload is None:
            return
        x0, y0, size, pixels, dwell = payload
        create = ct.windll.gdi32.CreateBitmap
        create.argtypes = [ct.c_int, ct.c_int, wt.UINT, wt.UINT, ct.c_void_p]
        create.restype = wt.HBITMAP
        style = w.WS_EX_LAYERED | w.WS_EX_TRANSPARENT | w.WS_EX_TOOLWINDOW | w.WS_EX_NOACTIVATE | w.WS_EX_TOPMOST
        window = dc = bitmap = previous = None
        try:
            window = gui.CreateWindowEx(style, "Static", "", w.WS_POPUP, x0, y0, *size, 0, 0, 0, None)
            dc = gui.CreateCompatibleDC(0)
            bitmap = create(*size, 1, 32, pixels)
            if not bitmap:
                raise ControlError("Не удалось отобразить пометку на экране.")
            previous = gui.SelectObject(dc, bitmap)
            gui.UpdateLayeredWindow(window, 0, (x0, y0), size, dc, (0, 0), 0, (0, 0, 255, 1), w.ULW_ALPHA)
            gui.ShowWindow(window, w.SW_SHOWNOACTIVATE)
            self._active = (window, dc, bitmap, previous)
            if dwell and dwell > 0:
                ms = max(20, int(round(float(dwell) * 1000)))
                self._timer_id = self._user.SetTimer(None, 0, ms, None)
        except Exception:
            if previous and dc:
                gui.SelectObject(dc, previous)
            if bitmap:
                gui.DeleteObject(bitmap)
            if dc:
                gui.DeleteDC(dc)
            if window:
                gui.DestroyWindow(window)

    def _drain_queue_on_thread(self):
        while True:
            with self._lock:
                if not self._queue:
                    return
                items = self._queue
                self._queue = []
            # Coalesce consecutive shows so rapid updates only create the latest HWND.
            i = 0
            while i < len(items):
                kind, arg = items[i]
                if kind == "show":
                    while i + 1 < len(items) and items[i + 1][0] == "show":
                        i += 1
                        arg = items[i][1]
                    self._apply_on_thread(arg)
                elif kind == "clear":
                    self._destroy_on_thread()
                    arg.set()
                i += 1

    def _pump(self):
        user, kernel = self._win32()
        msg = wt.MSG()
        # Force message queue creation before exposing tid to callers.
        user.PeekMessageW(ct.byref(msg), None, 0, 0, 0)
        tid = int(kernel.GetCurrentThreadId())
        with self._lock:
            self._tid = tid
        self._ready.set()
        try:
            while user.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
                if msg.message == _WM_ANN_STOP:
                    self._destroy_on_thread()
                    break
                if msg.message == _WM_ANN_WAKE:
                    self._drain_queue_on_thread()
                elif msg.message == _WM_TIMER and self._timer_id and msg.wParam == self._timer_id:
                    self._destroy_on_thread()
                else:
                    user.DispatchMessageW(ct.byref(msg))
        finally:
            self._destroy_on_thread()
            with self._lock:
                pending = self._queue
                self._queue = []
                if self._tid == tid:
                    self._tid = None
            for kind, arg in pending:
                if kind == "clear":
                    arg.set()
            self._ready.set()

    def _ensure_thread(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and self._tid:
                return self._tid
            self._ready.clear()
            self._thread = threading.Thread(target=self._pump, daemon=True, name="Astra annotations")
            self._thread.start()
        if not self._ready.wait(1.0):
            return None
        with self._lock:
            return self._tid

    def clear(self):
        done = threading.Event()
        with self._lock:
            tid = self._tid
            thread = self._thread
            if not tid or thread is None or not thread.is_alive():
                # Wake any queued clear events and discard stale shows.
                pending = self._queue
                self._queue = []
                for kind, arg in pending:
                    if kind == "clear":
                        arg.set()
                return
            same_thread = threading.current_thread() is thread
            if not same_thread:
                # Supersede any unexecuted shows before this clear while preserving earlier clear waiters.
                self._queue = [item for item in self._queue if item[0] == "clear"]
                self._queue.append(("clear", done))
        if same_thread:
            self._destroy_on_thread()
            return
        user, _ = self._win32()
        if user.PostThreadMessageW(tid, _WM_ANN_WAKE, 0, 0):
            done.wait(0.3)

    def close(self):
        with self._lock:
            pending = self._queue
            self._queue = []
            tid = self._tid
            thread = self._thread
        for kind, arg in pending:
            if kind == "clear":
                arg.set()
        if tid and thread is not None and thread.is_alive():
            user, _ = self._win32()
            user.PostThreadMessageW(tid, _WM_ANN_STOP, 0, 0)
            if threading.current_thread() is not thread:
                thread.join(timeout=0.5)

    def show(self, *, root=None, box=None, label="", arrow=None, stroke=None, dwell=2.5):
        """Show one temporary click-through annotation, replacing any prior one."""
        if os.name != "nt":
            return False
        anchor = None
        if box is not None and len(box) == 4:
            anchor = (box[0] + box[2] // 2, box[1] + box[3] // 2)
        elif arrow is not None and len(arrow) == 4:
            anchor = (arrow[2], arrow[3])
        elif stroke:
            anchor = stroke[0]
        dpi = _window_dpi(root) if root else (_point_dpi(anchor) if anchor else 96)
        bounds = _monitor_bounds_for_point(anchor) if anchor else None
        rendered = _render_annotation(dpi, box=box, label=label, arrow=arrow, stroke=stroke, monitor_bounds=bounds)
        if rendered is None:
            return False
        x0, y0, size, pixels = rendered
        tid = self._ensure_thread()
        if not tid:
            return False
        with self._lock:
            self._queue.append(("show", (x0, y0, size, pixels, dwell)))
        user, _ = self._win32()
        return bool(user.PostThreadMessageW(tid, _WM_ANN_WAKE, 0, 0))


annotations = DesktopAnnotations()


def clear_annotations():
    annotations.clear()


def _on_window(gui, root, point):
    hit = gui.WindowFromPoint(point)
    return hit and gui.GetAncestor(hit, 2) == root


def show_cursor(root, point, cancel, *, origin=None, keyboard=False, dwell=.16, box=None, label=""):
    """Animate only over visible parts of the selected window, in physical pixels."""
    import win32con as w
    import win32gui as gui
    if not _on_window(gui, root, point):
        return False
    dpi = _window_dpi(root)
    size, pixels = _sprite(dpi, keyboard)
    create = ct.windll.gdi32.CreateBitmap
    create.argtypes = [ct.c_int, ct.c_int, wt.UINT, wt.UINT, ct.c_void_p]
    create.restype = wt.HBITMAP
    style = w.WS_EX_LAYERED | w.WS_EX_TRANSPARENT | w.WS_EX_TOOLWINDOW | w.WS_EX_NOACTIVATE | w.WS_EX_TOPMOST
    window = gui.CreateWindowEx(style, "Static", "", w.WS_POPUP, *point, *size, 0, 0, 0, None)
    dc = bitmap = previous = None
    hl_window = hl_dc = hl_bitmap = hl_previous = None
    hl_shown = False
    try:
        dc = gui.CreateCompatibleDC(0)
        bitmap = create(*size, 1, 32, pixels)
        if not bitmap:
            raise ControlError("Не удалось отобразить курсор Астры.")
        previous = gui.SelectObject(dc, bitmap)
        if box is not None and len(box) == 4:
            bx, by, bw, bh = (int(v) for v in box)
            if 2 <= bw <= 4096 and 2 <= bh <= 4096:
                if label:
                    bounds = _monitor_bounds_for_point(point)
                    rendered = _render_annotation(dpi, box=(bx, by, bw, bh), label=label, monitor_bounds=bounds)
                else:
                    pad, hl_size, hl_pixels = _highlight_sprite(bw, bh, dpi)
                    rendered = (bx - pad, by - pad, hl_size, hl_pixels)
                if rendered is not None:
                    hx, hy, hl_size, hl_pixels = rendered
                    hl_pos = (hx, hy)
                    hl_window = gui.CreateWindowEx(style, "Static", "", w.WS_POPUP, *hl_pos, *hl_size, 0, 0, 0, None)
                    hl_dc = gui.CreateCompatibleDC(0)
                    hl_bitmap = create(*hl_size, 1, 32, hl_pixels)
                    if hl_bitmap:
                        hl_previous = gui.SelectObject(hl_dc, hl_bitmap)
                        gui.UpdateLayeredWindow(hl_window, 0, hl_pos, hl_size, hl_dc, (0, 0), 0, (0, 0, 255, 1), w.ULW_ALPHA)
        if not origin or not _on_window(gui, root, origin):
            origin = point
        steps = 1 if origin == point else 7
        visible = False
        for i in range(1, steps + 1):
            pos = tuple(round(a + (b-a) * i / steps) for a, b in zip(origin, point))
            if cancel.is_set():
                raise InterruptedError
            if not _on_window(gui, root, pos):
                if visible:
                    gui.ShowWindow(window, w.SW_HIDE)
                    visible = False
                if hl_window and hl_shown:
                    gui.ShowWindow(hl_window, w.SW_HIDE)
                    hl_shown = False
                continue
            if hl_window and hl_bitmap and not hl_shown:
                gui.ShowWindow(hl_window, w.SW_SHOWNOACTIVATE)
                hl_shown = True
            gui.UpdateLayeredWindow(window, 0, pos, size, dc, (0, 0), 0, (0, 0, 255, 1), w.ULW_ALPHA)
            if not visible:
                gui.ShowWindow(window, w.SW_SHOWNOACTIVATE)
                visible = True
            if cancel.wait(dwell if i == steps else .009):
                raise InterruptedError
        return visible
    finally:
        if hl_previous:
            gui.SelectObject(hl_dc, hl_previous)
        if hl_bitmap:
            gui.DeleteObject(hl_bitmap)
        if hl_dc:
            gui.DeleteDC(hl_dc)
        if hl_window:
            gui.DestroyWindow(hl_window)
        if previous:
            gui.SelectObject(dc, previous)
        if bitmap:
            gui.DeleteObject(bitmap)
        if dc:
            gui.DeleteDC(dc)
        gui.DestroyWindow(window)

"""Read one selected Windows display in physical pixels, without activating windows."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import os
import struct

from .attachments import FileError

_CHANGED = "Список или расположение экранов изменились. Выберите экран заново."


@contextmanager
def _physical_pixels():
    if os.name != "nt":
        raise FileError("Выбор экрана доступен в Windows.")
    import win32api

    try:
        set_dpi = ct.WinDLL("user32").SetThreadDpiAwarenessContext
        set_dpi.argtypes = [ct.c_void_p]
        set_dpi.restype = ct.c_void_p
        previous = set_dpi(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if not previous:
            raise FileError("Не удалось определить масштаб экрана.")
        try:
            yield win32api
        finally:
            set_dpi(previous)
    except (win32api.error, OSError, AttributeError):
        raise FileError("Не удалось получить доступ к экрану.") from None


def _layout(api):
    monitors = []
    for handle, _, _ in api.EnumDisplayMonitors():
        info = api.GetMonitorInfo(handle)
        primary = bool(info["Flags"] & 1)
        monitors.append((not primary, info["Device"], int(handle), info["Monitor"]))
    monitors.sort()
    if sum(not secondary for secondary, *_ in monitors) != 1:
        raise FileError(_CHANGED)
    # Tie each choice to the entire layout, without giving the client native
    # handles or accepting a capture rectangle supplied by the client.
    version = hashlib.sha256(repr(monitors).encode()).hexdigest()[:32]
    rows = {}
    for index, (secondary, _, _, bounds) in enumerate(monitors, 1):
        left, top, right, bottom = bounds
        if right <= left or bottom <= top:
            raise FileError(_CHANGED)
        label = f"Экран {index}" + ("" if secondary else " · основной")
        label += f" · {right - left} × {bottom - top}"
        token = f"{version}-{index}"
        rows[token] = (dict(id=token, label=label, primary=not secondary), bounds)
    return rows


def list_displays() -> list[dict]:
    """Return the primary display first. Enumeration does not read pixels."""
    with _physical_pixels() as api:
        return [row for row, _ in _layout(api).values()]


def _capture(bounds):
    # PIL ImageGrab with all_screens=True reads *every* monitor before
    # cropping the bbox. Limit the native copy itself to the chosen monitor.
    import win32gui
    from PIL import Image

    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    if width * height > 25_000_000:
        raise FileError("Разрешение экрана превышает 25 Мп.")
    gdi = ct.WinDLL("gdi32")
    create = gdi.CreateDIBSection
    create.argtypes = [wt.HDC, ct.c_void_p, wt.UINT, ct.POINTER(ct.c_void_p), wt.HANDLE, wt.DWORD]
    create.restype = wt.HBITMAP
    # BITMAPINFOHEADER, top-down uncompressed BGRX, no palette.
    header = struct.pack("<IiiHH24x", 40, width, -height, 1, 32)
    bits = ct.c_void_p()
    with ExitStack() as cleanup:
        src = win32gui.GetDC(0)
        cleanup.callback(win32gui.ReleaseDC, 0, src)
        dest = win32gui.CreateCompatibleDC(src)
        cleanup.callback(win32gui.DeleteDC, dest)
        bitmap = create(src, header, 0, ct.byref(bits), None, 0)
        if not bitmap:
            raise FileError("Не удалось создать снимок экрана.")
        cleanup.callback(win32gui.DeleteObject, bitmap)
        old = win32gui.SelectObject(dest, bitmap)
        cleanup.callback(win32gui.SelectObject, dest, old)
        # SRCCOPY | CAPTUREBLT includes layered windows.
        win32gui.BitBlt(dest, 0, 0, width, height, src, left, top, 0x40CC0020)
        if not gdi.GdiFlush() or not bits.value:
            raise FileError("Не удалось прочитать снимок экрана.")
        data = (ct.c_ubyte * (width * height * 4)).from_address(bits.value)
        return Image.frombytes("RGB", (width, height), data, "raw", "BGRX")


def grab(display_id: str):
    """Capture this selection only. Never substitute the primary or another screen."""
    with _physical_pixels() as api:
        layout = _layout(api)
        if not isinstance(display_id, str) or display_id not in layout:
            raise FileError(_CHANGED)
        image = _capture(layout[display_id][1])
        try:
            if _layout(api) != layout:
                raise FileError(_CHANGED)
            return image
        except BaseException:
            image.close()
            raise

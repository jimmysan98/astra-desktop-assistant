"""Exercise Win32/Pillow capture with an invisible test surface owned by us.

Run explicitly on Windows. Our layered window uses zero alpha and no activation.
Never enumerate windows, open the microphone, use external services or send input.
"""
from __future__ import annotations

import os
from pathlib import Path
from statistics import median
import sys
import threading
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main():
    import win32api
    import win32con
    import win32gui as gui
    import win32process
    from astra_assistant.app.pc_windows import WindowsDesktop, _physical_pixels
    from astra_assistant.app.pc_commands import ControlError
    from astra_assistant.app import attachments, pc_vision

    desktop = WindowsDesktop()
    cancel = threading.Event()
    colours = [(19, 52, 144), (225, 154, 42)]

    def paint(hwnd):
        dc = gui.GetDC(hwnd)
        try:
            for n, colour in enumerate(colours):
                brush = gui.CreateSolidBrush(win32api.RGB(*colour))
                try:
                    gui.FillRect(dc, (n * 160, 0, (n + 1) * 160, 180), brush)
                finally:
                    gui.DeleteObject(brush)
        finally:
            gui.ReleaseDC(hwnd, dc)

    with _physical_pixels(desktop.user):
        wc = gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "AstraTestCapture" + str(os.getpid())
        wc.lpfnWndProc = gui.DefWindowProc
        gui.RegisterClass(wc)
        try:
            hwnd = gui.CreateWindowEx(
                win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW |
                win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT,
                wc.lpszClassName, "Fixture", win32con.WS_POPUP,
                32, 48, 320, 180, 0, 0, wc.hInstance, None,
            )
            try:
                # Only this handle, even if the fixture construction ever changes.
                if not hwnd or gui.IsWindowVisible(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != os.getpid():
                    raise RuntimeError("Expected our own hidden window")

                def only_fixture(target, signal):
                    if target != hwnd or signal.is_set():
                        raise AssertionError("Unexpected target")

                # A layered window needs a backing store, even with zero alpha.
                gui.SetLayeredWindowAttributes(hwnd, 0, 0, win32con.LWA_ALPHA)
                gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                gui.UpdateWindow(hwnd)
                assert not desktop._cloaked(hwnd), "DWM did not expose the fixture on the current desktop"
                print("PASS | DWM visibility for our test window")
                # An invisible test surface cannot have real foreground or focus.
                # Use real Win32 geometry, image, crop, JPEG and recheck code.
                with patch.object(desktop, "check", only_fixture), patch.object(desktop, "field", return_value=hwnd):
                    paint(hwnd)
                    frame = pc_vision.observe(desktop, hwnd, cancel)
                    assert frame.area == (32, 48, 320, 180), frame.area
                    assert frame.size == (320, 180) and frame.jpeg.startswith(b"\xff\xd8")
                    assert frame.image.getbbox() is not None, "Hidden GDI surface is black"
                    assert [frame.image.getpixel((x, 90)) for x in (80, 240)] == colours
                    action = {"action": "click", "x": 80, "y": 90}
                    pc_vision.recheck(desktop, hwnd, cancel, frame, action)
                    colours.reverse()
                    paint(hwnd)
                    try:
                        pc_vision.recheck(desktop, hwnd, cancel, frame, action)
                    except ControlError as exc:
                        assert "изменилось" in str(exc)
                    else:
                        raise AssertionError("A changed target was accepted")
                    print("PASS | zero alpha | area", frame.area, "| both colours, JPEG, stable and changed target")
                # Check the hide-to-capture handoff without ever reading the desktop.
                window = SimpleNamespace(native=SimpleNamespace(Handle=hwnd))
                timings = []
                for _ in range(11):
                    gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                    gui.ShowWindow(hwnd, win32con.SW_HIDE)
                    started = perf_counter()
                    attachments._wait_for_hide(window)
                    timings.append((perf_counter() - started) * 1000)
                    assert not gui.IsWindowVisible(hwnd)
                print(f"PASS | hidden fixture | cold {timings[0]:.2f} ms, 10 warm p50 {median(timings[1:]):.2f} ms")
            finally:
                gui.DestroyWindow(hwnd)
        finally:
            gui.UnregisterClass(wc.lpszClassName, wc.hInstance)


if __name__ == "__main__":
    main()

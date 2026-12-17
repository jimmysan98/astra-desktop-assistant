"""Check real WebView2 transparency and hit testing against our own two-colour panel.

Run with .venv/Scripts/python.exe -X utf8 scripts/qa_overlay_s15.py on Windows.
No screenshots, hooks, real bridge, global input, or audio devices are used.
"""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import faulthandler
import json
from functools import partial
from http.server import ThreadingHTTPServer
import mimetypes
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

import webview
from qa_dashboard_s15 import Assets

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
os.environ["ASTRA_OFFLINE"] = "1"
from astra_assistant.app.overlay import (
    LYING_RATIO, SEAT_RATIO, configure_webview_composition, dock_rect, initial_pose, prepare_form, seat_viewport, taskbar_lift,
)
from astra_assistant.app.window_manager import Win32Utils


class MockAvatar:
    def get_avatar(self):
        return dict(kind="2.5d", model="kujira", pose="standing")

    def get_overlay_state(self):
        return dict(anchor="free", pose="standing", visible=True)


user = ct.WinDLL("user32", use_last_error=True)
gdi = ct.WinDLL("gdi32", use_last_error=True)
user.GetDC.argtypes, user.GetDC.restype = [wt.HWND], wt.HDC
user.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user.WindowFromPoint.argtypes, user.WindowFromPoint.restype = [wt.POINT], wt.HWND
user.GetAncestor.argtypes, user.GetAncestor.restype = [wt.HWND, wt.UINT], wt.HWND
user.GetWindowRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
user.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT]
user.GetLayeredWindowAttributes.argtypes = [
    wt.HWND, ct.POINTER(wt.DWORD), ct.POINTER(wt.BYTE), ct.POINTER(wt.DWORD)]
gdi.GetPixel.argtypes, gdi.GetPixel.restype = [wt.HDC, ct.c_int, ct.c_int], wt.DWORD
gdi.CreateCompatibleDC.argtypes, gdi.CreateCompatibleDC.restype = [wt.HDC], wt.HDC
gdi.CreateCompatibleBitmap.argtypes, gdi.CreateCompatibleBitmap.restype = [wt.HDC, ct.c_int, ct.c_int], wt.HBITMAP
gdi.SelectObject.argtypes, gdi.SelectObject.restype = [wt.HDC, wt.HANDLE], wt.HANDLE
gdi.BitBlt.argtypes = [wt.HDC, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.HDC, ct.c_int, ct.c_int, wt.DWORD]
gdi.DeleteObject.argtypes = [wt.HANDLE]
gdi.DeleteDC.argtypes = [wt.HDC]


def check_windows(plate, avatar):
    bg, fg = (Win32Utils.get_hwnd(window) for window in (plate, avatar))
    if not (bg and fg and bg != fg):
        raise RuntimeError("Не найдены окна стенда")
    Win32Utils.set_click_through(avatar, False)
    # Maintain Z order without a synchronous call from a non-UI thread.
    user.SetWindowPos(fg, -1, 0, 0, 0, 0, 0x4053)
    key, opacity, flags = wt.DWORD(), wt.BYTE(), wt.DWORD()
    if not user.GetLayeredWindowAttributes(fg, ct.byref(key), ct.byref(opacity), ct.byref(flags)):
        raise ct.WinError(ct.get_last_error())
    print(f"color key={key.value:06x}, flags={flags.value}, alpha={opacity.value}", flush=True)
    bounds = wt.RECT()
    if not user.GetWindowRect(fg, ct.byref(bounds)):
        raise ct.WinError(ct.get_last_error())
    width, height = bounds.right - bounds.left, bounds.bottom - bounds.top

    def point(x, y):
        return wt.POINT(bounds.left + int(x * width), bounds.top + int(y * height))

    def root(p):
        return user.GetAncestor(user.WindowFromPoint(p), 2)

    def sample(p):
        # Only read the test fixture. Never read pixels covered by another application.
        owner = root(p)
        if owner not in (fg, bg):
            raise RuntimeError("Проверяемую точку закрыло постороннее окно")
        dc = user.GetDC(None)
        temp = gdi.CreateCompatibleDC(dc)
        bitmap = gdi.CreateCompatibleBitmap(dc, 1, 1)
        old = gdi.SelectObject(temp, bitmap)
        try:
            # Include layered windows (CAPTUREBLT | SRCCOPY).
            if not gdi.BitBlt(temp,0,0,1,1,dc,p.x,p.y,0x40CC0020):
                raise ct.WinError(ct.get_last_error())
            return owner, gdi.GetPixel(temp,0,0)
        finally:
            gdi.SelectObject(temp, old)
            gdi.DeleteObject(bitmap)
            gdi.DeleteDC(temp)
            user.ReleaseDC(None, dc)

    failures = []
    back = wt.RECT()
    user.GetWindowRect(bg, ct.byref(back))
    if not (back.left < bounds.left and back.top < bounds.top
            and back.right > bounds.right and back.bottom > bounds.bottom):
        raise AssertionError("Подложка должна полностью закрывать область проверки.")
    initial = bounds.left, bounds.top, width, height
    work = back.left, back.top, back.right, back.bottom - 48
    monitor = back.left, back.top, back.right, back.bottom
    target = back.left + 12, back.top + 154, back.right - 10, back.bottom - 85

    def place(box, mode="free"):
        nonlocal width, height
        host, viewport = seat_viewport(box, initial[2:], monitor) if mode != "free" else (box, None)
        assert host[2:] == initial[2:]
        user.SetWindowPos(fg, -1, *host, 0x4010)
        state = dict(anchor=mode, pose=initial_pose(mode), viewport=viewport,
                     seat_lift=taskbar_lift(box, work, monitor, mode))
        avatar.evaluate_js(f"avatarController.applyOverlayState({json.dumps(state)});true")
        for _ in range(40):
            time.sleep(.025)
            user.GetWindowRect(fg, ct.byref(bounds))
            if (bounds.left, bounds.top, bounds.right-bounds.left, bounds.bottom-bounds.top) == host:
                bounds.left, bounds.top, width, height = box
                return
        raise AssertionError(f"Окно не приняло ожидаемое положение {box}")

    entries = [("2.5d", "kujira"), ("2d", "kujira")]
    if (ROOT / "ui/avatar/assets/models/White_Haired_Girl.vrm").is_file():
        entries.append(("3d", "white-haired-girl"))
    for kind, model in entries:
        place(initial)
        avatar.evaluate_js(f"avatarController.loadModel({{kind:'{kind}', model:'{model}', pose:'standing'}}); null")
        deadline = time.monotonic() + 15
        while not avatar.evaluate_js(f"avatar.isReady() && avatar.getViewer().model === '{model}'"
                                     f" && avatar.getViewer().kind === '{kind}'"):
            if message := avatar.evaluate_js("avatarController._lastError || ''"):
                raise RuntimeError(message)
            if time.monotonic() > deadline:
                raise RuntimeError(f"Таймаут загрузки {model}")
            time.sleep(.08)
        time.sleep(.9)
        # BGR values for the two test colours. The centre of the figure is solid.
        edges = [sample(point(.05, .34)), sample(point(.95, .34))]
        centre = sample(point(.46, .34))
        through = [hwnd == bg for hwnd, _ in edges]
        rgb = [value for _, value in edges]
        Win32Utils.set_click_through(avatar, True)
        bypass = root(point(.46, .34)) == bg
        Win32Utils.set_click_through(avatar, False)
        restored = root(point(.46, .34)) == fg
        print(model, kind, "edges", [f"{v:06x}" for v in rgb], "pass through", through, "solid centre",
              centre[0] == fg, "bypass", bypass, "restored", restored, flush=True)
        if not (all(through) and rgb == [0xCF9262, 0x8FBB5B] and centre[0] == fg and bypass and restored):
            failures.append(model)
        cases = [("window", target[1]), ("taskbar_sit", work[3])]
        if model == "kujira":
            cases.extend([("window_lie", target[1]), ("taskbar_lie", work[3])])
        for mode, edge in cases:
            place(dock_rect(work, target, initial[2:], mode, .97, bounds=monitor), mode)
            time.sleep(.55)
            # Check the contact line and the elevated seat on a 48 px bar.
            contact = LYING_RATIO if initial_pose(mode) == "lying" else SEAT_RATIO
            offset, rise = avatar.evaluate_js("""(() => {
                const box = document.querySelector('#app-container');
                const stage = document.querySelector('#canvas-container');
                const rect = box.getBoundingClientRect();
                return [(stage.getBoundingClientRect().top-rect.top)/rect.height,
                        (parseFloat(getComputedStyle(box, '::before').height)||0)/rect.height];
            })()""")
            if mode == "taskbar_sit":
                assert height == 333 and offset > 0 and rise > 0
            else:
                assert offset == 0 and rise == 0
            pose = avatar.evaluate_js("avatar.getViewer().pose")
            if pose != initial_pose(mode) or abs(bounds.top + round(height * (contact + offset + rise)) - edge) > 1:
                raise AssertionError(f"Смещение опоры у {model}, {mode}")
            missing = []
            for y in (.36, contact, .83):
                if not any(root(point(x/100, y + offset)) == fg for x in range(24, 80, 2)):
                    missing.append(y)
                    failures.append(f"{model} {mode} y={y}")
            print(mode,width,height,"missing",missing,avatar.evaluate_js(
                "[innerWidth,innerHeight,avatar.getViewer().pose,document.hidden]"),flush=True)
    if failures:
        raise AssertionError(f"Прозрачность или попадание в персонажа нарушены у {failures}")


def main():
    faulthandler.dump_traceback_later(60, exit=True)
    configure_webview_composition()
    mimetypes.add_type("text/javascript", ".mjs")
    with TemporaryDirectory(prefix="astra-qa-overlay-", ignore_cleanup_errors=True) as profile, \
            ThreadingHTTPServer(("127.0.0.1", 0), partial(Assets, directory=str(ROOT / "ui"))) as server:
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = profile
        Thread(target=server.serve_forever, daemon=True).start()
        common = dict(frameless=True, easy_drag=False, focus=False, on_top=True, shadow=False,
                      min_size=(100, 100), resizable=False)
        plate = webview.create_window("Astra QA backplate",
            html='<!DOCTYPE html><html><body style="background:#6292cf;margin:0"><div style="width:50vw;height:100vh;background:#5bbb8f;position:absolute;right:0"></div></body></html>',
            width=424, height=560, x=50, y=40, **common)
        avatar = webview.create_window("Astra QA overlay",
            f"http://127.0.0.1:{server.server_port}/avatar/avatar.html", js_api=MockAvatar(),
            width=360, height=510, x=82, y=65, transparent=True, background_color="#010203", **common)
        avatar.events.before_show += prepare_form
        errors = []

        def inspect():
            try:
                for window in (plate, avatar):
                    if not window.events.loaded.wait(18):
                        raise TimeoutError(window.title)
                    print("Loaded", window.title, flush=True)
                check_windows(plate, avatar)
            except Exception as error:
                print(str(error), flush=True)
                errors.append(error)
            finally:
                avatar.destroy()
                plate.destroy()

        try:
            webview.start(inspect, gui="edgechromium", private_mode=True, storage_path=profile)
            faulthandler.cancel_dump_traceback_later()
            if errors:
                raise errors[0]
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()

"""Run the bundled Edge form test on a disposable non-interactive Win32 desktop.

The desktop is never switched to the screen. Only a fresh, local Edge profile
is used. No access to the interactive desktop or its keyboard is required.
"""
import argparse
import asyncio
from contextlib import ExitStack, redirect_stdout
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import uuid

import win32api as api
import win32con as w
import win32event
import win32gui as gui
import win32process
import win32service


def on_desktop(name):
    desktop = win32service.GetThreadDesktop(api.GetCurrentThreadId())
    return win32service.GetUserObjectInformation(desktop, w.UOI_NAME) == name


def editor_text(edit):
    # Use the exact size even when the control holds more text than a caption.
    length = gui.SendMessage(edit, w.WM_GETTEXTLENGTH, 0, 0)
    buffer = ct.create_unicode_buffer(length + 1)
    assert gui.SendMessage(edit, w.WM_GETTEXT, len(buffer), ct.addressof(buffer)) == length
    return buffer.value


async def verify(folder, home, name):
    if not name.startswith("AstraForm-") or not on_desktop(name):
        raise RuntimeError("Refusing to launch the test outside its dedicated desktop")
    os.environ.update(USERPROFILE=str(home), ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0")
    if folder:
        from check_pc_bundle import check_bundle, BundledApp
        assets, files = check_bundle(folder)
        sys.meta_path.insert(0, BundledApp(assets, files))
        sys.frozen, sys._MEIPASS = True, str(assets)
    import independent_input_smoke as smoke
    with ExitStack() as stack:
        stack.enter_context(smoke._physical_pixels(smoke.WindowsDesktop().user))
        assert on_desktop(name)
        web = stack.enter_context(smoke.edge(home))
        client = stack.enter_context(smoke._client())
        page = client.ElementFromHandle(web)
        smoke.wait_for(lambda: smoke.by_id(page, "compute"))
        # An independent foreground window for this test desktop only.
        witness = gui.CreateWindowEx(0, "Static", "Astra test", w.WS_OVERLAPPEDWINDOW,
                                     0, 0, 150, 80, 0, 0, 0, None)
        stack.callback(gui.DestroyWindow, witness)
        gui.ShowWindow(witness, w.SW_SHOWNORMAL)
        gui.PumpWaitingMessages()
        foreground = gui.GetForegroundWindow()
        assert foreground != web
        def pump():
            if gui.IsWindow(witness):
                gui.PumpWaitingMessages()
                asyncio.get_running_loop().call_later(.02, pump)
        pump()
        for i in range(10):
            await smoke.order(web, page, client, 111 + 7*i, i + 4)
            assert gui.GetForegroundWindow() == foreground
        print("PASS | 10 orders on separate test desktop")
        for index, direction in enumerate(("вниз", "вверх") * 4):
            if index == 6:
                print("Covering Edge with a second scrollable editor")
                left, top, right, bottom = gui.GetWindowRect(web)
                width, height = right-left, bottom-top
                style = w.WS_CHILD | w.WS_VISIBLE | w.WS_VSCROLL | w.ES_MULTILINE
                text = "Параллельный редактор\r\n" * 150
                edit = gui.CreateWindowEx(0, "Edit", text, style, 0, 0, width, height, witness, 0, 0, None)
                gui.SetWindowPos(witness, w.HWND_TOPMOST, left-10, top-45, width+20, height*2//3+60, w.SWP_NOACTIVATE)
                await asyncio.sleep(.5)
                print("Initial editor lengths", len(text), len(gui.GetWindowText(edit)), len(editor_text(edit)))
                assert editor_text(edit) == text
                center = ((left+right)//2, (top+bottom)//2)
                assert gui.WindowFromPoint(center) == edit
                for name in ("price", "qty", "compute"):
                    box = smoke.by_id(page, name).CurrentBoundingRectangle
                    point = ((box.left + box.right)//2, (box.top + box.bottom)//2)
                    assert gui.WindowFromPoint(point) == edit
                line = gui.SendMessage(edit, w.EM_GETFIRSTVISIBLELINE, 0, 0)
                await smoke.order(web, page, client, 287, 3)
                assert editor_text(edit) == text
            price = smoke.by_id(page, "price")
            before = price.CurrentBoundingRectangle.top
            try:
                await smoke.run((web,), f"Прокрути {direction} на 1")
            except AssertionError:
                await asyncio.sleep(1.5)
                print("Delayed repaint:", price.CurrentBoundingRectangle.top != before)
                raise
            await asyncio.sleep(.4)
            after = price.CurrentBoundingRectangle.top
            print("Wheel", direction, "displacement", after - before)
            assert (after < before if direction == "вниз" else after > before)
            assert gui.GetForegroundWindow() == foreground
            if index >= 6:
                assert editor_text(edit) == text
                assert gui.SendMessage(edit, w.EM_GETFIRSTVISIBLELINE, 0, 0) == line
        print("PASS | 11 orders and 8 scrolls, including covered form, overlay editor untouched")
        # Some Edge builds disable editing when the window is fully occluded.
        # On those builds the operation must stop without changing either field.
        gui.SetWindowPos(witness, w.HWND_TOPMOST, left-10, top-45, width+20, height+60, w.SWP_NOACTIVATE)
        await asyncio.sleep(1)
        command = smoke.click(web, page, "price")
        request = f"Серия: {command}; нажми Ctrl+A; напечатай «199»"
        update = await smoke.run((web,), request, allow_unavailable=True)
        await asyncio.sleep(.5)
        actual = smoke._pattern(smoke.by_id(page, "price"), "Value").CurrentValue
        assert actual == ("199" if update else "287")
        assert editor_text(edit) == text and gui.GetForegroundWindow() == foreground
        print("PASS | fully covered Edge:", "confirmed input" if update else "clean refusal")


def run_isolated(folder):
    name = "AstraForm-" + uuid.uuid4().hex
    user = ct.WinDLL("user32", use_last_error=True)
    create = user.CreateDesktopW
    create.argtypes = [wt.LPCWSTR, wt.LPCWSTR, ct.c_void_p, wt.DWORD, wt.DWORD, ct.c_void_p]
    create.restype = wt.HANDLE
    user.CloseDesktop.argtypes = [wt.HANDLE]
    rights = (w.DESKTOP_CREATEWINDOW | w.DESKTOP_CREATEMENU | w.DESKTOP_READOBJECTS |
              w.DESKTOP_WRITEOBJECTS | w.DESKTOP_ENUMERATE | w.DESKTOP_HOOKCONTROL)
    handle = create(name, None, None, 0, rights, None)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            info = win32process.STARTUPINFO()
            info.lpDesktop = name
            command = subprocess.list2cmdline([sys.executable, "-X", "utf8", __file__, *([str(folder)] if folder else []),
                                               "--worker", name, tmp])
            process, thread, *_ = win32process.CreateProcess(sys.executable, command, None, None, False,
                subprocess.CREATE_NO_WINDOW, None, None, info)
            thread.Close()
            try:
                if win32event.WaitForSingleObject(process, 120_000) != win32event.WAIT_OBJECT_0:
                    raise TimeoutError("Edge test did not finish")
                print((Path(tmp) / "result.log").read_text(encoding="utf-8"))
                return win32process.GetExitCodeProcess(process)
            finally:
                process.Close()
    finally:
        user.CloseDesktop(handle)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", help="Use a local AstraStandalone build or omit to test source")
    parser.add_argument("--worker", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    folder = args.folder.resolve() if args.folder else None
    if not args.worker:
        sys.exit(run_isolated(folder))
    name, tmp = args.worker
    assert on_desktop(name)
    with (Path(tmp) / "result.log").open("x", encoding="utf-8") as output, redirect_stdout(output):
        try:
            asyncio.run(verify(folder, Path(tmp), name))
        except Exception:
            traceback.print_exc(file=output)
            sys.exit(1)

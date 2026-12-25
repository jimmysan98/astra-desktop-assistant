"""Exercise UI Automation on our own invisible, non-activating Windows controls.

No global input or foreground inspection. The selection test supplies our child
element directly so the real focused window and the clipboard are never read.
"""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def inspect_fixture(hwnd, editor, password):
    import psutil
    import win32gui as gui
    import win32process
    parent = win32process.GetWindowThreadProcessId(hwnd)[1]
    # The venv redirector on Windows can be the immediate parent.
    if (parent not in {p.pid for p in psutil.Process().parents()[:2]}
            or gui.GetClassName(hwnd) != "AstraFixtureChat" + str(parent)
            or any(gui.GetParent(handle) != hwnd for handle in (editor, password))):
        raise RuntimeError("Only this test's own window and controls can be inspected")
    area = (32, 48, 650, 440)
    from astra_assistant.app.pc_access import _automation, _selection, conversation_controls
    from astra_assistant.app.pc_messages import _prepare, Message, View
    from astra_assistant.app.pc_windows import _physical_pixels, WindowsDesktop
    from types import SimpleNamespace
    uia = _automation()
    from System import IntPtr
    with _physical_pixels(WindowsDesktop().user):
        controls = conversation_controls(hwnd, area, threading.Event())
        print("Accessible roles:", [(c.role, c.name, c.box) for c in controls])
        box, = (c for c in controls if c.value is not None)
        assert box.value == "Добрый день" and not box.focused, box
        assert all("СКРЫТО" not in c.name for c in controls)
        view = View(SimpleNamespace(area=area), controls, box)
        target, _ = _prepare(Message("send_draft", chat="Тестовый чат"), view)
        assert target == box
        assert len(view.editor_buttons({"отправить"})) == 1
        assert len(view.messages("Доброе утро")) == 1
        print("PASS | approved synthetic HWND, editor, draft, exact chat, send button and original")
        field = uia.AutomationElement.FromHandle(IntPtr(editor))
        hidden = uia.AutomationElement.FromHandle(IntPtr(password))
        assert _selection(uia, hidden, hwnd, area) == ""
        assert _selection(uia, field, -1, area) == ""
        assert _selection(uia, field, hwnd, area) == "Добрый"
        print("PASS | visible selection, different HWND and password exclusion")


def main():
    import win32api
    import win32con as w
    import win32gui as gui
    import win32process
    from astra_assistant.app.pc_windows import WindowsDesktop, _physical_pixels
    desktop = WindowsDesktop()
    with _physical_pixels(desktop.user):
        instance = win32api.GetModuleHandle(None)
        wc = gui.WNDCLASS()
        wc.hInstance = instance
        wc.lpszClassName = "AstraFixtureChat" + str(os.getpid())
        wc.lpfnWndProc = gui.DefWindowProc
        gui.RegisterClass(wc)
        area = (32, 48, 650, 440)
        hwnd = gui.CreateWindowEx(w.WS_EX_NOACTIVATE | w.WS_EX_LAYERED | w.WS_EX_TRANSPARENT | w.WS_EX_TOOLWINDOW,
                                  wc.lpszClassName, "Fixture", w.WS_POPUP, *area, 0, 0, instance, None)
        try:
            assert hwnd and not gui.IsWindowVisible(hwnd)
            assert win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
            gui.SetLayeredWindowAttributes(hwnd, 0, 0, w.LWA_ALPHA)

            def child(kind, title, rect, code, flag=0):
                return gui.CreateWindowEx(0, kind, title, w.WS_VISIBLE | w.WS_CHILD | flag, *rect,
                                          hwnd, code, instance, None)

            child("Static", "Тестовый чат", (105, 15, 200, 22), 1)
            child("Static", "Доброе утро", (280, 175, 190, 20), 2)
            child("Static", "Сообщение", (105, 341, 150, 20), 3)
            editor = child("Edit", "Добрый день", (105, 369, 392, 32), 4, w.WS_TABSTOP | w.ES_NOHIDESEL)
            child("Button", "Отправить", (510, 369, 115, 32), 5, w.WS_TABSTOP)
            password = child("Edit", "СКРЫТО", (1, 249, 100, 22), 6, w.ES_PASSWORD | w.WS_TABSTOP)
            gui.ShowWindow(hwnd, w.SW_SHOWNOACTIVATE)
            gui.UpdateWindow(hwnd)
            assert gui.GetWindowText(editor) == "Добрый день"
            gui.SendMessage(editor, w.EM_SETSEL, 0, 6)
            # Use a separate client process, like the assistant and a real messenger.
            command = [sys.executable, "-X", "utf8", __file__, "--inspect", str(hwnd), str(editor), str(password)]
            with subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8") as client:
                deadline = time.monotonic() + 30
                while client.poll() is None:
                    if time.monotonic() >= deadline:
                        client.terminate()
                        raise RuntimeError("UIA client timed out")
                    gui.PumpWaitingMessages()
                    time.sleep(.001)
                print(client.communicate()[0], end="")
                if client.returncode:
                    raise RuntimeError("The Windows accessibility check failed")
        finally:
            gui.DestroyWindow(hwnd)
            gui.UnregisterClass(wc.lpszClassName, instance)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inspect"]:
        inspect_fixture(*map(int, sys.argv[2:]))
    else:
        main()

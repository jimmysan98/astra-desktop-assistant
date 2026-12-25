"""Only used by live_bar_smoke.py --input. Never target an existing window."""
import ctypes as ct
import os
import subprocess
import sys
import time
import uuid

import psutil
import win32con as w
import win32gui as gui
import win32process


def wait_for(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := condition():
            return result
        time.sleep(.03)
    raise AssertionError("Disposable control, focus or guard unavailable")


def exercise_input(manager, rt, send, until):
    from astra_assistant.app.pc_windows import WindowsDesktop
    panel = manager.command_bar
    # Test only while the desktop is idle. Use the timestamp, never key values.
    import win32api

    def idle():
        return (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xffffffff

    wait_for(lambda: idle() > 1200, timeout=12)
    title = "Astra test " + uuid.uuid4().hex
    process = subprocess.Popen([sys.executable, __file__, "--field", title,
                                str(panel._hwnd), str(os.getpid())], creationflags=subprocess.CREATE_NO_WINDOW)
    owned = None
    try:
        host = wait_for(lambda: gui.FindWindow("Static", title))
        tid, pid = win32process.GetWindowThreadProcessId(host)
        assert pid == process.pid or psutil.Process(pid).ppid() == process.pid
        field = wait_for(lambda: gui.FindWindowEx(host, 0, "Edit", None))
        assert tuple(win32process.GetWindowThreadProcessId(field)) == (tid, pid)
        owned = host
        stages = []

        class DisposableEditor(WindowsDesktop):
            def windows(self, *, only=None):
                if only not in (None, host):
                    raise AssertionError("Outside test target")
                stages.append("window verified")
                return super().windows(only=host)

            def focus(self, hwnd, cancel, *, source=None):
                assert hwnd == host and gui.GetWindowText(hwnd) == title
                assert tuple(win32process.GetWindowThreadProcessId(hwnd)) == (tid, pid)
                stages.append("restoring focus")
                super().focus(hwnd, cancel, source=source)
                stages.append("editor focused")

            def perform(self, action, hwnd, area, cancel):
                stages.append(("field", self.field(hwnd) == field, "host", self.field(hwnd) == host))
                assert action == {"action": "type", "text": "Проверка 42"}
                assert self.foreground() == hwnd == host and self.field(hwnd) == field
                assert gui.GetWindowText(host) == title
                stages.append("input started")
                super().perform(action, hwnd, area, cancel)
                stages.append("input completed")

        rt.services.pc.driver_factory = DisposableEditor
        wait_for(lambda: manager.overlay.last_external == (host, tid, pid))
        print("PASS | foreground listener identified disposable editor", flush=True)
        # Only the editor initiates the first hand-off. If the parent also
        # activates the bar, the editor can race it and steal focus back
        # during the actual command, correctly tripping the input guard.
        wait_for(lambda: gui.GetForegroundWindow() == panel._hwnd)
        assert manager.overlay.last_external == (host, tid, pid)
        wait_for(lambda: idle() > 1200)
        assert gui.GetForegroundWindow() == panel._hwnd
        assert panel._id is None and not rt.services.pc.active
        assert panel._window.evaluate_js("document.querySelector('#stop').hidden")
        send("Напечатай «Проверка 42»")
        try:
            until(panel._window, "document.querySelector('#status').textContent === 'Готово.'", timeout=10)
        except RuntimeError:
            print("Test editor stages", stages, "foreground", gui.GetForegroundWindow() == host, flush=True)
            raise
        assert gui.GetForegroundWindow() == host and gui.GetWindowText(host) == title
        buf = ct.create_unicode_buffer(80)
        gui.SendMessage(field, w.WM_GETTEXT, len(buf), ct.addressof(buf))
        assert buf.value == "Проверка 42"
        print("PASS | physical WebView focus -> previous app -> UI Automation -> Unicode input", flush=True)
    finally:
        if owned and gui.IsWindow(owned) and gui.GetWindowText(owned) == title:
            gui.PostMessage(owned, w.WM_CLOSE, 0, 0)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            # The helper also has its own time limit if its HWND was never created.
            process.terminate()


def run_editor(title, panel, parent):
    """Hand focus back from this test program to the calling WebView, like a user clicking its field."""
    assert gui.GetWindowText(panel) == "Астра · Команды"
    assert win32process.GetWindowThreadProcessId(panel)[1] == parent
    assert parent in {p.pid for p in psutil.Process().parents()[:2]}
    host = gui.CreateWindowEx(0, "Static", title, w.WS_OVERLAPPEDWINDOW, 20, 20, 330, 110, 0, 0, 0, None)
    field = gui.CreateWindowEx(w.WS_EX_CLIENTEDGE, "Edit", "", w.WS_CHILD | w.WS_VISIBLE | w.ES_AUTOHSCROLL,
                               10, 10, 290, 32, host, 0, 0, None)
    gui.ShowWindow(host, w.SW_SHOWNORMAL)
    gui.SetFocus(field)
    print("Disposable control has foreground", gui.GetForegroundWindow() == host, flush=True)
    start = time.monotonic()
    handed_off = False
    while gui.IsWindow(host) and time.monotonic() - start < 25:
        gui.PumpWaitingMessages()
        # A raw Static host has no WM_ACTIVATE implementation that returns
        # focus to its edit child. Do what a real editor does here.
        if gui.GetForegroundWindow() == host and gui.GetFocus() != field:
            gui.SetFocus(field)
        if not handed_off and gui.GetForegroundWindow() == host:
            assert win32process.GetWindowThreadProcessId(panel)[1] == parent
            gui.SetForegroundWindow(panel)
            print("Foreground handed back", gui.GetForegroundWindow() == panel, flush=True)
            handed_off = True
        time.sleep(.005)


if __name__ == "__main__" and sys.argv[1:2] == ["--field"]:
    run_editor(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))

"""Read our own synthetic HTML chat via Windows UI Automation. Never inject input."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
_NAME = "Astra Web Chat Fixture "
_HTML = """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>body{font:18px Arial;color:black}h2{position:absolute;left:12%;top:3%}
p{position:absolute;right:25%;top:45%}#box{position:absolute;left:12%;width:62%;bottom:8%;height:44px}
#submit{position:absolute;bottom:8%;right:6%;height:44px}input{position:absolute;top:30%}
#sent{top:62%}#menu,#confirm{position:absolute;left:18%;top:56%}</style>
<h2>Тестовый чат</h2><p id="old">Доброе утро</p><p id="sent"></p>
<input type="password" value="СКРЫТО" aria-label="Секрет">
<div id="box" role="textbox" contenteditable="true" aria-label="Написать сообщение">Добрый день</div>
<button id="submit">Отправить</button>
<div id="menu" hidden><button>Изменить</button><button>Удалить</button></div>
<div id="confirm" hidden><span>Удалить это сообщение?</span><button>Удалить</button><button>Отмена</button></div>
</html>"""


def inspect_webview(hwnd):
    import psutil
    import win32gui as gui
    import win32process
    from astra_assistant.app.pc_access import conversation_controls
    from astra_assistant.app.pc_messages import _prepare, Message, View
    from astra_assistant.app.pc_windows import _physical_pixels, WindowsDesktop

    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    if pid not in {p.pid for p in psutil.Process().parents()[:2]} or gui.GetWindowText(hwnd) != _NAME + str(pid):
        raise RuntimeError("Expected only our own WebView2 test surface")
    desktop = WindowsDesktop()
    with _physical_pixels(desktop.user):
        area = desktop.area(hwnd)
        for _ in range(10):
            controls = conversation_controls(hwnd, area, threading.Event())
            if any(c.value is not None for c in controls):
                break
            time.sleep(.15)
        print("Accessible controls", [(c.role, c.name, c.box, c.value) for c in controls])
        field, = (c for c in controls if c.value is not None)
        assert field.value == "Добрый день", field
        assert not any("СКРЫТО" in c.name for c in controls)
        view = View(SimpleNamespace(area=area), controls, field)
        target, _ = _prepare(Message("send_draft", chat="Тестовый чат"), view)
        assert target == field and len(view.editor_buttons({"отправить"})) == 1
        assert len(view.messages("Доброе утро")) == 1
        second = conversation_controls(hwnd, area, threading.Event())
        assert field in second
        print("PASS | real WebView2, accessible contenteditable, stable control identity and exact message")


class Fixture:
    """Real UIA reads, simulated focus and local DOM changes on the invisible test page."""

    def __init__(self, window, hwnd):
        import win32gui
        from astra_assistant.app.pc_windows import WindowsDesktop
        self.page, self.hwnd = window, hwnd
        self.desktop = WindowsDesktop()
        self.area = self.desktop.area
        self.focused = self.selection = False
        self.operations = []
        assert win32gui.GetWindowText(hwnd) == _NAME + str(os.getpid())

    def windows(self):
        return [dict(id=self.hwnd, title="Тестовый чат", app="fixture.exe")]

    def check(self, hwnd, cancel):
        import win32process
        assert hwnd == self.hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
        assert not cancel.is_set()

    focus = check

    def begin_task(self, ids, cancel):
        assert ids == (self.hwnd,)
        self.check(self.hwnd, cancel)

    def watch(self, cancel):
        return nullcontext()

    def field(self, hwnd):
        return hwnd

    def capture(self, hwnd, cancel):
        # Pixels are tested separately by window_capture_smoke. Never read the desktop.
        from PIL import Image
        self.check(hwnd, cancel)
        area = self.area(hwnd)
        return Image.new("RGB", area[2:], "white"), area

    def conversation_controls(self, hwnd, cancel):
        from astra_assistant.app.pc_access import conversation_controls
        from astra_assistant.app.pc_windows import _physical_pixels
        self.check(hwnd, cancel)
        with _physical_pixels(self.desktop.user):
            found = conversation_controls(hwnd, self.area(hwnd), cancel)
        # WS_EX_NOACTIVATE prevents us from stealing the user's keyboard focus.
        return [replace(c, focused=self.focused) if c.value is not None else c for c in found]

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.operations.append(action)
        if "x" in action:
            controls = self.conversation_controls(hwnd, cancel)
            target, = [c for c in controls if c.centre == (action["x"], action["y"])]
            if target.value is not None:
                self.focused = True
                return
            if action["action"] == "right_click":
                assert target.name in {"Доброе утро", "Добрый вечер"}
                self.focused = False
                script = "menu.hidden=false"
            elif target.name == "Изменить":
                self.focused = True
                script = "menu.hidden=true;box.textContent=old.textContent;submit.textContent='Сохранить'"
            elif target.name == "Сохранить":
                script = "old.textContent=box.textContent;box.textContent='';submit.textContent='Отправить'"
            elif target.name == "Отправить":
                script = "sent.textContent=box.textContent;box.textContent=''"
            elif target.name == "Удалить":
                script = """if(!menu.hidden){menu.hidden=true;confirmBox.hidden=false}
                            else if(!confirmBox.hidden){confirmBox.hidden=true;old.textContent=''}"""
            else:
                raise AssertionError(target)
        elif action.get("keys") == ["ctrl", "a"]:
            self.selection = True
            return
        elif action.get("keys") == ["backspace"] and self.selection:
            script = "box.textContent=''"
        elif action["action"] == "type":
            script = "box.textContent" + ("=" if self.selection else "+=") + json.dumps(action["text"])
        else:
            raise AssertionError(action)
        self.selection = False
        self.page.evaluate_js("""(() => {
            const [box,old,sent,submit,menu,confirmBox] =
              ['box','old','sent','submit','menu','confirm'].map(id => document.getElementById(id));
            """ + script + ";return true})()")


async def exercise(window, hwnd):
    from astra_assistant.app.pc_control import PCControl
    controller = PCControl()
    driver = Fixture(window, hwnd)
    controller.driver_factory = lambda: driver
    services = SimpleNamespace(thread_id="fixture", _command_for=lambda _: None)
    reviews = []
    def emit(kind, **msg):
        if kind == "pc.review":
            assert not msg["cloud"] and msg["messageAction"] and len(msg["windows"]) == 1
            reviews.append(msg["preview"])
            assert controller.resolve(msg["token"], 0)
    for command, expected in [
        ("Измени черновик на «План»", "проверен"),
        ("Очисти черновик", "очищен"),
        ("Напиши сообщение в чат «Тестовый чат»: Привет", "проверен"),
        ("Отправь черновик", "появилось"),
        ("Отправь сообщение в чат «Тестовый чат»: Ещё одно", "появилось"),
        ("Измени отправленное сообщение «Доброе утро» на «Добрый вечер»", "исправленное"),
        ("Удали отправленное сообщение «Добрый вечер»", "исчезло"),
    ]:
        reviews.clear()
        result = await controller.run(command, services, "fixture", emit)
        print(command, result, flush=True)
        assert expected in result and reviews == [False, True], (command, result, driver.operations)
    assert window.evaluate_js("['box','old','sent'].map(id=>document.getElementById(id).textContent)") == [
        "", "", "Ещё одно"]
    print("PASS | 7 local operations with real WebView2 UIA reads, simulated input and focus")


def main():
    import webview
    import win32con as w
    import win32gui as gui
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        "--disable-background-networking --disable-sync --disable-extensions --no-proxy-server "
        "--host-resolver-rules=\"MAP * ~NOTFOUND\" --force-renderer-accessibility")
    done = []
    window = webview.create_window(_NAME + str(os.getpid()), html=_HTML, hidden=True, focus=False,
                                   width=800, height=550, x=32, y=48)

    def test():
        try:
            assert window.events.loaded.wait(15)
            hwnd = window.native.Handle.ToInt64()
            if gui.IsWindowVisible(hwnd):
                raise RuntimeError("Test must be hidden before setting transparency")
            styles = w.WS_EX_NOACTIVATE | w.WS_EX_LAYERED | w.WS_EX_TRANSPARENT | w.WS_EX_TOOLWINDOW
            gui.SetWindowLong(hwnd, w.GWL_EXSTYLE, gui.GetWindowLong(hwnd, w.GWL_EXSTYLE) | styles)
            gui.SetLayeredWindowAttributes(hwnd, 0, 0, w.LWA_ALPHA)
            gui.ShowWindow(hwnd, w.SW_SHOWNOACTIVATE)
            gui.UpdateWindow(hwnd)
            assert window.evaluate_js("document.getElementById('box').innerText") == "Добрый день"
            client = subprocess.run([sys.executable, "-X", "utf8", __file__, "--inspect", str(hwnd)],
                                    creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=30, text=True, encoding="utf-8")
            print(client.stdout, end="")
            if not client.returncode:
                asyncio.run(exercise(window, hwnd))
            done.append(client.returncode)
        finally:
            window.destroy()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        webview.start(test, private_mode=True, storage_path=tmp)
    assert done == [0], done


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inspect"]:
        inspect_webview(int(sys.argv[2]))
    else:
        main()

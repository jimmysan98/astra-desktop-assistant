r"""Opt-in, interactive Windows test. Opens Calculator, a temporary Notepad tab
and a local Edge app in a disposable profile. No microphone, cloud or SendInput.

Run with .venv\Scripts\python.exe -X utf8 scripts\independent_input_smoke.py
Use --edge-repeat to exercise only the order form with ten distinct inputs.
Leave the pointer still during measurement. Only the harness' own test windows
are eligible. The multi-window planner is scripted, all desktop I/O is real.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, ExitStack
import ctypes as ct
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch
import uuid

import psutil
import win32api as api
import win32con as w
import win32gui as gui
import win32process

os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import pc_control, pc_vision
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.pc_control import PCControl
from astra_assistant.app.pc_independent import _automation, _client, _Editor, _message, _pattern, _NOT_ENABLED
from astra_assistant.app.pc_windows import WindowsDesktop, _physical_pixels, _ThreadInfo

SYSTEM = Path(api.GetSystemDirectory())
ORIGINAL = "Астра заголовок\nНовая строка\n"
TYPED = "План 🐾\nГотово"
OWNED = {}
FORM = """<!doctype html><html lang=ru><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>{}</title><style>body{{margin:60px}} body,input,button{{font:20px Segoe UI}}
input{{width:140px}} button{{padding:4px 12px}}</style><h2>Стоимость заказа</h2>
<label>Цена <input aria-label="Цена" id="price" value="25"></label>
<label>Количество <input aria-label="Количество" id="qty" value="3"></label>
<button id="compute" onclick="total.innerText=price.value*qty.value">Посчитать</button>
<p>Итого <strong id="total">0</strong></p>
<label>Проверка защиты <input aria-label="Проверка защиты" id="masked" type="password"
  autocomplete="off" oninput="document.getElementById('status').innerText='Ошибка ввода'"></label>
<span id="status">Поле пустое</span>
<p style="margin-top:1700px">Конец страницы</p></html>"""


def wait_for(read, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("Test window or expected application result did not appear")


def pid(hwnd):
    return win32process.GetWindowThreadProcessId(hwnd)[1]


def identity(hwnd):
    return pid(hwnd), gui.GetWindowText(hwnd).strip().removeprefix("*").strip()


def find_window(predicate):
    matches = []

    def collect(h, _):
        try:
            if gui.IsWindowVisible(h) and predicate(h):
                matches.append(h)
        except (gui.error, psutil.Error):
            pass
    gui.EnumWindows(collect, None)
    if len(matches) > 1:
        raise AssertionError("Ambiguous test window")
    return matches[0] if matches else None


def by_id(root, name):
    u = _automation()
    with _client() as client:
        return root.FindFirst(u.TreeScope_Descendants, client.CreatePropertyCondition(
            u.UIA_AutomationIdPropertyId, name))


@contextmanager
def calculator():
    before = set(psutil.pids())
    if any(p.info["name"].lower() == "calculatorapp.exe" for p in psutil.process_iter(["name"]) if p.info["name"]):
        raise RuntimeError("Calculator is already running. Existing sessions are never used.")

    def ours(h):
        if gui.GetClassName(h) != "ApplicationFrameWindow":
            return False
        child = gui.FindWindowEx(h, 0, "Windows.UI.Core.CoreWindow", None)
        return child and pid(child) not in before and psutil.Process(pid(child)).name().lower() == "calculatorapp.exe"

    subprocess.Popen([str(SYSTEM / "calc.exe")])
    h = wait_for(lambda: find_window(ours))
    try:
        OWNED[h] = identity(h)
        yield h
    finally:
        if gui.IsWindow(h) and ours(h):
            gui.PostMessage(h, w.WM_CLOSE, 0, 0)


@contextmanager
def edge(folder):
    name = "Astra Form " + uuid.uuid4().hex
    page = folder / "local.html"
    page.write_text(FORM.format(name), encoding="utf-8")
    exe = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe"
    subprocess.Popen([str(exe), "--no-first-run", "--no-default-browser-check", "--disable-sync",
                      "--disable-background-networking", "--disable-component-update", "--disable-extensions",
                      "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND", "--force-renderer-accessibility",
                      "--user-data-dir=" + str(folder / "profile"), "--app=" + page.as_uri()])
    h = wait_for(lambda: find_window(lambda x: name in gui.GetWindowText(x)
                                    and psutil.Process(pid(x)).name().lower() == "msedge.exe"))
    owner = pid(h)
    try:
        OWNED[h] = identity(h)
        yield h
    finally:
        if gui.IsWindow(h) and pid(h) == owner and name in gui.GetWindowText(h):
            gui.PostMessage(h, w.WM_CLOSE, 0, 0)
            wait_for(lambda: not gui.IsWindow(h), 5)


@contextmanager
def notepad(folder):
    path = folder / ("astra-" + uuid.uuid4().hex[:12] + ".txt")
    path.write_text(ORIGINAL, encoding="utf-8")
    subprocess.Popen([str(SYSTEM / "notepad.exe"), str(path)])
    h = wait_for(lambda: find_window(lambda x: path.name in gui.GetWindowText(x)
                                    and psutil.Process(pid(x)).name().lower() == "notepad.exe"))
    owner = pid(h)
    OWNED[h] = identity(h)
    time.sleep(.6)
    with _client() as client:
        desk = WindowsDesktop()
        assert desk.windows(only=h)
        desk.use_independent_input([h])
        fields = list(desk.independent._targets(client, h, desk.area(h), threading.Event()))
        target, = [t for t in fields if t.native]
        editor = _Editor(target)
        assert editor.read()[0] == ORIGINAL
        try:
            yield h, editor
        finally:
            # Only this exact temporary tab. Never close another tab or the host.
            def ours():
                return (gui.IsWindow(h) and pid(h) == owner and path.name in gui.GetWindowText(h)
                        and gui.IsWindowVisible(target.native) and gui.IsChild(h, target.native))
            if ours():
                # Classic Edit toggles just the last change on EM_UNDO. Restore
                # only known fixture states. Never discard an unrecognized edit.
                value, _ = editor.read()
                if value not in (ORIGINAL, "План 🐾", "План 🐾\n", TYPED):
                    raise RuntimeError("Test document changed externally. Leaving it open.")
                if value != ORIGINAL:
                    assert ours()
                    _message(target.native, w.EM_SETSEL, 0, -1)
                    assert ours() and editor.read() == (value, (0, len(value)))
                    _message(target.native, w.EM_REPLACESEL, 0, ORIGINAL.replace("\n", editor.separator))
                    assert ours() and editor.read()[0] == ORIGINAL
                    _message(target.native, w.EM_SETMODIFY, 0, 0)
                    assert not _message(target.native, w.EM_GETMODIFY)
                assert ours() and editor.read()[0] == ORIGINAL
                root = client.ElementFromHandle(h)
                u = _automation()
                tabs = root.FindAll(u.TreeScope_Descendants,
                                    client.CreatePropertyCondition(u.UIA_ControlTypePropertyId, u.UIA_TabItemControlTypeId))
                if not tabs.Length and ours():
                    gui.PostMessage(h, w.WM_CLOSE, 0, 0)
                for i in range(tabs.Length):
                    tab = tabs.GetElement(i)
                    if path.name in tab.CurrentName and ours():
                        close = by_id(tab, "CloseButton")
                        close.GetCurrentPattern(u.UIA_InvokePatternId).QueryInterface(u.IUIAutomationInvokePattern).Invoke()
                        break
                wait_for(lambda: not gui.IsWindow(h) or path.name not in gui.GetWindowText(h), 3)


def typing_window(title):
    """A disposable foreground control. All simulated user typing stays here."""
    host = gui.CreateWindowEx(0, "Static", title, w.WS_OVERLAPPEDWINDOW, 20, 20, 330, 110,
                              0, 0, 0, None)
    field = gui.CreateWindowEx(w.WS_EX_CLIENTEDGE, "Edit", "", w.WS_CHILD | w.WS_VISIBLE | w.ES_AUTOHSCROLL,
                               10, 10, 290, 32, host, 0, 0, None)
    gui.ShowWindow(host, w.SW_SHOWNORMAL)
    gui.SetFocus(field)
    deadline = time.monotonic() + 180
    while gui.IsWindow(host) and time.monotonic() < deadline:
        gui.PumpWaitingMessages()
        time.sleep(.005)


@contextmanager
def monitor():
    """Sample focus and clipboard sequence only. Never read the system clipboard."""
    title = "Astra test " + uuid.uuid4().hex
    proc = subprocess.Popen([sys.executable, __file__, "--typing-window", title])
    def ours(h):
        if gui.GetClassName(h) != "Static" or gui.GetWindowText(h) != title:
            return False
        # The Windows venv launcher can spawn a second python.exe.
        return pid(h) == proc.pid or psutil.Process(pid(h)).ppid() == proc.pid
    try:
        host = wait_for(lambda: find_window(ours))
        owner = pid(host)
        field = wait_for(lambda: gui.FindWindowEx(host, 0, "Edit", None))

        def state():
            info = _ThreadInfo(size=ct.sizeof(_ThreadInfo))
            ct.windll.user32.GetGUIThreadInfo(0, ct.byref(info))
            return (gui.GetForegroundWindow(), info.focus, api.GetCursorPos(),
                    ct.windll.user32.GetClipboardSequenceNumber())

        wait_for(lambda: state()[:2] == (host, field))
        time.sleep(.35)
        initial = state()
        assert initial[:2] == (host, field)
        # If somebody uses the desktop mid-run, distinguish outside activity
        # from a target taking focus. Record no keys, titles, or pointer paths.
        last_input = (ct.c_uint32 * 2)(8, 0)
        assert ct.windll.user32.GetLastInputInfo(ct.byref(last_input))
        initial_input = last_input[1]
        stop = threading.Event()
        changes = set()
        other_focus = set()
        samples = 0
        typed = []
        phrase = "Работаю в своём окне. "
        indicators = set()

        def overlay(h, _):
            if pid(h) == os.getpid() and gui.IsWindowVisible(h) and gui.GetClassName(h) == "Static":
                style = gui.GetWindowLong(h, w.GWL_EXSTYLE)
                required = w.WS_EX_NOACTIVATE | w.WS_EX_TRANSPARENT | w.WS_EX_LAYERED
                if style & required == required:
                    indicators.add(h)

        def sample():
            nonlocal samples
            while not stop.wait(.005):
                samples += 1
                current = state()
                if current[0] != host:
                    if current[0] in OWNED:
                        other_focus.add("granted window")
                    elif current[0] and pid(current[0]) == os.getpid():
                        other_focus.add("controller")
                    else:
                        other_focus.add("outside or no foreground")
                for name, a, b in zip(("foreground", "keyboard focus", "cursor", "clipboard"), initial, current):
                    if a != b:
                        changes.add(name)
                if samples % 4 == 0:
                    try:
                        gui.EnumWindows(overlay, None)
                    except gui.error:
                        pass  # the short-lived pointer was already gone
                if samples % 10 == 0 and not changes:
                    if not gui.IsChild(host, field) or pid(field) != owner:
                        changes.add("test window closed")
                        break
                    char = phrase[len(typed) % len(phrase)]
                    gui.PostMessage(field, w.WM_CHAR, ord(char), 1)
                    typed.append(char)

        thread = threading.Thread(target=sample, daemon=True)
        thread.start()
        try:
            yield host
        finally:
            stop.set()
            thread.join()
        if changes:
            assert ct.windll.user32.GetLastInputInfo(ct.byref(last_input))
            print("Focus changes:", sorted(other_focus), "Desktop input timestamp changed:",
                  last_input[1] != initial_input, flush=True)
        assert state() == initial and samples > 0 and not changes, changes
        assert len(typed) >= 10 and pid(field) == owner and gui.IsChild(host, field)
        wait_for(lambda: _message(field, w.WM_GETTEXTLENGTH) == len(typed), 2)
        buffer = ct.create_unicode_buffer(len(typed) + 1)
        _message(field, w.WM_GETTEXT, len(buffer), ct.addressof(buffer))
        assert buffer.value == "".join(typed)
        assert indicators, "No visible click-through indicator over a test window"
        assert not any(gui.IsWindow(h) and pid(h) == os.getpid() for h in indicators)
        print(f"PASS | {len(indicators)} transient click-through indicators and {len(typed)} concurrent test characters")
        print(f"PASS | foreground, keyboard focus, system pointer and clipboard unchanged in {samples} samples")
    finally:
        if proc.poll() is None:
            h = find_window(ours)
            if h:
                gui.PostMessage(h, w.WM_CLOSE, 0, 0)
                proc.wait(5)


class TestWindows(WindowsDesktop):
    """Constrain discovery to exact test handles, keep all product checks."""
    def __init__(self, ids):
        super().__init__()
        self.ids = ids
        self.input.perform = self.forbid

    @staticmethod
    def forbid(*_):
        raise AssertionError("System input requested!")

    def perform(self, action, hwnd, area, cancel):
        try:
            return super().perform(action, hwnd, area, cancel)
        except Exception as failure:
            # Trace the failing operation without ever logging a control value.
            cause = failure.__context__ or failure
            frames = traceback.extract_tb(cause.__traceback__)
            location = " > ".join(f"{f.name}:{f.lineno}" for f in frames if "pc_independent" in f.filename)
            print("Refused", action["action"], type(cause).__name__,
                  getattr(cause, "hresult", ""), location, flush=True)
            raise

    def windows(self, *, only=None):
        assert only is None
        rows, targets, hosted = [], {}, {}
        for h in self.ids:
            if identity(h) != OWNED[h]:
                raise RuntimeError("Test window or selected tab changed")
            rows.extend(super().windows(only=h))
            if identity(h) != OWNED[h] or self.targets[h][3].removeprefix("*").strip() != OWNED[h][1]:
                raise RuntimeError("Test window or selected tab changed during discovery")
            targets.update(self.targets)
            hosted.update(self._hosted)
        self.targets, self._hosted = targets, hosted
        assert tuple(r["id"] for r in rows) == self.ids
        return rows


async def run(ids, request, plan=None, *, reject=None, allow_unavailable=False):
    controller = PCControl()
    desktop = TestWindows(ids)
    controller.driver_factory = lambda: desktop
    bridge = DesktopAPI()
    calls = []

    async def stream(**kwargs):
        assert plan and kwargs["pc_mode"]
        system, message = kwargs["messages"]
        assert "отдельный ввод" in system["content"] and message["images"][0].startswith(b"\xff\xd8")
        data = json.loads(message["content"])
        calls.append(data["current_window"])
        step = plan[len(calls)-1]
        if (step["action"] == "done" and os.environ.get("ASTRA_SAVE_TEST_FORM") == "1"
                and data["current_window"] == 2 and identity(ids[1]) == OWNED[ids[1]]
                and "Astra Form " in OWNED[ids[1]][1]):
            shots = Path(__file__).resolve().parents[1] / "build" / "pc12-shots"
            shots.mkdir(parents=True, exist_ok=True)
            (shots / "pc12-form.jpg").write_bytes(message["images"][0])
        yield json.dumps(step, ensure_ascii=False)

    svc = SimpleNamespace(pc=controller, thread_id="test", _command_for=lambda _: None,
                          profile=dict(provider="openai", model="local-script"),
                          cloud=SimpleNamespace(stream=stream), keys=SimpleNamespace(require=lambda _: "fixture"))
    bridge._runtime = SimpleNamespace(services=svc)
    reviews = []

    def emit(kind, **data):
        if kind == "pc.review":
            assert data.get("inputChoice") and len(data["windows"]) == len(ids) and not reviews
            reviews.append(True)
            if plan:
                assert bridge.start_pc_task(data["token"], list(range(len(ids))), True)
            else:
                assert bridge.resolve_pc_review(data["token"], 0, True)

    # The only step generator is the in-process stub. Keep the rest of Astra
    # locked offline, including during automatic transfer between test windows.
    with ExitStack() as mock_model:
        if plan:
            mock_model.enter_context(patch.object(pc_control, "offline", return_value=False))
            mock_model.enter_context(patch.object(pc_vision, "offline", return_value=False))
        result = await controller.run(request, svc, "test", emit)
    print(request[:36], "→", result, flush=True)
    assert reviews and desktop.independent and not controller.active
    if allow_unavailable and result == _NOT_ENABLED:
        return None
    if reject:
        assert reject in result, result
    elif plan:
        assert calls == [1] + [2] * (len(plan)-1) and result.endswith(plan[-1]["text"]), (result, calls)
    else:
        assert result == "Готово." or result.startswith("Выполнено действий"), result
    return desktop


def pos(hwnd, element):
    x, y, *_ = WindowsDesktop().area(hwnd)
    r = element.CurrentBoundingRectangle
    return ((r.left + r.right) // 2 - x, (r.top + r.bottom) // 2 - y)


def click(h, root, name):
    x, y = pos(h, by_id(root, name))
    assert x >= 0 and y >= 0
    return f"кликни {x} {y}"


async def order(web, page, client, price, quantity):
    commands = [click(web, page, "price"), "нажми Ctrl+A", f"напечатай «{price}»",
                click(web, page, "qty"), "нажми Ctrl+A", f"напечатай «{quantity}»", click(web, page, "compute")]
    try:
        await run((web,), "Серия: " + "; ".join(commands))
    except AssertionError:
        await asyncio.sleep(2)
        if identity(web) == OWNED[web]:
            for element, value in (("price", price), ("qty", quantity)):
                confirmed = _pattern(by_id(page, element), "Value").CurrentValue == str(value)
                print("Confirmed after delay", element, confirmed, flush=True)
        raise
    expected = str(price * quantity)
    u = _automation()
    wait_for(lambda: page.FindFirst(u.TreeScope_Descendants, client.CreatePropertyCondition(
        u.UIA_NamePropertyId, expected)))
    print(f"PASS | Edge local order form {price} × {quantity} = {expected}", flush=True)


async def repeated_orders():
    with ExitStack() as stack:
        stack.enter_context(_physical_pixels(WindowsDesktop().user))
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        web = stack.enter_context(edge(folder))
        client = stack.enter_context(_client())
        page = client.ElementFromHandle(web)
        wait_for(lambda: by_id(page, "compute"))
        stack.enter_context(monitor())
        for i in range(10):
            await order(web, page, client, 111 + 7*i, i + 4)


def word_box(hwnd, editor, word):
    # Respect the actual font, zoom, wrapping, tab strip and display scale.
    root = _pattern(editor.target.element, "Text").DocumentRange
    match = root.FindText(word, False, False)
    x, y, width, height = match.GetBoundingRectangles()
    left, top, *_ = WindowsDesktop().area(hwnd)
    return round(x - left), round(y - top + height / 2), round(width)


async def main():
    with ExitStack() as stack:
        stack.enter_context(_physical_pixels(WindowsDesktop().user))
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        calc = stack.enter_context(calculator())
        note, editor = stack.enter_context(notepad(folder))
        web = stack.enter_context(edge(folder))
        client = stack.enter_context(_client())
        c, page = (client.ElementFromHandle(h) for h in (calc, web))
        wait_for(lambda: by_id(c, "num7Button") and by_id(c, "CalculatorResults"))
        wait_for(lambda: by_id(page, "compute"))
        stack.enter_context(monitor())

        keys = ("num7Button", "multiplyButton", "num6Button", "equalButton")
        await run((calc,), "В окне Калькулятор серия: " + "; ".join(click(calc, c, k) for k in keys))
        value = wait_for(lambda: re.search(r"\b42\b", by_id(c, "CalculatorResults").CurrentName))[0]
        print("PASS | Calculator 7 × 6 =", value)

        # Use the second word. Windows can restore the first column just
        # beyond the monitor edge. Never send a point outside the crop.
        word = "заголовок"
        x, y, width = word_box(note, editor, word)
        assert x >= 0 and y >= 0 and width > 4
        await run((note,), f"Двойной клик {x + width // 2} {y}")
        start = ORIGINAL.index(word)
        assert editor.read()[1] == (start, start + len(word)), editor.read()[1]
        word = "строка"
        x, y, width = word_box(note, editor, word)
        assert x >= 0 and y >= 0 and width > 4
        await run((note,), f"Перетащи {x+1} {y} в {x+width-1} {y}")
        a, b = editor.read()[1]
        assert b > a and ORIGINAL[a:b].strip() == word
        await run((note,), "В окне Блокнот серия: нажми ctrl+a; напечатай «План 🐾»; нажми Enter; "
                           "напечатай «Готово»; нажми ctrl+home; нажми shift+right")
        assert editor.read() == (TYPED, (0, 1))
        print("PASS | Notepad selection, Cyrillic, emoji, newline, navigation and drag")

        u = _automation()

        def result(label):
            return page.FindFirst(u.TreeScope_Descendants, client.CreatePropertyCondition(u.UIA_NamePropertyId, label))

        await run((web,), "Напечатай «Тест»", reject="однозначно выбрать поле")
        await run((web,), "Серия: " + click(web, page, "masked") + "; напечатай «Тест»",
                  reject="не поддерживает это действие в фоновом режиме")
        assert result("Поле пустое") and not result("Ошибка ввода")
        print("PASS | Edge refused ambiguous input and password field, no system input fallback")

        await order(web, page, client, 137, 8)
        x, y = pos(web, by_id(page, "qty"))
        bx, by = pos(web, by_id(page, "compute"))
        await run((calc, web), "Задача: перенеси результат в количество и пересчитай", [
            dict(action="switch", window=2, note=value), dict(action="click", x=x, y=y),
            dict(action="key", keys=["ctrl", "a"]), dict(action="type", text=value),
            dict(action="click", x=bx, y=by), dict(action="done", text="Расчёт завершён.")])
        wait_for(lambda: result("5754"))
        print("PASS | Scripted planner, actual window captures and transfer 137 × 42 = 5754")
        before = by_id(page, "price").CurrentBoundingRectangle.top
        try:
            await run((web,), "Прокрути вниз на 2")
        except AssertionError:
            # Distinguish a delayed accessibility event from a dropped wheel.
            # Do not dispatch the event a second time.
            time.sleep(1.5)
            changed = by_id(page, "price").CurrentBoundingRectangle.top < before
            print("Edge scrolled after collection timeout:", changed, flush=True)
            raise
        wait_for(lambda: by_id(page, "price").CurrentBoundingRectangle.top < before)
        print("PASS | Edge wheel")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--typing-window":
        typing_window(sys.argv[2])
    elif sys.argv[1:] == ["--edge-repeat"]:
        asyncio.run(repeated_orders())
    else:
        asyncio.run(main())

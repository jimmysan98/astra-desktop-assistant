"""Private input must never activate a target or fall back to the global queue."""
import asyncio
from contextlib import nullcontext
import ctypes as ct
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from .test_pc_control import case, enable_cloud
from .test_google_pc_safety import FakeWin32Env, _FakeWindowState
from astra_assistant.app import pc_independent as private, pc_windows, pc_win_input
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pc_control import STOPPED


@pytest.fixture
def env(monkeypatch):
    env = FakeWin32Env()
    env.install_patches(monkeypatch)
    for i in range(1, 4):
        env.add_window(_FakeWindowState(i, "Окно " + str(i), f"test{i}.exe", tid=5000+i, pid=6000+i),
                       foreground=i == 3)
    env.user.SetTimer = lambda *_: 1
    env.user.KillTimer = lambda *_: None
    env.user.GetForegroundWindow = env.gui.GetForegroundWindow
    env.driver = env.make_desktop()
    env.cursor = Mock()
    monkeypatch.setattr(private, "show_cursor", env.cursor)
    monkeypatch.setattr(private, "_client", nullcontext)
    env.capture = Mock(side_effect=lambda h, w, height: Image.new("RGB", (w, height), "white"))
    monkeypatch.setattr(pc_windows, "_render_window", env.capture)
    yield env
    assert not env.hooks
    assert not any(s.startswith(("send_input", "gui.SetForegroundWindow", "gui.ShowWindowAsync"))
                   for s in env.call_log)


def approve(case, env, *, automatic=False):
    case.pc.driver_factory = lambda: env.driver

    def choose(msg):
        token = msg["token"]
        if msg["preview"]:
            assert "inputChoice" not in msg and msg["independent"]
            assert not case.api.resolve_pc_review(token, 0, True)
            return 0
        assert msg["inputChoice"] is True
        for bad in (None, 1, "true", [], {}):
            assert not case.api.resolve_pc_review(token, 0, bad)
            assert not case.api.start_pc_task(token, [0], bad)
        if automatic:
            assert not case.api.start_pc_task(token, [0, 3], True)
            assert case.api.start_pc_task(token, [0, 1], True)
        else:
            assert case.api.resolve_pc_review(token, 0, True)
        assert not case.api.resolve_pc_review(token, 1, False)
        return "wait"
    case.decide = choose


@pytest.mark.parametrize("container", [tuple, list])
def test_own_cursor_keeps_focus_and_ignores_unrelated_input(case, env, container):
    ids = env.process.GetWindowThreadProcessId
    env.process.GetWindowThreadProcessId = lambda h: container(ids(h))
    env.held_vks.update((1, 16, 17, 65))
    env.cursor_pos = (555, 600)

    def move(hwnd, point, cancel, **kwargs):
        assert list(env.hooks) == [13]
        env.inject_hook_event("key", injected=False, tag=0)
        assert not cancel.is_set()
        assert hwnd == 1 and point == (107, 138)

    env.cursor.side_effect = move
    approve(case, env)
    assert asyncio.run(case.send("Перемести мышь 7 8")) == "Готово."
    assert env.driver.independent.pointer == (1, (107, 138))
    assert list(env.driver.targets) == [1]
    assert env.cursor_pos == (555, 600) and env.foreground_hwnd == 3
    assert env.cursor.call_count == 1 and not env.capture.called


def test_esc_is_not_swallowed_and_no_second_action(case, env):
    def escape(*args, **kwargs):
        data = pc_win_input._KeyOrigin()
        data._unused[0] = 27
        env.hooks[13][1](0, 0x100, ct.addressof(data))
    env.cursor.side_effect = escape
    approve(case, env)
    result = asyncio.run(case.send("Серия: перемести мышь 20 30; кликни 4 5"))
    assert result == STOPPED and env.cursor.call_count == 1
    assert "hook.call_next(code=0)" in env.call_log


@pytest.mark.parametrize("chosen", [1, 2])
def test_taking_over_any_granted_window_interrupts_model_wait(case, env, monkeypatch, chosen):
    enable_cloud(case, monkeypatch)
    approve(case, env, automatic=True)
    pump = env.user.GetMessageW
    released = threading.Event()

    def tick(ptr, *args):
        result = pump(ptr, *args)
        if result:
            ptr._obj.message, ptr._obj.wParam = 0x0113, 1
        return result

    async def stall(**kwargs):
        try:
            env.foreground_hwnd = chosen
            env._msg_queue.put(1)
            await asyncio.Event().wait()
            yield "too late"
        finally:
            released.set()

    env.user.GetMessageW = tick
    case.svc.cloud.stream = stall
    async def perform():
        return await asyncio.wait_for(case.send("ПК, задача: наведи курсор на заголовок"), 1.8)
    assert asyncio.run(perform()) == STOPPED
    assert released.is_set() and not env.cursor.called and env.foreground_hwnd == chosen


@pytest.mark.parametrize("mode", ["minimize", "close", "take_over", "rename", "popup", "replace", "move"])
def test_no_input_when_grant_changes_during_pointer_feedback(case, env, mode, monkeypatch):
    def change(*args, **kwargs):
        row = env.windows[1]
        if mode == "minimize":
            row.iconic = True
        elif mode == "close":
            env.close_window(1)
        elif mode == "take_over":
            env.foreground_hwnd = 1
        elif mode == "rename":
            row.title = "Другое окно"
        elif mode == "popup":
            row.popup = 3
        elif mode == "replace":
            row.pid += 1
        elif mode == "move":
            row.client_origin = (2, 3)
    env.cursor.side_effect = change
    resolve = Mock()
    monkeypatch.setattr(private.IndependentInput, "_resolve", resolve)
    approve(case, env)
    assert asyncio.run(case.send("Кликни 70 80")) != "Готово."
    assert env.cursor.called and resolve.call_count == 1
    assert not resolve.return_value.element.mock_calls


def test_no_activation_on_unsupported_control(case, env, monkeypatch):
    monkeypatch.setattr(private.IndependentInput, "_targets", lambda *_a, **_kw: iter(()))
    approve(case, env)
    assert "в фоновом режиме" in asyncio.run(case.send("Кликни по центру окна"))
    assert env.foreground_hwnd == 3


def test_provider_disabled_after_approval_has_actionable_private_error(case, env, monkeypatch):
    class Disabled(Exception):
        hresult = -2147220992

    invoke = Mock(side_effect=Disabled("PRIVATE_PROVIDER_STRING"))
    monkeypatch.setattr(private.IndependentInput, "_perform", invoke)
    approve(case, env)
    result = asyncio.run(case.send("Кликни по центру окна"))
    assert result == private._NOT_ENABLED and "видимой" in result
    assert "PRIVATE_PROVIDER_STRING" not in str(case.turns)
    assert invoke.call_count == 1 and env.foreground_hwnd == 3


@pytest.mark.parametrize("delay,confirmed", [(1.3, True), (5, False)])
def test_browser_text_update_is_observed_not_repeated(env, monkeypatch, delay, confirmed):
    elapsed = 0.0
    cancel = threading.Event()
    def wait(interval):
        nonlocal elapsed
        elapsed += interval
        return False

    def read():
        return ("Астра" if elapsed >= delay else "план"), None

    monkeypatch.setattr(cancel, "wait", wait)
    monkeypatch.setattr(private, "time", SimpleNamespace(monotonic=lambda: elapsed))
    editor = private._Editor.__new__(private._Editor)
    editor.handle, editor.separator, editor.pattern = 0, "\n", Mock()
    editor.read = read
    operation = lambda: editor.apply("план", 0, 4, "Астра", Mock(), Mock(), cancel)
    if confirmed:
        assert operation() == (hash("Астра"), 5, 5)
    else:
        with pytest.raises(ControlError, match="не подтвердило ввод"):
            operation()
    editor.pattern.SetValue.assert_called_once_with("Астра")


@pytest.mark.parametrize("effect", ["delayed", "timeout", "opposite", "cancel", "takeover"])
def test_wheel_submitted_once_even_when_browser_repaints_late(env, monkeypatch, effect):
    import win32con as w
    monkeypatch.setattr(w, "WM_MOUSEWHEEL", 0x20a, raising=False)
    elapsed = 0.0
    cancel = threading.Event()
    def wait(seconds):
        nonlocal elapsed
        elapsed += seconds
        if effect == "cancel" and elapsed >= .2:
            cancel.set()
        return cancel.is_set()

    def guard():
        if effect == "takeover" and elapsed >= .2:
            raise ControlError("Перехват")

    class Scroll:
        CurrentVerticallyScrollable = True
        @property
        def CurrentVerticalScrollPercent(self):
            if elapsed < 1.2 or effect == "timeout":
                return 50
            return 65 if effect == "delayed" else 40

    monkeypatch.setattr(cancel, "wait", wait)
    monkeypatch.setattr(private, "time", SimpleNamespace(monotonic=lambda: elapsed))
    driver = private.IndependentInput(env.driver)
    target = private._Target(None, (1,), "Scroll", (0, 0, 80, 80), 0)
    monkeypatch.setattr(driver, "_resolve", lambda *_: target)
    monkeypatch.setattr(driver, "_verify", lambda *_: None)
    monkeypatch.setattr(private, "_pattern", lambda *_: Scroll())
    send = Mock()
    monkeypatch.setattr(private, "_message", send)
    action = dict(action="scroll", x=12, y=20, amount=-2)
    if effect == "delayed":
        driver.perform(action, 1, target.box, guard, cancel)
        assert 1.2 <= elapsed < 1.3
    else:
        with pytest.raises(InterruptedError if effect == "cancel" else ControlError):
            driver.perform(action, 1, target.box, guard, cancel)
        if effect in {"cancel", "takeover"}:
            assert elapsed < .3
        if effect == "timeout":
            assert 2 <= elapsed < 2.1
    send.assert_called_once_with(1, w.WM_MOUSEWHEEL, (-240 & 65535) << 16, 12 | (20 << 16))


@pytest.mark.parametrize("request_text", [
    "ПК, правый клик 10 20", "ПК, нажми ctrl+f", "Серия: кликни 10 20; нажми ctrl+v",
])
def test_no_implicit_downgrade_to_system_input(case, env, request_text):
    case.pc.driver_factory = lambda: env.driver
    def reject(msg):
        assert msg["inputChoice"] and msg["requiresSystemInput"]
        assert not case.api.resolve_pc_review(msg["token"], 0, True)
        return None
    case.decide = reject
    assert asyncio.run(case.send(request_text)) == STOPPED
    assert not env.driver.independent and not env.cursor.called


def test_no_guessing_between_native_and_browser_fields(env, monkeypatch):
    driver = private.IndependentInput(env.driver)
    native = private._Target(None, (1,), "Document", (0, 0, 10, 10), 7)
    browser = private._Target(None, (2,), "Edit", (10, 10, 20, 20), 0)
    monkeypatch.setattr(driver, "_targets", lambda *a, **kw: iter((native, browser)))
    def resolve(point=None):
        return driver._resolve(None, 1, (0, 0, 100, 100), threading.Event(), point, False)
    with pytest.raises(ControlError, match="однозначно"):
        resolve()
    driver._fields[1] = resolve((12, 14)).uid
    assert resolve() == browser
    driver._fields[1] = (3,)
    with pytest.raises(ControlError, match="изменилось"):
        resolve()


@pytest.mark.parametrize("changed", [("другой текст", (0, 0)), ("Астра", (1, 1))])
def test_stale_native_selection_or_value_stops_before_edit(env, monkeypatch, changed):
    driver = private.IndependentInput(env.driver)
    target = private._Target(None, (1,), "Edit", (0, 0, 50, 50), 7)
    monkeypatch.setattr(driver, "_resolve", lambda *_: target)
    monkeypatch.setattr(driver, "_verify", lambda *_: None)
    monkeypatch.setattr(private._Editor, "__init__", lambda s, t: vars(s).update(handle=7, separator="\n", newline="\n"))
    monkeypatch.setattr(private._Editor, "read", Mock(side_effect=[("Астра", (0, 0)), changed]))
    send = Mock()
    monkeypatch.setattr(private, "_message", send)
    with pytest.raises(ControlError, match="изменилось"):
        driver.perform(dict(action="type", text="я"), 1, (0, 0, 60, 60), lambda: None, threading.Event())
    assert not send.called


def test_selection_lost_after_setsel_never_reaches_replacesel(env, monkeypatch):
    import win32con as w
    monkeypatch.setattr(w, "EM_SETSEL", 0xb1, raising=False)
    monkeypatch.setattr(w, "EM_REPLACESEL", 0xc2, raising=False)
    driver = private.IndependentInput(env.driver)
    target = private._Target(None, (1,), "Edit", (0, 0, 50, 50), 7)
    monkeypatch.setattr(driver, "_resolve", lambda *_: target)
    monkeypatch.setattr(driver, "_verify", lambda *_: None)
    monkeypatch.setattr(private._Editor, "__init__", lambda s, t: vars(s).update(handle=7, separator="\n", newline="\n"))
    monkeypatch.setattr(private._Editor, "read", Mock(side_effect=[
        ("Я🐾", (0, 2)), ("Я🐾", (0, 2)), ("Я🐾", (2, 2))]))
    send = Mock()
    monkeypatch.setattr(private, "_message", send)
    with pytest.raises(ControlError, match="изменилось"):
        driver.perform(dict(action="type", text="А"), 1, (0, 0, 60, 60), lambda: None, threading.Event())
    send.assert_called_once_with(7, w.EM_SETSEL, 0, 3)


@pytest.mark.parametrize("password,locked", [(True, False), (False, True)])
def test_field_becoming_protected_is_never_read(env, monkeypatch, password, locked):
    element = SimpleNamespace(CurrentIsPassword=False)
    target = private._Target(element, (1,), "Edit", (0, 0, 50, 50), 0)
    value = SimpleNamespace(CurrentIsReadOnly=False)
    legacy = SimpleNamespace()  # access to CurrentValue would fail this test
    monkeypatch.setattr(private, "_pattern", lambda el, kind: value if kind == "Value" else legacy)
    editor = private._Editor(target)
    element.CurrentIsPassword = password
    value.CurrentIsReadOnly = locked
    with pytest.raises(ControlError, match="не поддерживает"):
        editor.read()


@pytest.mark.parametrize("change", ["password", "disabled", "moved", "replaced", "role"])
def test_stale_button_cannot_invoke_default_action(env, monkeypatch, change):
    driver = private.IndependentInput(env.driver)
    button = SimpleNamespace(CurrentIsEnabled=True, CurrentIsPassword=False, CurrentIsOffscreen=False,
                             CurrentControlType=50, GetRuntimeId=lambda: (1,),
                             CurrentBoundingRectangle=SimpleNamespace(left=0, top=0, right=50, bottom=50))
    target = private._Target(button, (1,), "Button", (0, 0, 50, 50), 0)
    monkeypatch.setattr(driver, "_resolve", lambda *_: target)
    monkeypatch.setattr(private, "_automation", lambda: SimpleNamespace(UIA_ButtonControlTypeId=50))
    pattern = Mock()
    monkeypatch.setattr(private, "_pattern", pattern)
    def change_button(*args, **kwargs):
        if change == "password":
            button.CurrentIsPassword = True
        elif change == "disabled":
            button.CurrentIsEnabled = False
        elif change == "moved":
            button.CurrentBoundingRectangle.left += 1
        elif change == "replaced":
            button.GetRuntimeId = lambda: (2,)
        else:
            button.CurrentControlType += 1
    env.cursor.side_effect = change_button
    with pytest.raises(ControlError, match="изменилось"):
        driver.perform(dict(action="click", x=12, y=10), 1, (0, 0, 60, 60), lambda: None, threading.Event())
    assert env.cursor.called and not pattern.called


def test_read_only_cannot_grant_keyboard(case, env):
    case.pc.driver_factory = lambda: env.driver
    def deny(msg):
        assert "inputChoice" not in msg
        assert not case.api.resolve_pc_review(msg["token"], 0, True)
        return None
    case.decide = deny
    assert asyncio.run(case.send("Снимок окна")) == STOPPED
    assert not env.driver.independent


@pytest.mark.parametrize("automatic", [True, False])
def test_locked_for_all_model_steps(case, env, automatic, monkeypatch):
    enable_cloud(case, monkeypatch)
    approve(case, env, automatic=automatic)
    actions = ([dict(action="switch", window=2)] if automatic else []) + [
        dict(action="move", x=20, y=30), dict(action="done", text="Проверено.")]
    case.replies = [[json.dumps(item)] for item in actions]
    assert asyncio.run(case.send("ПК, задача: Наведи курсор на заголовок")).endswith("Проверено.")
    assert env.driver.independent.pointer == ((2 if automatic else 1), (120, 160))
    assert all("отдельный ввод" in messages[0]["content"] for messages in case.calls)
    assert all("right_click" not in messages[0]["content"] and "ctrl+c" not in messages[0]["content"]
               for messages in case.calls)
    assert {call.args[0] for call in env.capture.call_args_list} == ({1, 2} if automatic else {1})
    assert env.foreground_hwnd == 3


def test_grant_is_not_reusable_and_switch_cannot_escape(env):
    driver = env.driver
    cancel = threading.Event()
    driver.windows()
    driver.use_independent_input((1,))
    driver.begin_task((1,), cancel)
    driver.capture(1, cancel)
    with pytest.raises(ControlError):
        driver.switch(1, 2, cancel)
    with pytest.raises(ControlError):
        driver.use_independent_input((3,))
    with pytest.raises(ControlError):
        driver.perform(dict(action="click", x=900, y=150), 1, driver.area(1), cancel)
    assert not env.cursor.called and driver.independent.current == 1


@pytest.mark.parametrize("chord,anchor,caret,expected", [
    ("ctrl+a", 4, 4, (0, 7, None)), ("backspace", 2, 2, (1, 2, "")),
    ("delete", 1, 1, (1, 2, "")), ("left", 1, 3, (1, 1, None)),
    ("shift+left", 4, 3, (4, 2, None)), ("shift+home", 5, 5, (5, 4, None)),
    ("ctrl+end", 0, 0, (7, 7, None)), ("ctrl+home", 4, 4, (0, 0, None)),
    ("down", 1, 1, (5, 5, None)), ("up", 6, 6, (2, 2, None)),
    ("enter", 5, 5, (5, 5, "\n")), ("space", 1, 2, (1, 2, " ")),
])
def test_keyboard(chord, anchor, caret, expected):
    action = dict(action="key", keys=chord.split("+"))
    assert private._keystroke(action, "Я😀!\nдва", anchor, caret, "\n") == expected


@pytest.mark.parametrize("chord", ["ctrl+c", "ctrl+v", "ctrl+x", "ctrl+s", "ctrl+f", "tab", "enter"])
def test_no_clipboard_shortcuts_or_single_line_submit(chord):
    with pytest.raises(ControlError):
        private._keystroke(dict(action="key", keys=chord.split("+")), "abc", 1, 2, "")


def test_utf16_and_word_boundaries():
    assert private._units("я😀") == 3
    assert private._offset("я😀!", 3) == 2
    assert private._word("план на среду", 9) == (8, 13)
    with pytest.raises(ControlError):
        private._offset("я😀!", 2)

"""Tests for Skydive hands-free voice UX, Chromium black-frame fallback, dynamic title sync, and overlay filtering."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
import pytest

from astra_assistant.app import (
    attachments,
    command_bar,
    desktop_api,
    overlay,
    pc_control,
    pc_live,
    pc_windows,
)
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pipeline import Pipeline


class _FakeSkydiveDesktop:
    def __init__(self):
        self.rows = [
            dict(id=10, pid=101, title="Start — Chrome", app="chrome.exe"),
            dict(id=20, pid=202, title="#lobby — Discord", app="discord.exe"),
        ]
        self.active = 10
        self.events = []
        self.guarded = False
        self.image = Image.new("RGB", (800, 600), "white")
        self.uia_labels = {"Поиск": (120, 90, (80, 70, 80, 40))}

    def foreground(self):
        return self.active

    def prepare_live(self, previous, cancel):
        return previous[0] if previous else self.active

    def windows(self, *, only=None):
        return [dict(r) for r in self.rows if only is None or r["id"] == only]

    @contextmanager
    def watch(self, cancel):
        assert not self.guarded
        self.guarded = True
        try:
            yield
        finally:
            self.guarded = False

    def begin_task(self, ids, cancel):
        self.focus(ids[0], cancel)

    def focus(self, hwnd, cancel, *, source=None):
        if cancel.is_set():
            raise InterruptedError
        self.active = hwnd
        self.events.append(("focus", hwnd))

    def check(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError
        if hwnd != self.active:
            raise ControlError("Окно изменилось.")

    def refresh_title(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.events.append(("refresh_title", hwnd))
        return "Updated"

    def field(self, hwnd):
        return 77

    def area(self, hwnd):
        return (0, 0, 800, 600)

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        return self.image.copy(), self.area(hwnd)

    def find_label(self, hwnd, label, cancel):
        self.check(hwnd, cancel)
        return self.uia_labels.get(label)

    def point(self, hwnd, pt, cancel, *, box=None):
        self.check(hwnd, cancel)
        self.events.append(("point", hwnd, pt, box))

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.events.append(("perform", hwnd, action, getattr(cancel, "allow_title_change", False)))


@pytest.fixture
def skydive_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    svc = AssistantServices(tmp_path)
    svc.save(profile=dict(svc.profile, volume=0))
    driver = _FakeSkydiveDesktop()
    svc.pc.driver_factory = lambda: driver
    published = []
    mic_state = {"running": False}
    core = SimpleNamespace(
        publish=lambda raw: published.append(raw),
        capture_running=lambda: mic_state["running"],
        begin_playback=lambda: 1,
        write_pcm=lambda *a: True,
        cancel_playback=lambda *a: True,
        wake_only=False,
    )
    pipe = Pipeline(core, Mock(), Mock(), svc, Mock(), fast_path=svc.action, services=svc)
    rt = SimpleNamespace(services=svc, core=core, native=True, pipeline=pipe)
    api = desktop_api.DesktopAPI()
    api._runtime = rt
    api.toggle_offline_stt = lambda enabled: (mic_state.__setitem__("running", enabled), True)[1]
    manager = SimpleNamespace(overlay=SimpleNamespace(last_external=None), command_bar=None)
    bar = command_bar.CommandBar(manager, api)
    bar._connected = True
    manager.command_bar = bar
    bar._bind(rt)

    async def speak(text):
        published.clear()
        await asyncio.wait_for(pipe.run("t1", 1, text=text, recognized_ms=5), 2)
        import json
        events = [json.loads(item) for item in published]
        done = [e for e in events if e["type"] == "chat.done"]
        return done[-1]["text"] if done else ""

    return SimpleNamespace(svc=svc, driver=driver, bar=bar, api=api, speak=speak, mic_state=mic_state)


@pytest.mark.parametrize("utterance,check_fn", [
    ("Прокрути вниз", lambda d, r: r == "Готово." and any(e[0] == "perform" and e[2]["action"] == "scroll" for e in d.events)),
    ("Новая вкладка", lambda d, r: any(e[0] == "perform" and e[2] == {"action": "key", "keys": ["ctrl", "t"]} for e in d.events)),
    ("Перейди в дискорд", lambda d, r: ("focus", 20) in d.events),
    ("Открой дискорд", lambda d, r: ("focus", 20) in d.events),
    ("Покажи, где Поиск", lambda d, r: "Показала" in r and ("point", 10, (120, 90), (80, 70, 80, 40)) in d.events),
])
def test_hands_free_mic_accepts_and_routes_without_wake_word(skydive_env, utterance, check_fn):
    env = skydive_env
    assert env.bar.state()["hands_free"] is False
    st = env.bar.microphone(True)
    assert st["mic"] is True and st["hands_free"] is True and st["wake_only"] is False
    assert env.svc.accepts_speech(utterance) is True
    assert env.svc.pc_query(utterance) is not None
    reply = asyncio.run(env.speak(utterance))
    assert check_fn(env.driver, reply), (utterance, reply, env.driver.events)


def test_set_wake_only_disables_hands_free_and_enforces_wake_name(skydive_env):
    env = skydive_env
    env.bar.microphone(True)
    assert env.bar.state()["hands_free"] is True
    assert env.bar.set_wake_only(True) is True
    st = env.bar.state()
    assert st["wake_only"] is True and st["hands_free"] is False
    assert env.svc.accepts_speech("Новая вкладка") is False
    assert env.svc.accepts_speech("Открой дискорд") is False
    assert env.svc.accepts_speech("Астра, новая вкладка") is True
    assert env.svc.accepts_speech("Остра, новая вкладка") is True
    # Persisted on disk
    reloaded = AssistantServices(env.svc.root)
    assert reloaded.profile["wake_only"] is True
    # Turning wake_only back off re-enables hands_free while mic is running
    assert env.bar.set_wake_only(False) is True
    assert env.bar.state()["hands_free"] is True


@pytest.mark.parametrize("wake_name,utterance", [
    ("Астра", "Сири, открой браузер"),
    ("Астра", "Алиса, новая вкладка"),
    ("Астра", "Сири, прокрути вниз"),
    ("Нова", "Астра, открой дискорд"),
    ("Нова", "Астра, в Блокноте напиши привет"),
    ("Нова", "Сири, покажи, где Поиск"),
])
def test_other_assistant_strictly_rejected_even_in_hands_free(skydive_env, wake_name, utterance):
    env = skydive_env
    env.svc.save(profile=dict(env.svc.profile, wake_name=wake_name, wake_only=False))
    env.bar.microphone(True)
    assert env.bar.state()["hands_free"] is True
    assert env.svc.accepts_speech(utterance) is False
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(env.speak(utterance))
    assert not env.driver.events


@pytest.mark.parametrize("wake_only", [False, True])
@pytest.mark.parametrize("word", ["стоп", "хватит", "отмена"])
def test_voice_stop_always_accepted_while_pc_active(skydive_env, wake_only, word):
    env = skydive_env
    env.svc.save(profile=dict(env.svc.profile, wake_only=wake_only))
    env.svc.pc._stop = threading.Event()
    try:
        assert env.svc.accepts_speech(word) is True
        assert env.svc.pc_query(word) == "стоп"
    finally:
        env.svc.pc._stop = None


def test_by_label_click_enables_allow_title_change_on_dynamic_app(skydive_env):
    env = skydive_env
    env.bar.microphone(True)
    reply = asyncio.run(env.speak("Нажми кнопку Поиск"))
    assert reply == "Готово."
    assert any(
        e[0] == "perform" and e[1] == 10 and e[2] == {"action": "click", "x": 120, "y": 90} and e[3] is True
        for e in env.driver.events
    )


def _make_win_desktop():
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.independent = None
    desk.targets = {100: (10, 20, 1.0, "Old Tab - Chrome")}
    desk._hosted = {}
    desk._cloaked = lambda h: False
    desk.foreground = lambda: 100
    desk._title = "Old Tab - Chrome"
    desk.user = SimpleNamespace(
        SetThreadDpiAwarenessContext=lambda ctx: 1,
        GetLastActivePopup=lambda h: h,
        GetGUIThreadInfo=lambda tid, ptr: (setattr(ptr._obj, "active", 100), setattr(ptr._obj, "focus", 101), 1)[-1],
    )
    desk.gui = SimpleNamespace(
        error=OSError,
        IsWindow=lambda h: True,
        IsWindowVisible=lambda h: True,
        IsWindowEnabled=lambda h: True,
        IsIconic=lambda h: False,
        GetWindowText=lambda h: desk._title,
        GetWindowRect=lambda h: (0, 0, 800, 600),
        GetClientRect=lambda h: (0, 0, 800, 600),
        ClientToScreen=lambda h, pt: pt,
        GetClassName=lambda h: "Chrome_WidgetWin_1",
        WindowFromPoint=lambda pt: 100,
        GetAncestor=lambda h, f: 100,
    )
    desk.process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (10, 20))
    desk.input = SimpleNamespace(
        api=SimpleNamespace(
            MonitorFromWindow=lambda h, f: 1,
            GetMonitorInfo=lambda m: {"Monitor": (0, 0, 1920, 1080)},
            GetCursorPos=lambda: (10, 10),
        ),
        perform=None,
    )
    return desk


def test_windows_desktop_capture_black_frame_falls_back_to_render_window():
    desk = _make_win_desktop()
    black = Image.new("RGB", (800, 600), (0, 0, 0))
    rendered = Image.new("RGB", (800, 600), (40, 220, 190))
    with patch("PIL.ImageGrab.grab", return_value=black), patch.object(
        pc_windows, "_render_window", return_value=rendered
    ) as rw:
        img, area = desk.capture(100, threading.Event())
        rw.assert_called_once_with(100, 800, 600)
        assert area == (0, 0, 800, 600)
        assert img.getpixel((5, 5)) == (40, 220, 190)


def test_windows_desktop_perform_mid_typing_title_change_guard():
    desk = _make_win_desktop()

    def type_with_mid_badge_change(action, guard, cancel):
        guard()
        # Simulate Discord unread badge "(1)" arriving mid-typing
        desk._title = "(1) #general - Discord"
        guard()

    desk.input.perform = type_with_mid_badge_change
    action = {"action": "type", "text": "hello"}

    # Strict mode (allow_title_change=False) MUST fail on mid-typing title change
    strict_cancel = threading.Event()
    strict_cancel.allow_title_change = False
    with pytest.raises(ControlError):
        desk.perform(action, 100, (0, 0, 800, 600), strict_cancel)

    # Dynamic title sync mode (allow_title_change=True) re-verifies PID+create_time and succeeds
    desk._title = "Old Tab - Chrome"
    desk.targets[100] = (10, 20, 1.0, "Old Tab - Chrome")
    dyn_cancel = threading.Event()
    dyn_cancel.allow_title_change = True
    with patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)):
        desk.perform(action, 100, (0, 0, 800, 600), dyn_cancel)
    assert desk.targets[100][3] == "(1) #general - Discord"


def test_overlay_remember_foreground_ignores_shell_toolwindow_and_overlays():
    ov = overlay.DesktopOverlay(SimpleNamespace())
    ov.last_external = (555, 1, 999)
    state = {"hwnd": 700, "pid": 888, "exstyle": 0, "cls": "Shell_TrayWnd", "cloaked": False, "proc": "explorer.exe"}

    fake_user = SimpleNamespace(
        GetForegroundWindow=lambda: state["hwnd"],
        IsWindow=lambda h: True,
        IsWindowVisible=lambda h: True,
        IsIconic=lambda h: False,
        GetWindowThreadProcessId=lambda h, pid_ref: (setattr(pid_ref._obj, "value", state["pid"]), 77)[1],
        GetWindowLongPtrW=lambda h, idx: state["exstyle"],
        GetWindowRect=lambda h, r_ref: (
            setattr(r_ref._obj, "left", 0),
            setattr(r_ref._obj, "top", 0),
            setattr(r_ref._obj, "right", 1280),
            setattr(r_ref._obj, "bottom", 720),
            1,
        )[-1],
        GetClassNameW=lambda h, buf, n: setattr(buf, "value", state["cls"]),
    )

    with (
        patch.object(overlay, "WINDOWS", True),
        patch.object(overlay, "user", fake_user),
        patch.object(ov, "_is_cloaked", side_effect=lambda h: state["cloaked"]),
        patch.object(ov, "_process_name", side_effect=lambda p: state["proc"]),
    ):
        # Taskbar / desktop classes ignored
        for cls in ("Shell_TrayWnd", "Progman", "WorkerW", "TaskListThumbnailWnd", "MultitaskingViewFrame"):
            state.update(hwnd=701, cls=cls, exstyle=0, pid=888, cloaked=False)
            ov.remember_foreground(701)
            assert ov.last_external == (555, 1, 999), cls

        # Tool window ignored
        state.update(hwnd=702, cls="Chrome_WidgetWin_1", exstyle=overlay.WS_EX_TOOLWINDOW)
        ov.remember_foreground(702)
        assert ov.last_external == (555, 1, 999)

        # Discord/game transparent no-activate overlay ignored
        state.update(hwnd=703, cls="Chrome_WidgetWin_1", exstyle=overlay.WS_EX_TRANSPARENT | overlay.WS_EX_NOACTIVATE)
        ov.remember_foreground(703)
        assert ov.last_external == (555, 1, 999)

        # Shell CoreWindow (TextInputHost / SearchHost / StartMenuExperienceHost) ignored
        for exe in ("textinputhost.exe", "searchhost.exe", "startmenuexperiencehost.exe"):
            state.update(hwnd=704, cls="Windows.UI.Core.CoreWindow", exstyle=0, proc=exe)
            ov.remember_foreground(704)
            assert ov.last_external == (555, 1, 999), exe

        # Own PID ignored
        state.update(hwnd=705, cls="Chrome_WidgetWin_1", exstyle=0, pid=os.getpid())
        ov.remember_foreground(705)
        assert ov.last_external == (555, 1, 999)

        # Cloaked window ignored
        state.update(hwnd=706, cls="Chrome_WidgetWin_1", exstyle=0, pid=888, cloaked=True)
        ov.remember_foreground(706)
        assert ov.last_external == (555, 1, 999)

        # Real external app window remembered
        state.update(hwnd=707, cls="Chrome_WidgetWin_1", exstyle=0, pid=888, cloaked=False)
        ov.remember_foreground(707)
        assert ov.last_external == (707, 77, 888)

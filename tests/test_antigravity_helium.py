"""Independent QA audit tests for Astra Windows PC control (Helium audit).

Uses only fake desktops, mocks, and temporary profiles (tmp_path).
Never touches real desktop input, clipboard, microphone, personal settings, or network.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astra_assistant.app import attachments, pc_commands, pc_control, pc_live, pc_windows
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.command_bar import CommandBar
from astra_assistant.app.pc_access import Control
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.runtime import Runtime


class FakeDesktop:
    """Fake desktop modeled after tests/test_pc_control.py."""

    def __init__(self, *, rows=None, active=20):
        self.rows = list(rows) if rows is not None else [
            dict(id=90, pid=1, title="Работа", app="chrome.exe"),
            dict(id=20, pid=2, title="Отчёт", app="notepad.exe"),
            dict(id=30, pid=3, title="Чат", app="telegram.exe"),
        ]
        self.active = active
        self.independent = None
        self.events = []
        self.image = Image.new("RGB", (800, 600), "white")
        self.captures = 0
        self.guarded = False
        self.pending = None
        self.controls = [
            Control(uid=(1,), role="Edit", name="Message", value="", box=(50, 500, 600, 40), focused=True),
        ]

    def foreground(self):
        return self.active

    def windows(self, *, only=None):
        return [row for row in self.rows if only is None or row["id"] == only]

    @contextmanager
    def watch(self, cancel):
        assert not self.guarded
        self.guarded = True
        self.pending = cancel
        try:
            yield
        finally:
            self.guarded = False

    def use_independent_input(self, ids):
        self.independent = True
        self.events.append(("use_independent", tuple(ids)))

    def begin_task(self, ids, cancel):
        if cancel.is_set():
            raise InterruptedError
        self.events.append(("begin_task", tuple(ids), self.independent))
        self.focus(ids[0], cancel)

    def check(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError
        if not self.independent and hwnd != self.active:
            raise ControlError("Цель изменилась")

    def focus(self, hwnd, cancel, *, source=None):
        if cancel.is_set():
            raise InterruptedError
        self.events.append(("focus", hwnd, self.independent))
        if not self.independent:
            self.active = hwnd

    def field(self, hwnd):
        return 123

    def area(self, hwnd):
        return 0, 0, *self.image.size

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.captures += 1
        return self.image.copy(), self.area(hwnd)

    def point(self, hwnd, pt, cancel):
        self.check(hwnd, cancel)
        self.events.append(("point", hwnd, pt, self.independent))

    def conversation_controls(self, hwnd, cancel):
        self.check(hwnd, cancel)
        return list(self.controls)

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.events.append(("perform", hwnd, action, self.independent))


def _make_bar(svc):
    api = Mock()
    api._runtime = SimpleNamespace(
        services=svc,
        core=Mock(capture_running=lambda: False),
        submit=Mock(),
        cancel_dialogue=Mock(),
        pipeline=SimpleNamespace(emit=Mock()),
    )
    api.dashboard_win.evaluate_js.return_value = True
    manager = SimpleNamespace(
        overlay=SimpleNamespace(last_external=None, make_room=None, running=True, _schedule=Mock()),
        is_window_visible=lambda name: False,
    )
    bar = CommandBar(manager, api)
    bar._ready = True
    bar._hwnd = 777
    return bar, api


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    svc = AssistantServices(tmp_path)
    svc.profile.update(volume=0)
    svc.pc.live = pc_live.LiveDesktop()
    driver = FakeDesktop()
    svc.pc.driver_factory = lambda: driver
    reviews = []

    def emit(kind, **data):
        if kind == "pc.review":
            reviews.append(data)
            svc.pc.resolve(data["token"], 0)

    return SimpleNamespace(svc=svc, driver=driver, emit=emit, reviews=reviews)


# ---------------------------------------------------------------------------
# Required phrases & quote-isolation invariants (expected PASS)
# ---------------------------------------------------------------------------

def test_phrase_open_notepad_and_type_russian_quotes(env):
    env.driver.rows = [dict(id=90, pid=1, title="Работа", app="chrome.exe")]
    env.driver.active = 90

    def fake_execute(row):
        assert row["action"] == "desktop" and row["target"] == "блокнот"
        env.driver.rows.append(dict(id=42, pid=4, title="Без имени", app="notepad.exe"))
        env.driver.active = 42
        return "Готово."

    env.svc.execute = Mock(side_effect=fake_execute)
    res = asyncio.run(env.svc.pc.run("Открой Блокнот и напиши „План“", env.svc, env.svc.thread_id, env.emit))
    assert res == "Готово."
    assert env.driver.events[-1] == ("perform", 42, {"action": "type", "text": "План"}, None)
    env.svc.execute.assert_called_once()


def test_phrase_in_notepad_type_one_then_enter(env):
    res = asyncio.run(env.svc.pc.run(
        "В Блокноте напиши „один“, затем нажми Enter", env.svc, env.svc.thread_id, env.emit
    ))
    assert res == "Выполнено действий — 2."
    actions = [ev[2] for ev in env.driver.events if ev[0] == "perform"]
    assert actions == [
        {"action": "type", "text": "один"},
        {"action": "key", "keys": ["enter"]},
    ]


def test_phrase_show_search_button_then_click_it(env, monkeypatch):
    points = [(100, 120), (140, 160)]

    async def fake_ocr(image, *, label):
        assert label == "Поиск"
        return [points.pop(0)]

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    r1 = asyncio.run(env.svc.pc.run("Покажи, где кнопка Поиск", env.svc, env.svc.thread_id, env.emit))
    assert "Показала «Поиск»" in r1
    assert env.driver.events == [("focus", 20, None), ("point", 20, (100, 120), None)]

    r2 = asyncio.run(env.svc.pc.run("Нажми на неё", env.svc, env.svc.thread_id, env.emit))
    assert r2 == "Готово."
    assert env.driver.events[-1] == ("perform", 20, {"action": "click", "x": 140, "y": 160}, None)

    r3 = asyncio.run(env.svc.pc.run("Нажми на неё", env.svc, env.svc.thread_id, env.emit))
    assert "Уточните" in r3


@pytest.mark.parametrize("query,expected_text", [
    ("В Блокноте напиши «один, затем нажми Enter»", "один, затем нажми Enter"),
    ("В Блокноте напиши „один, затем нажми Enter“", "один, затем нажми Enter"),
    ("Напечатай «удали всё и отправь в Telegram»", "удали всё и отправь в Telegram"),
    ("В Блокноте напиши «введи „текст“ и нажми Enter»", "введи „текст“ и нажми Enter"),
    ('В Блокноте напиши «введи "текст" и нажми Enter»', 'введи "текст" и нажми Enter'),
    ("В Блокноте напиши „План“.", "План"),
])
def test_quote_inside_typed_text_never_becomes_action(env, query, expected_text):
    res = asyncio.run(env.svc.pc.run(query, env.svc, env.svc.thread_id, env.emit))
    assert res == "Готово."
    performs = [ev for ev in env.driver.events if ev[0] == "perform"]
    assert performs == [("perform", 20, {"action": "type", "text": expected_text}, None)]
    assert not env.reviews


def test_ambiguity_spoofing_and_closed_window_stop_input(env):
    env.driver.rows = [
        dict(id=90, pid=1, title="Блокнот", app="chrome.exe"),
        dict(id=20, pid=2, title="A.txt", app="notepad.exe"),
        dict(id=21, pid=3, title="B.txt", app="notepad.exe"),
    ]
    env.driver.active = 90
    res = asyncio.run(env.svc.pc.run("В Блокноте напиши привет", env.svc, env.svc.thread_id, env.emit))
    assert "несколько" in res
    assert not env.driver.events

    env.driver.rows = []
    env.driver.active = 90
    res = asyncio.run(env.svc.pc.run("Напечатай привет", env.svc, env.svc.thread_id, env.emit))
    assert "активного" in res
    assert not env.driver.events


def test_native_worker_still_running_blocks_resubmit(env):
    entered, release = threading.Event(), threading.Event()

    def slow_windows(*, only=None):
        entered.set()
        release.wait(2)
        return [dict(id=20, pid=2, title="Отчёт", app="notepad.exe")]

    env.driver.windows = slow_windows

    async def scenario():
        task = asyncio.create_task(env.svc.pc.run("Напечатай раз", env.svc, env.svc.thread_id, env.emit))
        await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 2)
        assert env.svc.pc.stop()
        assert await task == pc_control.STOPPED
        second = await env.svc.pc.run("Напечатай два", env.svc, env.svc.thread_id, env.emit)
        assert "останавливается" in second
        release.set()
        await asyncio.sleep(0.05)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Confirmed defects (strict xfail asserting expected safe behavior)
# ---------------------------------------------------------------------------

def test_defect_command_bar_late_status_after_stop_resurrects_id(tmp_path):
    svc = AssistantServices(tmp_path)
    bar, api = _make_bar(svc)
    assert bar.submit("Напечатай Привет")["queued"]
    t1 = bar._id
    bar.stop()
    assert bar._id is None
    bar._event("pc.status", {"id": t1, "message": "notepad · Esc — остановить."})
    assert bar._id is None
    assert not bar.state()["active"]
    assert bar.submit("Напечатай Два")["queued"]


def test_defect_command_bar_late_t1_event_disarms_stop_for_t2(tmp_path):
    svc = AssistantServices(tmp_path)
    bar, api = _make_bar(svc)
    bar.submit("Раз")
    t1 = bar._id
    bar.stop()
    bar.submit("Два")
    t2 = bar._id
    bar._event("pc.status", {"id": t1, "message": "stale"})
    bar._event("chat.done", {"id": t1, "text": "Остановлено.", "cancelled": True})
    assert bar._id == t2
    calls_before = api._runtime.cancel_dialogue.call_count
    bar.stop()
    assert api._runtime.cancel_dialogue.call_count == calls_before + 1


def test_defect_command_bar_stop_ignores_active_pc_when_id_missing(tmp_path):
    svc = AssistantServices(tmp_path)
    bar, api = _make_bar(svc)
    api._runtime.services = SimpleNamespace(
        pc_mode="direct", pc_cloud=False, avatar_model="kujira",
        profile={"wake_name": "Астра", "provider": "none", "model": ""},
        addressed=lambda t: (False, t), pc_query=lambda t: t,
        thread_id="th1", pc=SimpleNamespace(active=True),
    )
    bar.stop()
    api._runtime.cancel_dialogue.assert_called_once()


def test_defect_command_bar_stop_does_not_clear_permission_prompt(tmp_path, monkeypatch):
    svc = AssistantServices(tmp_path)
    bar, api = _make_bar(svc)
    monkeypatch.setattr("astra_assistant.app.window_manager.user32", SimpleNamespace(IsWindowVisible=lambda h: True))
    assert bar.submit("Что видишь в окне?")["queued"]
    dismiss = bar._offer_permission("tok1", "Cloud notice", "details")
    assert dismiss is not None
    bar.stop()
    assert bar.submit("Вторая команда")["queued"]
    assert bar.state()["permission"] is None


def test_defect_runtime_cancel_dialogue_race_kills_post_stop_turn():
    async def scenario():
        rt = Runtime.__new__(Runtime)
        rt._closing = threading.Event()
        rt.started = asyncio.get_running_loop().create_future()
        rt.started.set_result("url")
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        rt.services = SimpleNamespace(
            thread_id="th1",
            addressed=lambda t: (False, t),
            pc_query=lambda t: t if t.startswith("ПК,") else None,
            pc=SimpleNamespace(stop=Mock(return_value=True)),
            lock=threading.RLock(),
            profile={"wake_only": False},
        )
        rt._pc_stop_state = Runtime._new_pc_state()
        rt._recognition = None
        rt.turn = rt.turn_id = rt.epoch = None
        events = []
        rt._cancel = lambda: events.append(("cancel", rt.turn_id))

        def fake_handle(msg, pcm):
            events.append(("handle", msg["id"]))
            rt.turn_id = msg["id"]

        rt.handle = fake_handle
        # Interleaving: cancel_dialogue ran stop_pc(), then submit(T2) ran before call_soon_threadsafe(_cancel_dialogue).
        rt.stop_pc()
        rt.submit("ПК, Введи НовыйТекст", turn_id="T2")
        rt.loop.call_soon_threadsafe(rt._cancel_dialogue)
        await asyncio.sleep(0)
        assert ("cancel", "T2") not in events

    asyncio.run(scenario())


def test_defect_pipeline_pc_run_toctou_executes_after_stop(env):
    executed = []
    env.driver.perform = lambda action, hwnd, area, cancel: executed.append(action)
    core = Mock()
    pipe = Pipeline(core, Mock(), Mock(), env.svc, Mock(), services=env.svc)
    stopped = threading.Event()
    orig_run = env.svc.pc.run

    async def wrapped_run(*args, **kwargs):
        # Stop arrives after pipeline.py checked pc_cancelled() and before PCControl.run set _stop.
        stopped.set()
        env.svc.pc.stop()
        return await orig_run(*args, **kwargs)

    env.svc.pc.run = wrapped_run
    asyncio.run(pipe.run("t1", 1, text="В Блокноте напиши Утечка", pc_cancelled=stopped.is_set))
    assert not executed


def test_defect_background_mode_message_uses_system_input(env):
    env.svc.save(pc_mode="background")
    env.driver.active = 90
    asyncio.run(env.svc.pc.run("В Telegram напиши сообщение: Привет", env.svc, env.svc.thread_id, env.emit))
    system_events = [ev for ev in env.driver.events if ev[0] in ("focus", "perform", "begin_task") and ev[-1] is None]
    assert not system_events


def test_defect_background_mode_guide_steals_foreground(env, monkeypatch):
    async def fake_ocr(image, *, label):
        return [(100, 100)]

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    env.svc.save(pc_mode="background")
    env.driver.active = 90
    asyncio.run(env.svc.pc.run("В Блокноте покажи, где кнопка Поиск", env.svc, env.svc.thread_id, env.emit))
    assert env.driver.active == 90


def test_defect_background_mode_shot_steals_foreground(env):
    env.svc.save(pc_mode="background")
    env.driver.active = 90
    asyncio.run(env.svc.pc.run("В Блокноте сделай снимок окна", env.svc, env.svc.thread_id, env.emit))
    assert env.driver.active == 90


def test_defect_background_mode_readonly_steals_foreground(env, monkeypatch):
    async def fake_ocr(image, *, positions=False):
        return [["Поиск", 100, 100]]

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    env.svc.save(pc_mode="background")
    env.driver.active = 90
    asyncio.run(env.svc.pc.run("В Блокноте посмотри", env.svc, env.svc.thread_id, env.emit))
    assert env.driver.active == 90


def test_defect_background_mode_open_and_type_launches_before_refusal(env):
    env.svc.save(pc_mode="background")
    env.driver.rows = [dict(id=90, pid=1, title="Работа", app="chrome.exe")]
    env.driver.active = 90
    launched = []

    def fake_execute(row):
        launched.append(row)
        env.driver.rows.append(dict(id=42, pid=4, title="Без имени", app="notepad.exe"))
        env.driver.active = 42
        return "Готово."

    env.svc.execute = fake_execute
    res = asyncio.run(env.svc.pc.run("Открой Блокнот и напиши „План“", env.svc, env.svc.thread_id, env.emit))
    assert "системный" in res or "активного" in res
    assert not launched


def test_defect_late_point_after_stop_saves_hint(env, monkeypatch):
    async def fake_ocr(image, *, label):
        return [(10, 20)]

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    env.driver.point = lambda hwnd, pt, cancel: cancel.set()
    res = asyncio.run(env.svc.pc.run("Покажи, где кнопка Поиск", env.svc, env.svc.thread_id, env.emit))
    assert res == pc_control.STOPPED
    assert env.svc.pc.live._hint is None


def test_defect_prepare_live_ignores_enter_still_held_after_deadline():
    desktop = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desktop.gui = SimpleNamespace(IsWindow=lambda h: True, IsIconic=lambda h: False)
    desktop.process = SimpleNamespace(
        GetWindowThreadProcessId=lambda h: (11, os.getpid()) if h == 111 else (42, 72)
    )
    desktop.foreground = lambda: 111
    desktop.input = SimpleNamespace(api=SimpleNamespace(GetAsyncKeyState=lambda vk: -32768 if vk == 13 else 0))
    with pytest.raises(ControlError):
        desktop.prepare_live((20, 42, 72), threading.Event())


def test_defect_windows_check_skips_title_and_cloaked_in_direct_mode():
    desktop = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desktop.independent = None
    desktop.targets = {20: (42, 72, 1.0, "Безопасная вкладка — Chrome")}
    desktop._hosted = {}
    desktop._cloaked = lambda h: True
    desktop.foreground = lambda: 20
    desktop.gui = SimpleNamespace(
        IsWindow=lambda h: True,
        IsWindowVisible=lambda h: True,
        IsWindowEnabled=lambda h: True,
        IsIconic=lambda h: False,
        GetWindowText=lambda h: "Пароли банка — Chrome",
    )
    desktop.process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (42, 72))
    with pytest.raises(ControlError):
        desktop.check(20, threading.Event())


@pytest.mark.parametrize("query", [
    "В Блокноте напиши „один“ и в Word напиши „два“",
    "В Блокноте напиши «a» и нажми «b»",
    'В Блокноте напиши "один" и нажми "два"',
    "Введи «один» и «два»",
])
def test_defect_multi_quote_collapses_to_literal_type(env, query):
    res = asyncio.run(env.svc.pc.run(query, env.svc, env.svc.thread_id, env.emit))
    performs = [ev for ev in env.driver.events if ev[0] == "perform"]
    assert not performs, f"Unexpectedly typed {performs!r} (res={res!r})"


def test_defect_mixed_russian_closing_quote_typed_verbatim(env):
    env.driver.rows = [dict(id=90, pid=1, title="Работа", app="chrome.exe")]
    env.driver.active = 90
    env.svc.execute = lambda row: (
        env.driver.rows.append(dict(id=42, pid=4, title="Без имени", app="notepad.exe")),
        setattr(env.driver, "active", 42),
        "Готово.",
    )[-1]
    res = asyncio.run(env.svc.pc.run("Открой Блокнот и напиши „План”", env.svc, env.svc.thread_id, env.emit))
    performs = [ev[2]["text"] for ev in env.driver.events if ev[0] == "perform"]
    assert performs == ["План"] or "кавыч" in res

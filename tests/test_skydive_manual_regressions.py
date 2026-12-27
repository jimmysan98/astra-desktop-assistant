"""Regression tests covering all 7 manual Skydive test observations plus Steam, Discord, annotations, pause/resume, and TTS."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
import pytest

from astra_assistant.app import (
    command_bar,
    overlay,
    pc_apps,
    pc_control,
    pc_cursor,
    pc_live,
    pc_win_input,
    pc_windows,
)
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.providers.tts import SpeechSynthesizer, sanitize_for_silero


class _FakeManualDesktop:
    def __init__(self, rows=None, active=10):
        self.rows = list(rows) if rows is not None else [
            dict(id=10, pid=101, title="Без имени — Блокнот", app="notepad.exe"),
            dict(id=20, pid=202, title="Калькулятор", app="CalculatorApp.exe"),
            dict(id=30, pid=303, title="Astra \u200b— Новая вкладка — Mozilla Firefox", app="firefox.exe"),
            dict(id=40, pid=404, title="#lobby — Discord", app="discord.exe"),
        ]
        self.active = active
        self.events = []
        self.guarded = False
        self.calc_display = "0"
        self.calc_auto_eval = True
        self.close_outcomes = {}
        self.discord_next_title = "#general — Discord"
        self.image = Image.new("RGB", (600, 400), "white")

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
        row = next((r for r in self.rows if r["id"] == hwnd), None)
        return row["title"] if row else ""

    def field(self, hwnd):
        return 77

    def area(self, hwnd):
        return (0, 0, 600, 400)

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        return self.image.copy(), self.area(hwnd)

    def read_calculator_result(self, hwnd, cancel):
        self.check(hwnd, cancel)
        return self.calc_display

    def close_window(self, hwnd, cancel, *, allow_unsaved=False):
        self.events.append(("close_window", hwnd, allow_unsaved))
        outcome = self.close_outcomes.get(hwnd, "closed")
        if outcome == "closed":
            self.rows = [r for r in self.rows if r["id"] != hwnd]
        return outcome

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.events.append(("perform", hwnd, action, getattr(cancel, "allow_title_change", False)))
        row = next((r for r in self.rows if r["id"] == hwnd), None)
        if row and row["app"].lower() == "calculatorapp.exe" and self.calc_auto_eval:
            if action == {"action": "key", "keys": ["escape"]}:
                self.calc_display = "0"
            elif action["action"] == "type":
                self._calc_buf = action["text"]
            elif action == {"action": "key", "keys": ["enter"]}:
                expr = getattr(self, "_calc_buf", "")
                val = pc_control._eval_safe_arithmetic(expr)
                if val is not None:
                    self.calc_display = val
        if row and row["app"].lower() == "discord.exe" and action == {"action": "key", "keys": ["enter"]}:
            if self.discord_next_title is not None:
                row["title"] = self.discord_next_title


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    svc = AssistantServices(tmp_path)
    svc.save(profile=dict(svc.profile, volume=0))
    svc.pc.live = pc_live.LiveDesktop()
    svc.pc.live.hands_free = True
    driver = _FakeManualDesktop()
    svc.pc.driver_factory = lambda: driver
    reviews = []
    decision = {"index": 0}

    def emit(kind, **data):
        if kind == "pc.review":
            reviews.append(data)
            svc.pc.resolve(data["token"], decision["index"])

    return SimpleNamespace(svc=svc, driver=driver, emit=emit, reviews=reviews, decision=decision)


# ---------------------------------------------------------------------------
# Observation 1: False "Отпустите кнопки мыши и клавиши" on Enter submission
# ---------------------------------------------------------------------------
def test_win_input_watch_allows_brief_enter_release_and_blocks_held_key():
    wi = pc_win_input.WinInput.__new__(pc_win_input.WinInput)
    wi.tag = 12345
    wi.release_grace = 0.25
    wi.callback_type = lambda fn: fn
    quit_ev = threading.Event()
    wi.user = SimpleNamespace(
        PeekMessageW=lambda *a: 0,
        SetWindowsHookExW=lambda *a: 1,
        UnhookWindowsHookEx=lambda *a: 1,
        CallNextHookEx=lambda *a: 0,
        SetTimer=lambda *a: 1,
        KillTimer=lambda *a: 1,
        GetMessageW=lambda *a: (quit_ev.wait(0.5), 0)[1],
        DispatchMessageW=lambda *a: 0,
        PostThreadMessageW=lambda *a: (quit_ev.set(), 1)[1],
        GetForegroundWindow=lambda: 0,
    )
    # Enter held for 2 checks (~20ms), then released -> MUST succeed!
    polls = {"n": 0}

    def releasing_key(vk):
        if vk == 13:
            polls["n"] += 1
            return -32768 if polls["n"] <= 2 else 0
        return 0

    wi.api = SimpleNamespace(GetModuleHandle=lambda _: 1, GetAsyncKeyState=releasing_key)
    cancel = threading.Event()
    with wi.watch(cancel):
        assert polls["n"] >= 3

    # Genuinely held modifier past grace window -> MUST STILL fail closed!
    quit_ev.clear()
    wi.release_grace = 0.05
    wi.api = SimpleNamespace(GetModuleHandle=lambda _: 1, GetAsyncKeyState=lambda vk: -32768 if vk == 13 else 0)
    with pytest.raises(ControlError, match="Отпустите"):
        with wi.watch(threading.Event()):
            pass


def test_win_input_watch_waits_for_enter_release_before_installing_hooks():
    wi = pc_win_input.WinInput.__new__(pc_win_input.WinInput)
    wi.tag = 54321
    wi.release_grace = 0.25
    wi.callback_type = lambda fn: fn
    quit_ev = threading.Event()
    timeline = []
    polls = {"n": 0}

    def releasing_enter(vk):
        if vk == 13:
            polls["n"] += 1
            if polls["n"] <= 2:
                timeline.append(("enter_down", polls["n"]))
                return -32768
            timeline.append(("enter_up", polls["n"]))
            return 0
        return 0

    def fake_set_hook(hook_id, *rest):
        timeline.append(("hook", hook_id))
        return hook_id

    wi.user = SimpleNamespace(
        PeekMessageW=lambda *a: 0,
        SetWindowsHookExW=fake_set_hook,
        UnhookWindowsHookEx=lambda *a: 1,
        CallNextHookEx=lambda *a: 0,
        SetTimer=lambda *a: 1,
        KillTimer=lambda *a: 1,
        GetMessageW=lambda *a: (quit_ev.wait(0.5), 0)[1],
        DispatchMessageW=lambda *a: 0,
        PostThreadMessageW=lambda *a: (quit_ev.set(), 1)[1],
        GetForegroundWindow=lambda: 0,
    )
    wi.api = SimpleNamespace(GetModuleHandle=lambda _: 1, GetAsyncKeyState=releasing_enter)

    with wi.watch(threading.Event()):
        pass

    hook_indices = [i for i, ev in enumerate(timeline) if ev[0] == "hook"]
    enter_up_indices = [i for i, ev in enumerate(timeline) if ev[0] == "enter_up"]
    assert hook_indices and enter_up_indices
    # Enter MUST finish releasing BEFORE SetWindowsHookExW installs WH_KEYBOARD_LL/WH_MOUSE_LL
    assert enter_up_indices[0] < hook_indices[0]

    # Cancel during pre-hook release grace aborts immediately without installing hooks
    timeline.clear()
    cancel = threading.Event()
    cancel.set()
    wi.api = SimpleNamespace(GetModuleHandle=lambda _: 1, GetAsyncKeyState=lambda vk: -32768 if vk == 13 else 0)
    with pytest.raises(InterruptedError):
        with wi.watch(cancel):
            pass
    assert not any(ev[0] == "hook" for ev in timeline)


def test_prepare_live_waits_for_mouse_button_release_and_blocks_if_held():
    import os
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.gui = SimpleNamespace(IsWindow=lambda h: True, IsIconic=lambda h: False,
                               IsWindowVisible=lambda h: True, IsWindowEnabled=lambda h: True)
    desk.process = SimpleNamespace(
        GetWindowThreadProcessId=lambda h: (11, os.getpid()) if h == 111 else (42, 72)
    )
    desk.foreground = lambda: 111
    calls = {"n": 0}

    def mouse_releasing(vk):
        if vk == 1:
            calls["n"] += 1
            return -32768 if calls["n"] <= 2 else 0
        return 0

    desk.input = SimpleNamespace(api=SimpleNamespace(GetAsyncKeyState=mouse_releasing))
    assert desk.prepare_live((20, 42, 72), threading.Event()) == 20


# ---------------------------------------------------------------------------
# Observation 2: Notepad new empty tab & in-app open vs blocked exe launch
# ---------------------------------------------------------------------------
def test_notepad_new_empty_tab_executes_ctrl_n_and_blocks_exe_launch(env):
    q = "Открой в Блокноте новую пустую вкладку, не меняя существующие"
    assert env.svc.pc_query(q) is not None
    res = asyncio.run(env.svc.pc.run(q, env.svc, env.svc.thread_id, env.emit))
    assert "вкладку" in res.lower() or res == "Готово."
    assert any(e[0] == "perform" and e[1] == 10 and e[2] == {"action": "key", "keys": ["ctrl", "n"]} for e in env.driver.events)

    # Arbitrary executable launches remain strictly blocked
    for bad in ("открой cmd.exe", "запусти evil.exe"):
        blocked = asyncio.run(env.svc.pc.run(bad, env.svc, env.svc.thread_id, env.emit))
        assert "Запуск доступен" in blocked


# ---------------------------------------------------------------------------
# Observation 3: Full readable long messages in bar without redesign
# ---------------------------------------------------------------------------
def test_bar_note_height_and_overlay_panel_height_grow_and_reset():
    work = (0, 0, 1920, 1032)
    assert overlay.panel_height(work, 1.0, False, extra=0) == overlay.BAR_HEIGHT
    grown = overlay.panel_height(work, 1.0, False, extra=52)
    assert grown == overlay.BAR_HEIGHT + 52
    assert overlay.panel_height(work, 2.0, False, extra=52) <= 1032

    scheduled = []
    mgr = SimpleNamespace(overlay=SimpleNamespace(running=True, _schedule=lambda: scheduled.append(1)))
    bar = command_bar.CommandBar(mgr, SimpleNamespace(_runtime=None))
    assert bar.note_height(60) is True
    assert bar._extra_height == 60 and len(scheduled) == 1
    assert bar.note_height(999) is True
    assert bar._extra_height == 88
    assert bar.note_height(0) is True
    assert bar._extra_height == 0


# ---------------------------------------------------------------------------
# Observation 4: Verified Calculator execution (shows 391, never fakes!)
# ---------------------------------------------------------------------------
def test_calculator_computes_and_verifies_actual_display(env):
    q = "В открытом калькуляторе вычисли 17 умножить на 23"
    assert env.svc.pc_query(q) is not None
    res = asyncio.run(env.svc.pc.run(q, env.svc, env.svc.thread_id, env.emit))
    assert res == "В Калькуляторе: 391."
    assert any(e[0] == "perform" and e[1] == 20 and e[2] == {"action": "type", "text": "17*23"} for e in env.driver.events)


def test_calculator_honestly_reports_when_display_did_not_update(env):
    env.driver.calc_auto_eval = False
    env.driver.calc_display = "0"
    res = asyncio.run(env.svc.pc.run(
        "В открытом калькуляторе вычисли 17 умножить на 23", env.svc, env.svc.thread_id, env.emit
    ))
    assert "не удалось подтвердить" in res.lower() and "0" in res and "391" not in res


# ---------------------------------------------------------------------------
# Observation 5: Safe window close via WM_CLOSE + unsaved protection
# ---------------------------------------------------------------------------
def test_close_calculator_via_wm_close_and_unsaved_notepad_protection(env):
    res = asyncio.run(env.svc.pc.run("Закрой калькулятор", env.svc, env.svc.thread_id, env.emit))
    assert "Закрыла" in res or "Закрываю" in res
    assert ("close_window", 20, True) in env.driver.events
    assert not env.reviews

    # Unsaved Notepad (*) MUST request explicit confirmation before WM_CLOSE
    env.driver.rows[0]["title"] = "*Черновик — Блокнот"
    env.driver.close_outcomes[10] = "prompt"
    res2 = asyncio.run(env.svc.pc.run("Закрой блокнот", env.svc, env.svc.thread_id, env.emit))
    assert len(env.reviews) == 1
    assert "несохранённые данные" in res2.lower()


def test_windows_desktop_close_window_uses_wm_close_never_terminates():
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.targets = {50: (10, 20, 1.0, "*Несохранённый — Блокнот")}
    desk._hosted = {}
    posted = []
    alive = {"open": True}
    desk.user = SimpleNamespace(
        PostMessageW=lambda h, msg, w, l: (posted.append((h, msg)), alive.__setitem__("open", False), 1)[-1],
        GetLastActivePopup=lambda h: h,
    )
    desk.gui = SimpleNamespace(
        error=OSError,
        IsWindow=lambda h: alive["open"],
        IsWindowVisible=lambda h: alive["open"],
        GetWindowText=lambda h: desk.targets[50][3],
    )
    desk.process = SimpleNamespace(GetWindowThreadProcessId=lambda h: (10, 20))
    with patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)):
        # Without allow_unsaved, returns "unsaved" without posting WM_CLOSE
        assert desk.close_window(50, threading.Event(), allow_unsaved=False) == "unsaved"
        assert not posted
        # With allow_unsaved, posts WM_CLOSE (0x0010) and confirms closed
        assert desk.close_window(50, threading.Event(), allow_unsaved=True) == "closed"
        assert posted == [(50, 0x0010)]


# ---------------------------------------------------------------------------
# Observation 6: Fast window switch + numbered clarification follow-up
# ---------------------------------------------------------------------------
def test_switch_already_open_firefox_single_and_multi_window_clarification(env):
    # Single Firefox window with filler phrase "уже открытое окно" -> instant focus
    q = "Переключись на уже открытое окно Firefox"
    assert env.svc.pc_query(q) is not None
    res = asyncio.run(env.svc.pc.run(q, env.svc, env.svc.thread_id, env.emit))
    assert ("focus", 30) in env.driver.events and ("Firefox" in res or "активировано" in res)

    # Two Firefox windows -> numbered clarification, follow-up routes directly to PCControl (no cloud!)
    env.driver.events.clear()
    env.driver.rows.append(dict(id=31, pid=304, title="Документация — Mozilla Firefox", app="firefox.exe"))
    res_multi = asyncio.run(env.svc.pc.run(q, env.svc, env.svc.thread_id, env.emit))
    assert "1." in res_multi and "2." in res_multi
    assert env.svc.pc.has_pending_clarification(env.svc.thread_id) is True

    # Follow-up with normalized dash & missing ZWSP routes straight to PCControl!
    follow = "Astra - Новая вкладка - Mozilla Firefox"
    assert env.svc.pc_query(follow) == follow
    res_pick = asyncio.run(env.svc.pc.run(follow, env.svc, env.svc.thread_id, env.emit))
    assert res_pick == "Окно активировано."
    assert ("focus", 30) in env.driver.events
    assert env.svc.pc.has_pending_clarification(env.svc.thread_id) is False


# ---------------------------------------------------------------------------
# Observation 7: Silero TTS sanitization & Pipeline clause recovery
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("raw,must_contain", [
    ("**391**", "триста девяносто один"),
    ("17 * 23 = 391", "умножить"),
    ("2^10 = 1024", "степени"),
    ("Чёрная дыра — это **область пространства-времени**.", "область"),
    ("Нажмите `Ctrl+N` или `Alt+F4` в Firefox.", "контрол"),
    ("Готово! 🎉", "гот+ово"),
])
def test_sanitize_for_silero_removes_crash_triggers(raw, must_contain):
    cleaned = sanitize_for_silero(raw)
    assert must_contain in cleaned.lower()
    assert "**" not in cleaned and "^" not in cleaned and "`" not in cleaned and "🎉" not in cleaned


def test_silero_skips_punctuation_only_and_pipeline_recovers_on_bad_clause():
    synth = SpeechSynthesizer()
    synth._backend = "silero"
    chunks = asyncio.run(_collect_stream(synth.synthesize_stream("... 😊 ***", "neutral", "xenia")))
    assert chunks == []

    # Pipeline skips a single unpronounceable local clause instead of failing the whole reply
    core = Mock()
    core.write_pcm.return_value = True
    tts = Mock()
    spoken = []

    async def flaky_tts(clause, emotion, voice):
        spoken.append(clause)
        if "битый" in clause:
            raise RuntimeError("Local voice failed (ValueError)")
        yield PcmChunk(b"\x01\x02" * 480, 24000)

    tts.synthesize_stream = flaky_tts
    llm = Mock()

    async def fake_llm(*a, **k):
        yield "Первый битый фрагмент. Второй нормальный ответ."

    llm.stream = fake_llm
    from unittest.mock import AsyncMock
    pipe = Pipeline(core, Mock(), tts, llm, Mock(search=AsyncMock(return_value=[]), add=AsyncMock()))
    timings = asyncio.run(pipe.run("t_tts", 1, text="Тест", voice="xenia"))
    assert timings.status == "ok"
    assert len(spoken) == 2
    published = [json.loads(c.args[0]) for c in core.publish.call_args_list]
    assert not any(ev["type"] == "warning" for ev in published)


async def _collect_stream(aiter):
    return [c async for c in aiter]


# ---------------------------------------------------------------------------
# Steam library & installed game launch (never buys or installs)
# ---------------------------------------------------------------------------
def test_steam_library_and_installed_game_launch_only(env, monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", lambda target: opened.append(target))
    monkeypatch.setattr(pc_apps, "find_app_executable", lambda k: ["C:\\Steam\\steam.exe"] if k == "steam" else None)

    res_lib = asyncio.run(env.svc.pc.run("Открой библиотеку Steam", env.svc, env.svc.thread_id, env.emit))
    assert "Steam" in res_lib
    assert opened == ["steam://open/games"]

    # Unique installed game -> launches rungameid
    games = [
        {"appid": "570", "name": "Dota 2", "installdir": "dota 2 beta"},
        {"appid": "730", "name": "Counter-Strike 2", "installdir": "Counter-Strike Global Offensive"},
        {"appid": "10", "name": "Counter-Strike", "installdir": "Half-Life"},
    ]
    monkeypatch.setattr(pc_apps, "find_steam_games", lambda steam_root=None: games)
    opened.clear()
    res_game = asyncio.run(env.svc.pc.run("Запусти в Steam Dota 2", env.svc, env.svc.thread_id, env.emit))
    assert "Dota 2" in res_game
    assert opened == ["steam://rungameid/570"]

    # Uninstalled game -> honest refusal, zero launches
    opened.clear()
    res_missing = asyncio.run(env.svc.pc.run("Запусти в Steam Half-Life 3", env.svc, env.svc.thread_id, env.emit))
    assert "не найдена" in res_missing.lower() and not opened

    # Ambiguous installed games -> clarification -> user picks "1"
    res_amb = asyncio.run(env.svc.pc.run("Запусти в Steam Counter", env.svc, env.svc.thread_id, env.emit))
    assert "1." in res_amb and "2." in res_amb and not opened
    assert env.svc.pc_query("1") == "1"
    res_chosen = asyncio.run(env.svc.pc.run("1", env.svc, env.svc.thread_id, env.emit))
    assert "Counter-Strike" in res_chosen and len(opened) == 1 and opened[0].startswith("steam://rungameid/")


# ---------------------------------------------------------------------------
# Discord server + channel switch with honest verification
# ---------------------------------------------------------------------------
def test_discord_server_channel_switch_and_honest_failure_report(env):
    res = asyncio.run(env.svc.pc.run(
        "Открой Discord и перейди на сервер Работа в канал general", env.svc, env.svc.thread_id, env.emit
    ))
    assert "general" in res and ("focus", 40) in env.driver.events
    assert any(e[0] == "perform" and e[1] == 40 and e[2] == {"action": "type", "text": "general Работа"} for e in env.driver.events)

    # If Discord stays on the same unrelated channel title, report honestly
    env.driver.rows[3]["title"] = "#lobby — Discord"
    env.driver.discord_next_title = None
    res_unchanged = asyncio.run(env.svc.pc.run(
        "Открой канал announcements в дискорде", env.svc, env.svc.thread_id, env.emit
    ))
    assert "осталось на" in res_unchanged.lower()


# ---------------------------------------------------------------------------
# Pause / Resume / Status / Queue & Transparent Annotations
# ---------------------------------------------------------------------------
def test_task_pause_status_resume_queue_and_annotation_rendering(env):
    # Pause / status / resume lifecycle
    env.svc.pc._context.goal = "Прокрути вниз"
    env.svc.pc._context.paused_thread_id = env.svc.thread_id
    res_pause = asyncio.run(env.svc.pc.run("Приостанови задачу", env.svc, env.svc.thread_id, env.emit))
    assert "пауз" in res_pause.lower()
    res_status = asyncio.run(env.svc.pc.run("Что ты сейчас делаешь?", env.svc, env.svc.thread_id, env.emit))
    assert "пауз" in res_status.lower()
    res_resume = asyncio.run(env.svc.pc.run("Продолжи задачу", env.svc, env.svc.thread_id, env.emit))
    assert res_resume == "Готово."
    assert any(e[0] == "perform" and e[2]["action"] == "scroll" for e in env.driver.events)

    # Queued follow-up task runs after current task and stop() clears queue
    env.driver.events.clear()
    assert env.svc.pc.enqueue_task("Прокрути вниз") is True
    assert env.svc.pc.task_context()["queued"] == 1
    res_q = asyncio.run(env.svc.pc.run("Переключись на Блокнот", env.svc, env.svc.thread_id, env.emit))
    assert "Готово" in res_q
    assert env.svc.pc.task_context()["queued"] == 0

    # Transparent annotation renderer produces valid BGRA + clear command works
    rendered = pc_cursor._render_annotation(
        144,
        box=(200, 150, 120, 40),
        label="Поиск",
        arrow=(100, 100, 200, 150),
        stroke=[(50, 50), (80, 70), (110, 60)],
        monitor_bounds=(0, 0, 1920, 1080),
    )
    assert rendered is not None
    x0, y0, (w, h), pixels = rendered
    assert w > 120 and h > 40 and len(pixels) == w * h * 4
    with patch.object(pc_cursor, "clear_annotations") as clr:
        res_clr = asyncio.run(env.svc.pc.run("Убери пометки", env.svc, env.svc.thread_id, env.emit))
        assert "пометки" in res_clr.lower()
        clr.assert_called_once()


def test_desktop_annotations_win32_thread_affinity_for_clear_and_timer(monkeypatch):
    import ctypes
    import sys

    caller_tid = threading.get_ident()
    events = []
    destroyed = threading.Event()
    shown = threading.Event()
    next_hwnd = {"v": 9000}
    gdi_delete = ctypes.windll.gdi32.DeleteObject
    gdi_delete.argtypes = [ctypes.c_void_p]

    def fake_create_window(*args):
        next_hwnd["v"] += 1
        hwnd = next_hwnd["v"]
        events.append(("create", hwnd, threading.get_ident()))
        return hwnd

    def fake_show_window(hwnd, cmd):
        events.append(("show", hwnd, threading.get_ident()))
        shown.set()
        return 1

    def fake_destroy_window(hwnd):
        events.append(("destroy", hwnd, threading.get_ident()))
        destroyed.set()
        return 1

    fake_gui = SimpleNamespace(
        CreateWindowEx=fake_create_window,
        CreateCompatibleDC=lambda hdc: 7001,
        SelectObject=lambda dc, obj: 7002,
        UpdateLayeredWindow=lambda *args: 1,
        ShowWindow=fake_show_window,
        DeleteObject=lambda h: (gdi_delete(h), 1)[1],
        DeleteDC=lambda dc: 1,
        DestroyWindow=fake_destroy_window,
    )
    monkeypatch.setitem(sys.modules, "win32gui", fake_gui)

    ann = pc_cursor.DesktopAnnotations()
    try:
        # 1) Show then clear() from caller thread -> CreateWindowEx and DestroyWindow
        #    MUST both execute on the same dedicated Win32 pump thread, never caller thread.
        assert ann.show(box=(100, 100, 120, 40), label="Кнопка", dwell=5.0) is True
        assert shown.wait(1.0)
        ann.clear()
        assert destroyed.wait(1.0)

        creates = [e for e in events if e[0] == "create"]
        destroys = [e for e in events if e[0] == "destroy"]
        assert len(creates) == 1 and len(destroys) == 1
        hwnd1, tid_create = creates[0][1], creates[0][2]
        hwnd1_d, tid_destroy = destroys[0][1], destroys[0][2]
        assert hwnd1 == hwnd1_d
        assert tid_create == tid_destroy
        assert tid_create != caller_tid

        # 2) Auto-clear via Win32 SetTimer dwell expiration MUST also destroy on the same thread.
        shown.clear()
        destroyed.clear()
        assert ann.show(box=(140, 140, 90, 36), label="Таймер", dwell=0.05) is True
        assert shown.wait(1.0)
        assert destroyed.wait(1.5)

        creates2 = [e for e in events if e[0] == "create"]
        destroys2 = [e for e in events if e[0] == "destroy"]
        assert len(creates2) == 2 and len(destroys2) == 2
        assert creates2[1][1] == destroys2[1][1]
        assert creates2[1][2] == destroys2[1][2] == tid_create
    finally:
        ann.close()
    assert ann._thread is not None and not ann._thread.is_alive()


# ---------------------------------------------------------------------------
# Normal Chat vs Explicit PC Action Separation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("chat_question", [
    "Сколько будет 17 умножить на 23?",
    "Что такое чёрная дыра?",
    "Расскажи анекдот",
    "Почему небо голубое?",
])
def test_ordinary_chat_never_routes_to_pc_control(env, chat_question):
    assert env.svc.pc_query(chat_question) is None


@pytest.mark.parametrize("raw,expected", [
    ("Отображать как 391", "391"),
    ("Дисплей: 391", "391"),
    ("Display is 391", "391"),
    ("Результат: 42,5", "42,5"),
])
def test_read_calculator_result_strips_locale_prefixes(monkeypatch, raw, expected):
    d = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    d.check = lambda hwnd, cancel: None
    d.user = SimpleNamespace(
        SetThreadDpiAwarenessContext=lambda ctx: 1,
    )

    class _FakeEl:
        CurrentName = raw

    class _FakeRoot:
        CurrentNativeWindowHandle = 99

        def FindFirst(self, scope, cond):
            return _FakeEl()

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def ElementFromHandle(self, hwnd):
            return _FakeRoot()

        def CreatePropertyCondition(self, prop, val):
            return (prop, val)

    fake_uia = SimpleNamespace(UIA_AutomationIdPropertyId=1, TreeScope_Descendants=4)
    from astra_assistant.app import pc_independent
    monkeypatch.setattr(pc_independent, "_client", lambda: _FakeClient())
    monkeypatch.setattr(pc_independent, "_automation", lambda: fake_uia)
    assert d.read_calculator_result(99, threading.Event()) == expected

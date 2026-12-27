"""End-to-end tests for Skydive-style hands-free voice control across all apps,
Calculator deterministic launch+compute, Browser tab/dialog safety, YouTube constraint
stripping, and voice-resolvable confirmations through Runtime + Pipeline + PCControl."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import time
from types import SimpleNamespace

import pytest

from app.assistant_services import AssistantServices
from app.pc_live import LiveDesktop
from app.pipeline import Pipeline
from app.runtime import Runtime
from app import pc_control, pc_vision


class _FakeDriver:
    def __init__(self, rows, *, active=None, calc_display="391", has_dialog=False,
                 with_open_browser_url=True):
        self._rows = [dict(r) for r in rows]
        self.active = active if active is not None else (rows[0]["id"] if rows else 0)
        self.calc_display = calc_display
        self.has_dialog = has_dialog
        self.events = []
        self.opened_urls = []
        if with_open_browser_url:
            self.open_browser_url = self._open_browser_url

    def _open_browser_url(self, url, *, app=None, new_tab=True):
        self.events.append(("open_browser_url", url, app, new_tab))
        if not new_tab:
            return False
        self.opened_urls.append((url, app, new_tab))
        return True

    def has_active_dialog(self, hwnd):
        self.events.append(("has_active_dialog", hwnd))
        return bool(self.has_dialog)

    def windows(self, only=None):
        if only is not None:
            return [dict(r) for r in self._rows if r["id"] == only]
        return [dict(r) for r in self._rows]

    def foreground(self):
        return self.active

    def prepare_live(self, active, cancel):
        return active if active is not None else self.active

    @contextmanager
    def watch(self, cancel):
        yield

    def focus(self, hwnd, cancel):
        self.events.append(("focus", hwnd))
        self.active = hwnd

    def begin_task(self, ids, cancel):
        self.events.append(("begin_task", tuple(ids)))
        if ids:
            self.active = ids[0]

    def area(self, hwnd):
        return (0, 0, 800, 600)

    def check(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError

    def field(self, hwnd):
        return ("Edit", 1)

    def perform(self, action, hwnd, area, cancel):
        if cancel.is_set():
            raise InterruptedError
        self.events.append(("perform", hwnd, dict(action)))

    def close_window(self, hwnd, cancel, *, allow_unsaved=False):
        self.events.append(("close_window", hwnd, allow_unsaved))
        self._rows = [r for r in self._rows if r["id"] != hwnd]
        return "closed"

    def window_action(self, hwnd, op, cancel):
        self.events.append(("window_action", hwnd, op))
        return op

    def refresh_title(self, hwnd, cancel):
        self.events.append(("refresh_title", hwnd))
        for r in self._rows:
            if r["id"] == hwnd:
                return r["title"]
        return ""

    def read_calculator_result(self, hwnd, cancel):
        self.events.append(("read_calculator_result", hwnd))
        return self.calc_display


def _make_svc(tmp_path, *, rows, active=None, pc_mode="review", hands_free=True,
              wake_only=False, calc_display="391", has_dialog=False,
              with_open_browser_url=True):
    svc = AssistantServices(root=tmp_path)
    profile = dict(svc.profile, wake_only=wake_only, volume=100)
    svc.save(profile=profile, pc_mode=pc_mode)
    driver = _FakeDriver(rows, active=active, calc_display=calc_display,
                         has_dialog=has_dialog, with_open_browser_url=with_open_browser_url)
    svc.pc.driver_factory = lambda: driver
    live = LiveDesktop(lambda: driver.foreground())
    live.hands_free = hands_free
    svc.pc.live = live
    emitted = []

    def emit(kind, **payload):
        emitted.append((kind, payload))

    return svc, driver, emitted


# ---------------------------------------------------------------------------
# Defect 1: Calculator launch + compute (deterministic, never OCR vision)
# ---------------------------------------------------------------------------

def test_calc_open_and_compute_deterministic_in_review_mode_hands_free(tmp_path, monkeypatch):
    """Voice 'Открой Калькулятор и вычисли в нём 17 умножить на 23' launches Calculator,
    computes 17*23 deterministically, verifies 391, never enters vision, and needs no review."""
    svc, driver, emitted = _make_svc(
        tmp_path,
        rows=[{"id": 10, "pid": 100, "app": "chrome.exe", "title": "Chrome"}],
        active=10,
        pc_mode="review",
        calc_display="391",
    )

    def fake_launch(launch, cancel=None):
        driver._rows.append({"id": 20, "pid": 200, "app": "CalculatorApp.exe", "title": "Калькулятор"})
        driver.active = 20
        return "Готово."

    monkeypatch.setattr(svc, "finish_launch", fake_launch)
    monkeypatch.setattr(
        pc_vision, "propose",
        lambda *a, **k: pytest.fail("Calculator compute must NEVER fall through to cloud vision!"),
    )

    query = "Открой Калькулятор и вычисли в нём 17 умножить на 23"
    assert svc.pc_query(query) is not None

    reply = asyncio.run(svc.pc.run(query, svc, svc.thread_id, emitted.append if False else (lambda k, **p: emitted.append((k, p))), microphone=True))
    assert reply == "В Калькуляторе: 391."
    assert not any(k == "pc.review" for k, _ in emitted)
    typed = [ev[2]["text"] for ev in driver.events if ev[0] == "perform" and ev[2].get("action") == "type"]
    assert typed == ["17*23"]
    assert ("read_calculator_result", 20) in driver.events


def test_calc_ordinary_chat_question_never_opens_calculator(tmp_path):
    svc, _, _ = _make_svc(tmp_path, rows=[], pc_mode="direct")
    assert svc.pc_query("Сколько будет 17 умножить на 23?") is None
    assert svc.pc_query("17 умножить на 23?") is None


# ---------------------------------------------------------------------------
# Defect 2: Browser existing-tab & active-dialog protection
# ---------------------------------------------------------------------------

def test_browser_open_url_uses_new_tab_ipc_never_overwrites_active_tab(tmp_path):
    """Opening example.com must use open_browser_url(..., new_tab=True) and never send
    Ctrl+L / Enter to Chrome with an open ChatGPT tab and active modal dialog."""
    svc, driver, emitted = _make_svc(
        tmp_path,
        rows=[{"id": 30, "pid": 300, "app": "chrome.exe", "title": "ChatGPT — Google Chrome"}],
        active=30,
        pc_mode="review",
        has_dialog=True,
        with_open_browser_url=True,
    )
    query = "Открой сайт example.com в браузере"
    assert svc.pc_query(query) is not None
    reply = asyncio.run(svc.pc.run(query, svc, svc.thread_id, lambda k, **p: emitted.append((k, p)), microphone=True))
    assert "example.com" in reply
    assert driver.opened_urls == [("https://example.com", "браузер", True)]
    # Zero keystrokes sent to the existing Chrome window or its modal dialog!
    assert not any(ev[0] == "perform" for ev in driver.events)


def test_browser_same_tab_blocks_when_active_dialog_is_open(tmp_path):
    """Explicit current-tab navigation must abort safely when Chrome has an active modal dialog."""
    svc, driver, emitted = _make_svc(
        tmp_path,
        rows=[{"id": 30, "pid": 300, "app": "chrome.exe", "title": "ChatGPT — Google Chrome"}],
        active=30,
        pc_mode="direct",
        has_dialog=True,
        with_open_browser_url=True,
    )
    query = "Открой сайт example.com в браузере в текущей вкладке"
    reply = asyncio.run(svc.pc.run(query, svc, svc.thread_id, lambda k, **p: emitted.append((k, p)), microphone=True))
    assert "диалог" in reply.casefold()
    assert not driver.opened_urls
    assert not any(ev[0] == "perform" for ev in driver.events)


def test_browser_fallback_keyboard_uses_ctrl_t_and_checks_dialog(tmp_path):
    """If driver lacks open_browser_url, fallback sends Ctrl+T (not Ctrl+L) only if no dialog."""
    svc, driver, emitted = _make_svc(
        tmp_path,
        rows=[{"id": 30, "pid": 300, "app": "chrome.exe", "title": "ChatGPT — Google Chrome"}],
        active=30,
        pc_mode="direct",
        has_dialog=False,
        with_open_browser_url=False,
    )
    reply = asyncio.run(svc.pc.run("Открой сайт example.com в браузере", svc, svc.thread_id,
                                   lambda k, **p: emitted.append((k, p)), microphone=True))
    assert "example.com" in reply
    performs = [ev[2] for ev in driver.events if ev[0] == "perform"]
    assert performs[0] == {"action": "key", "keys": ["ctrl", "t"]}
    assert performs[1] == {"action": "type", "text": "https://example.com"}
    assert performs[2] == {"action": "key", "keys": ["enter"]}
    assert ("has_active_dialog", 30) in driver.events


# ---------------------------------------------------------------------------
# Defect 3: YouTube search constraint separation (punctuated + Vosk unpunctuated)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase", [
    "Найди на YouTube видео о космосе. Покажи результаты поиска, не запускай видео",
    "найди на ютубе видео о космосе покажи результаты поиска не запускай видео",
])
def test_youtube_search_strips_constraints_and_opens_results_in_new_tab(tmp_path, phrase):
    svc, driver, emitted = _make_svc(
        tmp_path,
        rows=[{"id": 30, "pid": 300, "app": "chrome.exe", "title": "Google Chrome"}],
        active=30,
        pc_mode="review",
        with_open_browser_url=True,
    )
    query = svc.pc_query(phrase)
    assert query is not None
    reply = asyncio.run(svc.pc.run(query, svc, svc.thread_id, lambda k, **p: emitted.append((k, p)), microphone=True))
    assert "о космосе" in reply
    assert "не запускай" not in reply.casefold()
    assert len(driver.opened_urls) == 1
    url, app_name, new_tab = driver.opened_urls[0]
    assert url == "https://www.youtube.com/results?search_query=%D0%BE+%D0%BA%D0%BE%D1%81%D0%BC%D0%BE%D1%81%D0%B5"
    assert app_name in ("браузер", "chrome.exe", None)
    assert new_tab is True


# ---------------------------------------------------------------------------
# Defect 4: Hands-free safe close (Calculator) vs voice-confirmed close (Notepad)
# ---------------------------------------------------------------------------

def test_voice_close_calculator_hands_free_in_review_mode(tmp_path):
    """Spoken 'Астра, закрой калькулятор' closes Calculator directly without review modal."""
    svc, driver, emitted = _make_svc(
        tmp_path,
        rows=[{"id": 20, "pid": 200, "app": "CalculatorApp.exe", "title": "Калькулятор"}],
        active=20,
        pc_mode="review",
    )
    called, line = svc.addressed("Астра, закрой калькулятор", strict=True)
    assert called and svc.accepts_speech("Астра, закрой калькулятор")
    query = svc.pc_query(line)
    assert query is not None
    reply = asyncio.run(svc.pc.run(query, svc, svc.thread_id, lambda k, **p: emitted.append((k, p)), microphone=True))
    assert "Закры" in reply
    assert ("close_window", 20, True) in driver.events
    assert not any(k == "pc.review" for k, _ in emitted)


def test_voice_mode_switching_persists_direct_and_review(tmp_path):
    svc, _, emitted = _make_svc(tmp_path, rows=[], pc_mode="review")
    assert svc.pc_query("включи режим сразу") is not None
    r1 = asyncio.run(svc.pc.run("включи режим сразу", svc, svc.thread_id,
                                lambda k, **p: emitted.append((k, p)), microphone=True))
    assert svc.pc_mode == "direct"
    assert "Сразу" in r1
    r2 = asyncio.run(svc.pc.run("переключи на режим с проверкой", svc, svc.thread_id,
                                lambda k, **p: emitted.append((k, p)), microphone=True))
    assert svc.pc_mode == "review"
    assert "проверкой" in r2


# ---------------------------------------------------------------------------
# Defect 4 (Universal): Voice-resolvable _review() through Runtime + Pipeline
# ---------------------------------------------------------------------------

class _FakeCore:
    def __init__(self, *, cancel_on_second_write=False):
        self.events = []
        self._capturing = True
        self._epoch = 0
        self._cancelled = set()
        self.written_epochs = []
        self.cancel_on_second_write = cancel_on_second_write
        self._writes = 0

    def capture_running(self):
        return self._capturing

    def begin_playback(self):
        self._epoch += 1
        return self._epoch

    def cancel_playback(self, epoch):
        self._cancelled.add(epoch)
        return True

    def write_pcm(self, epoch, block, rate):
        self._writes += 1
        if self.cancel_on_second_write and self._writes == 1:
            # Simulate Rust barge-in cancelling playback of the review prompt!
            self._cancelled.add(epoch)
            return False
        if epoch in self._cancelled:
            return False
        self.written_epochs.append(epoch)
        return True

    def drain_playback(self, epoch):
        return epoch not in self._cancelled

    def publish(self, raw):
        self.events.append(json.loads(raw))

    def set_speech_pause(self, ms):
        pass

    def set_wake_only(self, enabled):
        pass


class _FakeSTT:
    process = object()

    def __init__(self, responses):
        self.responses = list(responses)

    async def transcribe(self, pcm, sample_rate):
        return self.responses.pop(0) if self.responses else ""


class _FakeTTS:
    def __init__(self):
        self.clauses = []
        self.cache = {}

    async def synthesize_stream(self, text, emotion, voice):
        self.clauses.append(text)
        yield SimpleNamespace(pcm=b"\x01\x00" * 320, sample_rate=16000)


class _FakeMemory:
    async def search(self, *a, **k):
        return []

    async def facts(self, *a, **k):
        return []

    async def add_turn(self, *a, **k):
        pass


def _make_runtime(tmp_path, *, rows, stt_responses=(), pc_mode="review", wake_only=False,
                  cancel_on_prompt_write=False, provider="none", model=""):
    core = _FakeCore(cancel_on_second_write=cancel_on_prompt_write)
    stt = _FakeSTT(stt_responses)
    tts = _FakeTTS()
    svc = AssistantServices(root=tmp_path)
    profile = dict(svc.profile, wake_only=wake_only, volume=100, provider=provider, model=model)
    svc.save(profile=profile, pc_mode=pc_mode)
    driver = _FakeDriver(rows, active=rows[0]["id"] if rows else 0)
    svc.pc.driver_factory = lambda: driver
    live = LiveDesktop(lambda: driver.foreground())
    live.hands_free = not wake_only
    svc.pc.live = live

    rt = Runtime.__new__(Runtime)
    rt.native = None
    rt.core = core
    rt.local = stt
    rt.services = svc
    rt.access = SimpleNamespace(effective=lambda v: "xenia")
    rt.pipeline = Pipeline(core, stt, tts, svc, _FakeMemory(), fast_path=svc.action, services=svc)
    rt.on_system_event = lambda *a: None
    rt.started = None
    rt.turn = rt.turn_id = rt.epoch = None
    rt.active_voice = ""
    rt.tasks = set()
    rt.mic_warmup = None
    rt._output_idle = None
    rt._output_timeout = 3
    rt._closing = __import__("threading").Event()
    rt._listening_generation = 1
    rt._native_speech = None
    rt._speech_pc_seq = None
    rt._recognition = None
    rt._speech_turn = None
    rt._pc_stop_state = Runtime._new_pc_state()
    return rt, core, tts, driver


async def _wait_for(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


def test_runtime_voice_confirms_unsaved_notepad_close_even_with_barge_in(tmp_path):
    """Full Runtime + Pipeline + PCControl flow:
    1. User says 'Закрой блокнот' (unsaved '*Заметка — Блокнот' -> requires confirmation).
    2. Astra opens _review(), speaks echo-safe prompt (NO literal 'да, разрешаю'!).
    3. User barges in mid-prompt (Rust cancels prompt epoch + emits speech.start + barge_in).
    4. User says 'Да, разрешаю' -> _review() resolves hands-free, emits pc.review.done,
       closes Notepad, renews playback epoch, and speaks final confirmation!"""
    rows = [{"id": 50, "pid": 500, "app": "notepad.exe", "title": "*Заметка — Блокнот"}]
    rt, core, tts, driver = _make_runtime(
        tmp_path,
        rows=rows,
        stt_responses=["Закрой блокнот", "Да, разрешаю"],
        pc_mode="direct",
        cancel_on_prompt_write=True,
    )

    async def scenario():
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        rt.handle({"type": "speech.start"}, b"")
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x01" * 160)
        assert await _wait_for(lambda: rt.services.pc.has_pending_review(rt.services.thread_id))
        assert await _wait_for(lambda: len(tts.clauses) >= 1)
        prompt_spoken = tts.clauses[0].casefold()
        assert "подтвердите голосом" in prompt_spoken
        # Anti-self-approval invariant: never speak the literal approval phrase into speakers!
        assert "да, разрешаю" not in prompt_spoken
        assert "разрешаю" not in prompt_spoken

        # Simulate barge-in while prompt was playing + spoken approval!
        rt.handle({"type": "barge_in", "epoch": rt.epoch}, b"")
        rt.handle({"type": "speech.start"}, b"")
        assert rt.services.pc.has_pending_review(rt.services.thread_id), "barge_in/speech.start must NOT kill pending _review!"
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x02" * 160)

        assert await _wait_for(lambda: any(e["type"] == "chat.done" for e in core.events))
        await asyncio.gather(*list(rt.tasks), return_exceptions=True)

    asyncio.run(scenario())
    assert ("close_window", 50, True) in driver.events
    assert any(e["type"] == "pc.review.done" for e in core.events)
    done = next(e for e in core.events if e["type"] == "chat.done")
    assert not done["cancelled"]
    assert "Закры" in done["text"]
    # Final answer actually played on a renewed playback epoch after barge-in!
    assert len(core.written_epochs) >= 1
    assert any("Закры" in c for c in tts.clauses)


def test_runtime_voice_denies_review_and_ignores_foreign_assistant(tmp_path):
    """Foreign assistant 'Алиса, да' must NOT approve; spoken 'Отмена' cancels cleanly."""
    rows = [{"id": 50, "pid": 500, "app": "notepad.exe", "title": "*Заметка — Блокнот"}]
    rt, core, tts, driver = _make_runtime(
        tmp_path,
        rows=rows,
        stt_responses=["Закрой блокнот", "Алиса, да", "Отмена"],
        pc_mode="direct",
    )

    async def scenario():
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x01" * 160)
        assert await _wait_for(lambda: rt.services.pc.has_pending_review(rt.services.thread_id))

        # Foreign assistant must be ignored; review stays pending!
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x02" * 160)
        await asyncio.sleep(0.08)
        assert rt.services.pc.has_pending_review(rt.services.thread_id)
        assert not any(ev[0] == "close_window" for ev in driver.events)

        # User denies by voice.
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x03" * 160)
        assert await _wait_for(lambda: any(e["type"] == "chat.done" for e in core.events))
        await asyncio.gather(*list(rt.tasks), return_exceptions=True)

    asyncio.run(scenario())
    assert not any(ev[0] == "close_window" for ev in driver.events)
    done = next(e for e in core.events if e["type"] == "chat.done")
    assert "Остановлено" in done["text"]


def test_runtime_wake_only_blocks_unaddressed_approval_allows_cancel(tmp_path):
    """In wake_only=True mode, unaddressed 'Да' must NOT approve; 'Астра, да' approves."""
    rows = [{"id": 50, "pid": 500, "app": "notepad.exe", "title": "*Заметка — Блокнот"}]
    rt, core, tts, driver = _make_runtime(
        tmp_path,
        rows=rows,
        stt_responses=["Астра, закрой блокнот", "Да", "Астра, да"],
        pc_mode="direct",
        wake_only=True,
    )

    async def scenario():
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x01" * 160)
        assert await _wait_for(lambda: rt.services.pc.has_pending_review(rt.services.thread_id))

        # Unaddressed "Да" in wake_only mode MUST NOT approve!
        rt.handle({"type": "speech.start"}, b"")
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x02" * 160)
        await asyncio.sleep(0.08)
        assert rt.services.pc.has_pending_review(rt.services.thread_id)
        assert not any(ev[0] == "close_window" for ev in driver.events)

        # Addressed "Астра, да" approves cleanly!
        rt.handle({"type": "speech.start"}, b"")
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x03" * 160)
        assert await _wait_for(lambda: any(e["type"] == "chat.done" for e in core.events))
        await asyncio.gather(*list(rt.tasks), return_exceptions=True)

    asyncio.run(scenario())
    assert ("close_window", 50, True) in driver.events


def test_voice_review_window_selection_and_ambiguity_safety(tmp_path):
    """Multi-window review with no suggested_index rejects bare 'Да' and accepts 'Второе'."""
    rows = [
        {"id": 101, "pid": 1, "app": "mspaint.exe", "title": "Рисунок1 — Paint"},
        {"id": 102, "pid": 2, "app": "excel.exe", "title": "Отчёт — Excel"},
    ]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=999, pc_mode="review")

    async def scenario():
        query = svc.pc_query("ПК, нажми Ctrl+S")
        task = asyncio.create_task(
            svc.pc.run(query, svc, svc.thread_id,
                       lambda k, **p: emitted.append((k, p)), microphone=True)
        )
        assert await _wait_for(lambda: svc.pc.has_pending_review(svc.thread_id))
        # Ambiguous multi-window review (active=999 not in rows -> suggested_index=None):
        # bare "Да" must NOT guess window 0!
        assert svc.pc.try_voice_resolve_review(svc.thread_id, "Да") is None
        assert svc.pc.has_pending_review(svc.thread_id)
        # Explicit "Второе" selects Excel (hwnd 102)!
        assert svc.pc.try_voice_resolve_review(svc.thread_id, "Второе") == "approved"
        return await task

    reply = asyncio.run(scenario())
    assert reply == "Готово."
    assert ("focus", 102) in driver.events
    assert ("perform", 102, {"action": "key", "keys": ["ctrl", "s"]}) in driver.events


def test_universal_cloud_task_voice_auto_start_and_remember_model(tmp_path, monkeypatch):
    """Any arbitrary app task (e.g. Paint/Telegram/Excel) in review mode can be launched
    hands-free into _auto_plan by saying 'Автоматически', and cloud_grant in direct mode
    can be persisted by saying 'Разрешить и запомнить'."""
    rows = [{"id": 77, "pid": 77, "app": "mspaint.exe", "title": "Безымянный — Paint"}]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=77, pc_mode="review")
    svc.save(profile=dict(svc.profile, provider="deepseek", model="deepseek-chat"), pc_mode="review")

    auto_calls = []

    async def fake_auto_plan(driver_arg, chosen_rows, *args, **kwargs):
        auto_calls.append([r["id"] for r in chosen_rows])
        return "Выполнено шагов — 1. Нарисовала круг в Paint."

    monkeypatch.setattr(svc.pc, "_auto_plan", fake_auto_plan)

    async def fake_step_plan(driver_arg, chosen, *args, **kwargs):
        assert chosen["id"] == 77
        return "Шаг в Paint."

    monkeypatch.setattr(svc.pc, "_plan", fake_step_plan)

    async def scenario_review_auto():
        query = svc.pc_query("ПК, в окне Paint нарисуй круг")
        task = asyncio.create_task(
            svc.pc.run(query, svc, svc.thread_id,
                       lambda k, **p: emitted.append((k, p)), microphone=True)
        )
        assert await _wait_for(lambda: svc.pc.has_pending_review(svc.thread_id))
        assert svc.pc.try_voice_resolve_review(svc.thread_id, "Автоматически") == "started"
        return await task

    res = asyncio.run(scenario_review_auto())
    assert "Нарисовала круг в Paint" in res
    assert auto_calls == [[77]]

    # Now switch to direct mode and verify 'Разрешить и запомнить' persists pc_cloud=True.
    svc.save(pc_mode="direct")
    assert svc.pc_cloud is False

    async def scenario_direct_remember():
        task = asyncio.create_task(
            svc.pc.run("В Paint нарисуй квадрат", svc, svc.thread_id,
                       lambda k, **p: emitted.append((k, p)), microphone=True)
        )
        assert await _wait_for(lambda: svc.pc.has_pending_review(svc.thread_id))
        assert svc.pc.try_voice_resolve_review(svc.thread_id, "Разрешить и запомнить") == "remembered"
        return await task

    res2 = asyncio.run(scenario_direct_remember())
    assert res2 == "Шаг в Paint."
    assert auto_calls == [[77]]
    assert svc.pc_cloud is True


def test_runtime_unrelated_spoken_command_cancels_review_and_executes(tmp_path):
    """Speaking a brand-new command while _review() is open cancels review and runs the new command."""
    rows = [{"id": 50, "pid": 500, "app": "notepad.exe", "title": "*Заметка — Блокнот"}]
    rt, core, tts, driver = _make_runtime(
        tmp_path,
        rows=rows,
        stt_responses=["Закрой блокнот", "Который час"],
        pc_mode="direct",
    )

    async def scenario():
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x01" * 160)
        assert await _wait_for(lambda: rt.services.pc.has_pending_review(rt.services.thread_id))

        # User ignores review and asks for the time instead.
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x02" * 160)
        assert await _wait_for(lambda: any(
            e["type"] == "chat.done" and "Сейчас " in e.get("text", "") for e in core.events
        ))
        await asyncio.gather(*list(rt.tasks), return_exceptions=True)

    asyncio.run(scenario())
    assert not any(ev[0] == "close_window" for ev in driver.events)
    assert any(e["type"] == "chat.done" and "Сейчас " in e.get("text", "") for e in core.events)


def test_empty_tab_notepad_command_routes_locally_and_protects_nonempty_tab(tmp_path, monkeypatch):
    """'В текущей пустой вкладке Блокнота напиши: Привет, Astra!' must:
    1) route locally with verified Notepad readback (never cloud vision),
    2) succeed on an empty tab,
    3) fail closed on a non-empty tab like 'Проверка 123' without modifying it."""
    from tests.test_skydive_e2e_voice_notepad import _make_env

    monkeypatch.setattr(
        pc_vision, "propose",
        lambda *a, **k: pytest.fail("Empty-tab Notepad typing must NEVER fall through to cloud vision!"),
    )

    phrase = "В текущей пустой вкладке Блокнота напиши: Привет, Astra!"

    # Case 1: Empty tab -> writes and verifies cleanly.
    env_empty = _make_env(tmp_path / "empty", initial_text="", pc_mode="direct")
    assert env_empty.svc.pc_query(phrase) is not None
    reply_empty = asyncio.run(env_empty.send(phrase, spoken=False))
    assert reply_empty == "Готово."
    assert env_empty.drv.doc.text == "Привет, Astra!"

    # Case 2: Non-empty tab ('Проверка 123') -> fails closed without touching document!
    env_full = _make_env(tmp_path / "full", initial_text="Проверка 123", pc_mode="direct")
    reply_full = asyncio.run(env_full.send(phrase, spoken=False))
    assert "не пуста" in reply_full.casefold()
    assert env_full.drv.doc.text == "Проверка 123"
    assert not any(ev[0] == "perform" for ev in env_full.drv.events)


def test_universal_active_window_actions_work_in_any_app_hands_free(tmp_path):
    """Universal commands (Undo, Fullscreen, Maximize/Minimize, Save with voice confirm)
    work in ANY application (e.g. Blender / Excel / VLC), not just Calc/Discord/Notepad."""
    rows = [{"id": 88, "pid": 880, "app": "blender.exe", "title": "Scene.blend — Blender"}]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=88, pc_mode="review")
    emit = lambda k, **p: emitted.append((k, p))

    # 1. Undo (Ctrl+Z) hands-free in Blender.
    q_undo = svc.pc_query("Отмени последнее действие")
    assert q_undo is not None
    r_undo = asyncio.run(svc.pc.run(q_undo, svc, svc.thread_id, emit, microphone=True))
    assert "Отменяю" in r_undo
    assert ("perform", 88, {"action": "key", "keys": ["ctrl", "z"]}) in driver.events

    # 2. Fullscreen (F11) hands-free in Blender.
    q_fs = svc.pc_query("Сделай на весь экран")
    assert q_fs is not None
    r_fs = asyncio.run(svc.pc.run(q_fs, svc, svc.thread_id, emit, microphone=True))
    assert ("perform", 88, {"action": "key", "keys": ["f11"]}) in driver.events

    # 3. Maximize / Minimize window via window_action hands-free.
    q_max = svc.pc_query("Разверни окно")
    assert q_max is not None
    asyncio.run(svc.pc.run(q_max, svc, svc.thread_id, emit, microphone=True))
    assert ("window_action", 88, "maximize") in driver.events

    q_min = svc.pc_query("Сверни окно")
    assert q_min is not None
    asyncio.run(svc.pc.run(q_min, svc, svc.thread_id, emit, microphone=True))
    assert ("window_action", 88, "minimize") in driver.events

    # 4. Save file (Ctrl+S) asks voice-confirmable _review(), executes after voice "Да".
    q_save = svc.pc_query("Сохрани файл")
    assert q_save is not None

    async def save_with_voice_confirm():
        task = asyncio.create_task(svc.pc.run(q_save, svc, svc.thread_id, emit, microphone=True))
        assert await _wait_for(lambda: svc.pc.has_pending_review(svc.thread_id))
        assert svc.pc.try_voice_resolve_review(svc.thread_id, "Да") == "approved"
        return await task

    r_save = asyncio.run(save_with_voice_confirm())
    assert "Сохраняю" in r_save
    assert ("perform", 88, {"action": "key", "keys": ["ctrl", "s"]}) in driver.events


def test_universal_open_window_control_for_unregistered_portable_apps(tmp_path):
    """Any currently open app (e.g. Antigravity / portable OBS) can be switched to or closed
    by voice via open-window matching, while ordinary chat stays untouched."""
    rows = [{"id": 91, "pid": 910, "app": "Antigravity.exe", "title": "Workspace — Antigravity"}]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=91, pc_mode="direct")
    emit = lambda k, **p: emitted.append((k, p))

    # Switch to open portable app works.
    q_sw = svc.pc_query("Перейди в Antigravity")
    assert q_sw is not None and svc.accepts_speech("Перейди в Antigravity")
    res = asyncio.run(svc.pc.run(q_sw, svc, svc.thread_id, emit, microphone=True))
    assert ("focus", 91) in driver.events
    assert "активир" in res.casefold() or "открываю" in res.casefold() or "перехожу" in res.casefold()

    # Ordinary chat NEVER hijacked.
    assert svc.pc_query("Сколько планет в Солнечной системе?") is None
    assert svc.pc_query("Объясни, как работает Git") is None
    assert svc.pc_query("Открой секрет успеха") is None
    assert svc.pc_query("Закрой эту тему") is None


def test_universal_sensitive_cloud_task_asks_voice_review_instead_of_dead_end(tmp_path, monkeypatch):
    """In direct mode, a sensitive free-form cloud task (e.g. 'В Word сохрани документ как отчёт')
    must ask one-time voice-confirmable _review (no persistent grant) instead of dead-end refusal."""
    rows = [{"id": 66, "pid": 660, "app": "WINWORD.EXE", "title": "Документ1 — Word"}]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=66, pc_mode="direct")
    svc.save(profile=dict(svc.profile, provider="deepseek", model="deepseek-chat"), pc_mode="direct")
    svc.pc_cloud = True  # Even with pc_cloud=True, sensitive action MUST still ask one-time review!

    checked_steps = []

    async def fake_step(drv, chosen, *a, **k):
        checked_steps.append(chosen["id"])
        return "Выполнено шагов — 1. Сохранила документ."

    monkeypatch.setattr(svc.pc, "_plan", fake_step)
    emit = lambda k, **p: emitted.append((k, p))

    async def scenario():
        q = svc.pc_query("В Word сохрани документ как отчёт")
        assert q is not None
        task = asyncio.create_task(svc.pc.run(q, svc, svc.thread_id, emit, microphone=True))
        assert await _wait_for(lambda: svc.pc.has_pending_review(svc.thread_id))
        # Sensitive review must NOT offer rememberModel!
        rev = next(p for k, p in emitted if k == "pc.review")
        assert not rev.get("rememberModel")
        assert svc.pc.try_voice_resolve_review(svc.thread_id, "Да, разрешаю") == "approved"
        return await task

    reply = asyncio.run(scenario())
    assert "Сохранила документ" in reply
    assert checked_steps == [66]


def test_missing_paint_never_promises_launch_and_speaks_not_found(tmp_path, monkeypatch):
    """'Астра, открой Paint' when Paint is NOT installed must NEVER promise 'Сейчас открою Paint'
    and must immediately speak and report that Paint is not found."""
    from app import desktop_intents

    empty_sys = tmp_path / "Windows"
    (empty_sys / "System32").mkdir(parents=True)
    empty_local = tmp_path / "LocalAppData"
    empty_local.mkdir()
    monkeypatch.setenv("SystemRoot", str(empty_sys))
    monkeypatch.setenv("LOCALAPPDATA", str(empty_local))
    monkeypatch.setattr(desktop_intents.shutil, "which", lambda _name: None)

    rt, core, tts, _ = _make_runtime(
        tmp_path / "profile",
        rows=[],
        stt_responses=["Астра, открой Paint"],
        pc_mode="direct",
    )

    async def scenario():
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        rt.handle({"type": "speech", "vad_ms": 10}, b"\x00\x01" * 160)
        assert await _wait_for(lambda: any(e["type"] == "chat.done" for e in core.events))
        await asyncio.gather(*list(rt.tasks), return_exceptions=True)

    asyncio.run(scenario())
    done = next(e for e in core.events if e["type"] == "chat.done")
    assert "не удалось найти" in done["text"].casefold()
    assert "paint" in done["text"].casefold()
    assert "сейчас открою" not in done["text"].casefold()
    assert any("не удалось найти" in c.casefold() for c in tts.clauses)
    assert not any("сейчас открою" in c.casefold() for c in tts.clauses)


def test_missing_app_launch_never_promises_and_windowsapps_paint_resolves(tmp_path, monkeypatch):
    """Pre-launch validation rejects missing Firefox before speaking, and resolves MSIX Paint in WindowsApps."""
    from app import desktop_intents, pc_apps, pc_app_discovery

    # 1. Missing Firefox -> launch_error catches BEFORE CommandLaunch is ever created.
    monkeypatch.setattr(pc_apps, "find_app_executable", lambda _k: None)
    monkeypatch.setattr(pc_app_discovery, "resolve_installed_app", lambda _n: None)
    svc = AssistantServices(root=tmp_path / "svc")
    res = svc.plan_action("Астра, открой Firefox", None, microphone=True)
    assert isinstance(res, str)
    assert "не удалось найти" in res.casefold() and "firefox" in res.casefold()

    # 2. MSIX Store Paint in LOCALAPPDATA\Microsoft\WindowsApps\mspaint.exe resolves cleanly.
    empty_sys = tmp_path / "Windows"
    (empty_sys / "System32").mkdir(parents=True)
    winapps = tmp_path / "LocalAppData" / "Microsoft" / "WindowsApps"
    winapps.mkdir(parents=True)
    fake_paint = winapps / "mspaint.exe"
    fake_paint.write_bytes(b"MZ")
    monkeypatch.setenv("SystemRoot", str(empty_sys))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.setattr(desktop_intents.shutil, "which", lambda _name: None)
    assert desktop_intents.desktop_launch_error("paint") is None


def test_explorer_open_downloads_folder_navigates_locally_never_rejected_as_launch(tmp_path):
    """'В Проводнике открой папку Загрузки' must navigate inside existing Explorer via Ctrl+L
    without returning 'Запуск доступен для встроенных программ...' or calling cloud vision."""
    from pathlib import Path

    rows = [{"id": 44, "pid": 440, "app": "explorer.exe", "title": "Этот компьютер — Проводник"}]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=44, pc_mode="review")
    emit = lambda k, **p: emitted.append((k, p))

    q = svc.pc_query("В Проводнике открой папку Загрузки")
    assert q is not None
    reply = asyncio.run(svc.pc.run(q, svc, svc.thread_id, emit, microphone=False))
    assert "Запуск доступен" not in reply
    assert "Загрузки" in reply
    performs = [ev[2] for ev in driver.events if ev[0] == "perform"]
    assert performs[0] == {"action": "key", "keys": ["ctrl", "l"]}
    assert performs[1]["action"] == "type"
    assert ("Downloads" in performs[1]["text"]) or (performs[1]["text"] == "shell:Downloads")
    assert performs[2] == {"action": "key", "keys": ["enter"]}


def test_in_app_open_commands_never_rejected_as_os_launch_while_cmd_stays_blocked(tmp_path, monkeypatch):
    """In-app 'открой/запусти ...' when a target app is named (Telegram, Word, Explorer custom folder)
    must route to the target window instead of 'Запуск доступен...', while cmd.exe stays blocked."""
    rows = [
        {"id": 55, "pid": 550, "app": "telegram.exe", "title": "Telegram"},
        {"id": 44, "pid": 440, "app": "explorer.exe", "title": "Проводник"},
    ]
    svc, driver, emitted = _make_svc(tmp_path, rows=rows, active=55, pc_mode="direct")
    svc.save(profile=dict(svc.profile, provider="deepseek", model="deepseek-chat"), pc_mode="direct")
    svc.pc_cloud = True
    emit = lambda k, **p: emitted.append((k, p))

    step_targets = []

    async def fake_step(drv, chosen, _s, _t, _p, _m, goal, *a, **k):
        step_targets.append((chosen["app"], goal))
        return f"Выполнено в {chosen['app']}."

    monkeypatch.setattr(svc.pc, "_plan", fake_step)

    # 1. In Telegram -> routes cleanly into Telegram, never rejected as OS launch!
    r1 = asyncio.run(svc.pc.run(svc.pc_query("В Telegram открой Избранное"), svc, svc.thread_id, emit))
    assert "Запуск доступен" not in r1
    assert step_targets[-1] == ("telegram.exe", "открой Избранное")

    # 2. In Explorer custom subfolder -> routes cleanly into Explorer, never rejected as OS launch!
    r2 = asyncio.run(svc.pc.run(svc.pc_query("В Проводнике открой папку Проекты"), svc, svc.thread_id, emit))
    assert "Запуск доступен" not in r2
    assert step_targets[-1] == ("explorer.exe", "открой папку Проекты")

    # 3. Dangerous shell executable inside or outside target stays strictly blocked!
    r3 = asyncio.run(svc.pc.run("В Проводнике запусти cmd.exe", svc, svc.thread_id, emit))
    assert "Запуск доступен" in r3
    r4 = asyncio.run(svc.pc.run("запусти cmd.exe", svc, svc.thread_id, emit))
    assert "Запуск доступен" in r4





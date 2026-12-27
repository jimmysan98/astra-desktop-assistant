"""End-to-end mock tests for natural voice/text Notepad editing, multi-turn clarification, and consent."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.bridge import AstraBridge
from astra_assistant.app.command_bar import CommandBar
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pc_control import STOPPED
from astra_assistant.app.pc_live import LiveDesktop
from astra_assistant.app.pc_notepad import Document
from astra_assistant.app.pipeline import Pipeline


class _FakeNotepadDriver:
    """Deterministic driver implementing Astra 6.3's strict Document contract."""

    def __init__(self, *, initial_text: str = "", title: str = "Без имени — Блокнот",
                 pid: int = 11988, hwnd: int = 200, field_hwnd: int = 201,
                 open_notepad: bool = True, mismatch_after: bool = False):
        self.hwnd = hwnd
        self.pid = pid
        self.field_hwnd = field_hwnd
        self.title = title
        self.open_notepad = open_notepad
        self.mismatch_after = mismatch_after
        self.doc = Document((hwnd, 1, pid, 100.0, 2), field_hwnd, initial_text, (len(initial_text), len(initial_text)))
        self.active = hwnd if open_notepad else 10
        self.events: list = []
        self.launch_ticks = 0
        self.other_rows = [{"id": 10, "pid": 1000, "app": "chrome.exe", "title": "Google — Chrome"}]

    def watch(self, cancel):
        class _Ctx:
            def __enter__(self_inner):
                return None

            def __exit__(self_inner, *exc):
                return False

        return _Ctx()

    def foreground(self):
        return self.active

    def prepare_live(self, previous, cancel):
        return self.active

    def windows(self, *, only=None):
        rows = list(self.other_rows)
        if self.open_notepad:
            rows.insert(0, {"id": self.hwnd, "pid": self.pid, "app": "Notepad.exe", "title": self.title})
        if only is not None:
            return [r for r in rows if r["id"] == only]
        return rows

    def focus(self, hwnd, cancel):
        self.events.append(("focus", hwnd))
        self.active = hwnd

    def check(self, hwnd, cancel, *, active=True):
        if hwnd == self.hwnd and not self.open_notepad:
            raise ControlError("Выбранное окно изменилось. Управление у вас.")
        if active and self.active != hwnd:
            raise ControlError("Выбранное окно изменилось. Управление у вас.")

    def area(self, hwnd):
        return (100, 100, 800, 600)

    def field(self, hwnd):
        return self.field_hwnd if hwnd == self.hwnd else 11

    def notepad_document(self, hwnd, cancel):
        self.check(hwnd, cancel)
        if self.mismatch_after and any(e[0] == "perform" for e in self.events):
            return replace(self.doc, text="CORRUPTED", selection=(9, 9))
        return self.doc

    def perform(self, action, hwnd, area, cancel):
        self.events.append(("perform", hwnd, action))
        if hwnd == self.hwnd:
            self.doc = self.doc.after(action)
            first_line = self.doc.text.lstrip().partition("\n")[0].strip()
            if first_line:
                self.title = f"*{first_line[:40]} — Блокнот"


class _FakeCore:
    API_VERSION = 1

    def __init__(self):
        self.running = True
        self.published = []

    def capture_running(self):
        return self.running

    def start_audio_capture(self):
        self.running = True
        return True

    def stop_audio_capture(self):
        self.running = False

    def publish(self, raw):
        self.published.append(raw)

    def write_pcm(self, epoch, pcm, rate):
        return True

    def cancel_playback(self, epoch):
        return True


def _make_env(tmp_path, *, initial_text="", pc_mode="direct", open_notepad=True, mismatch_after=False):
    svc = AssistantServices(tmp_path)
    svc.pc_mode = pc_mode
    svc.pc.live = LiveDesktop()
    svc.pc.live.hands_free = True
    drv = _FakeNotepadDriver(initial_text=initial_text, open_notepad=open_notepad, mismatch_after=mismatch_after)
    svc.pc.driver_factory = lambda: drv
    core = _FakeCore()
    reviews = []
    auto_approve = [True]

    def emit(event, **payload):
        if event == "pc.review":
            reviews.append(payload)
            if auto_approve[0]:
                svc.pc.resolve(payload["token"], 0)
            else:
                svc.pc.resolve(payload["token"], None)

    async def send(text, *, spoken=True):
        _, line = svc.addressed(text)
        if spoken:
            assert svc.accepts_speech(text), f"Speech unexpectedly rejected: {text!r}"
        q = svc.pc_query(line)
        assert q is not None, f"Query fell into ordinary chat: {text!r}"
        return await svc.pc.run(q, svc, svc.thread_id, emit, microphone=spoken)

    return SimpleNamespace(svc=svc, drv=drv, core=core, reviews=reviews, auto_approve=auto_approve, emit=emit, send=send)


def test_fact1_multiturn_voice_clarification_direct_mode_with_consent(tmp_path):
    """Fact 1 & 5: natural voice request without text -> short question -> spoken payload -> spoken consent -> verified line 2."""
    env = _make_env(tmp_path, initial_text="Проверка 123", pc_mode="direct")

    # Turn 1: missing text (also testing Vosk dropped 'в')
    r1 = asyncio.run(env.send("добавь блокноте вторую строку", spoken=True))
    assert "Какой текст" in r1
    assert env.svc.pc.has_pending_clarification(env.svc.thread_id)
    assert env.drv.doc.text == "Проверка 123"

    # Simulate implicit turn interruption on next speech.start (Astra 6.3 interrupt())
    env.svc.pc.interrupt()
    assert env.svc.pc.has_pending_clarification(env.svc.thread_id)

    # Turn 2: Vosk clipped-start clarification answer -> asks spoken content confirmation
    r2 = asyncio.run(env.send("второй строки голос работает", spoken=True))
    assert "голос работает" in r2.lower()
    assert "подтверж" in r2.lower() or "разрешаю" in r2.lower()
    assert env.svc.pc.has_pending_clarification(env.svc.thread_id)
    assert env.drv.doc.text == "Проверка 123"

    # Turn 3: Spoken consent -> executes & verifies actual Notepad document text
    env.svc.pc.interrupt()
    r3 = asyncio.run(env.send("Да, разрешаю", spoken=True))
    assert "текст проверен" in r3.lower()
    assert env.drv.doc.text == "Проверка 123\nголос работает"
    assert not env.svc.pc.has_pending_clarification(env.svc.thread_id)


def test_fact1_multiturn_clarification_review_mode_uses_ui_review(tmp_path):
    """In review mode, clarified payload triggers standard UI pc.review and executes after approval."""
    env = _make_env(tmp_path, initial_text="Тест Astra", pc_mode="review")
    r1 = asyncio.run(env.send("Добавь в Блокноте вторую строку", spoken=False))
    assert "Какой текст" in r1
    r2 = asyncio.run(env.send("Текст второй строки: Голос работает", spoken=False))
    assert len(env.reviews) == 1
    assert "Голос работает" in env.reviews[0]["description"]
    assert "текст проверен" in r2.lower()
    assert env.drv.doc.text == "Тест Astra\nГолос работает"


def test_fact2_and_fact3_direct_prefixed_and_vosk_distorted_commands(tmp_path):
    """Fact 2 & 3: 'Задача на ПК:' and Vosk 'задачи на пока...' are accepted by speech and executed."""
    env = _make_env(tmp_path, initial_text="Первая строка", pc_mode="direct")
    for text in (
        "Задача на ПК: добавь в Блокноте вторую строку Голос работает",
        "задачи на пока добавь в блокноте вторую строку голос работает",
        "задача но пока добавь блокноте вторую строку голос работает",
    ):
        assert env.svc.accepts_speech(text) is True, text
        assert env.svc.pc_query(text) is not None, text

    r = asyncio.run(env.send("Задача на ПК: добавь в Блокноте вторую строку: Голос работает", spoken=False))
    assert "текст проверен" in r.lower()
    assert env.drv.doc.text == "Первая строка\nГолос работает"


def test_fact4_type_then_followup_replace_with_consent_and_verification(tmp_path):
    """Fact 4: typing in Notepad remembers context; follow-up 'Замени на Проверка 123' requires consent & verifies text."""
    env = _make_env(tmp_path, initial_text="", pc_mode="direct")

    # Type initial text
    r1 = asyncio.run(env.send("В Блокноте напечатай: Тест Astra", spoken=False))
    assert r1 == "Готово."
    assert env.drv.doc.text == "Тест Astra"
    assert env.drv.title.startswith("*Тест Astra")
    assert env.svc.pc.recent_app(env.svc.thread_id) == "notepad.exe"

    # Follow-up without repeating "Блокнот": when no foreign app is active (e.g. user spoke from Astra),
    # recent_app preserves Notepad context; if user switched to Chrome, it must NOT hijack Notepad silently!
    env.drv.active = 10  # Chrome active -> must NOT silently overwrite Notepad
    r_chrome = asyncio.run(env.send("Замени на Проверка 123", spoken=True))
    assert env.drv.doc.text == "Тест Astra"
    assert "текст проверен" not in r_chrome.lower()

    # Now Notepad is active (or Astra is foreground so active=None) -> destructive replace asks spoken consent
    env.drv.active = None
    r2 = asyncio.run(env.send("Замени на Проверка 123", spoken=True))
    assert "Проверка 123" in r2
    assert "разрешаю" in r2.lower()
    assert env.drv.doc.text == "Тест Astra"  # not replaced before consent!

    r3 = asyncio.run(env.send("Разрешаю использовать клавиатуру", spoken=True))
    assert "текст проверен" in r3.lower()
    assert env.drv.doc.text == "Проверка 123"
    assert env.drv.title.startswith("*Проверка 123")


def test_pinned_window_closed_before_consent_fails_closed(tmp_path):
    """If the pinned Notepad window disappears before consent is confirmed, fail closed."""
    env = _make_env(tmp_path, initial_text="Старый текст", pc_mode="direct")
    r1 = asyncio.run(env.send("Замени текст в Блокноте на Новый текст", spoken=True))
    assert "Новый текст" in r1
    env.drv.open_notepad = False
    r2 = asyncio.run(env.send("Да, разрешаю", spoken=True))
    assert "изменилось" in r2.lower() or "закрыто" in r2.lower()
    assert not env.drv.events


def test_document_readback_mismatch_never_claims_success(tmp_path):
    """If actual Notepad text after typing does not match expected Document, report failure honestly."""
    env = _make_env(tmp_path, initial_text="Привет", pc_mode="direct", mismatch_after=True)
    r = asyncio.run(env.send("Добавь в Блокноте вторую строку: Голос работает", spoken=False))
    assert "не подтвердил" in r.lower()
    assert "текст проверен" not in r.lower()


def test_explicit_stop_and_cancel_clear_pending_clarification(tmp_path):
    """Explicit Cancel/Stop aborts pending clarification and does not execute."""
    env = _make_env(tmp_path, initial_text="Исходный", pc_mode="direct")
    r1 = asyncio.run(env.send("Добавь в Блокноте вторую строку", spoken=True))
    assert "Какой текст" in r1
    assert env.svc.pc.has_pending_clarification(env.svc.thread_id)

    r2 = asyncio.run(env.send("Отмена", spoken=True))
    assert r2 == STOPPED
    assert not env.svc.pc.has_pending_clarification(env.svc.thread_id)
    assert env.drv.doc.text == "Исходный"


def test_ordinary_chat_questions_never_hijacked_by_pc_control(tmp_path):
    """Normal Russian questions stay in ordinary chat even in hands-free mode."""
    env = _make_env(tmp_path, initial_text="Текст", pc_mode="direct")
    for q in (
        "Как добавить вторую строку в Блокноте?",
        "Что такое Блокнот?",
        "Привет, как дела?",
        "Замени сахар на мёд в рецепте",
        "Объясни, зачем нужен Блокнот",
    ):
        assert env.svc.pc_query(q) is None, q


def test_foreign_assistant_still_rejected_in_hands_free(tmp_path):
    env = _make_env(tmp_path, initial_text="Текст", pc_mode="direct")
    for utt in (
        "Алиса, добавь в Блокноте вторую строку",
        "Сири, задача на пк: добавь в Блокноте вторую строку Голос работает",
        "Луна, ПК, окна",
    ):
        assert env.svc.accepts_speech(utt) is False, utt


def test_dashboard_toggle_offline_stt_syncs_hands_free(tmp_path):
    """Turning mic ON via Dashboard toggle_offline_stt activates hands_free on LiveDesktop."""
    svc = AssistantServices(tmp_path)
    svc.pc.live = LiveDesktop()
    svc.pc.live.hands_free = False
    core = _FakeCore()
    core.running = False
    pipe = Pipeline(core, Mock(), Mock(), svc, Mock(), services=svc)
    bridge = AstraBridge()
    bar = SimpleNamespace(_signal=Mock())
    bridge.window_manager = SimpleNamespace(command_bar=bar)
    from astra_assistant.app.runtime import Runtime
    rt = Runtime.__new__(Runtime)
    rt.services = svc
    rt.core = core
    rt.pipeline = pipe
    rt.native = False
    rt.capture_lock = __import__("threading").RLock()
    rt.capture_error = ""
    rt._closing = __import__("threading").Event()
    rt._listening_generation = 0
    rt._speech_turn = None
    rt._native_speech = None
    rt._recognition = None
    rt.turn = None
    rt.thread = SimpleNamespace(is_alive=lambda: True)
    rt.started = SimpleNamespace(done=lambda: True, cancelled=lambda: False, exception=lambda: None)
    rt.loop = SimpleNamespace(is_closed=lambda: False, call_soon_threadsafe=lambda fn, *a: fn(*a))
    rt.exit = __import__("threading").Event()
    core.configure_capture = lambda *a, **kw: None
    bridge._runtime = rt

    assert bridge.toggle_offline_stt(True) is True
    assert svc.pc.live.hands_free is True
    bar._signal.assert_called()
    assert bridge.toggle_offline_stt(False) is True
    assert svc.pc.live.hands_free is False

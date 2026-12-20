"""All PC actions target a fake desktop. No user windows, clipboard, audio or network."""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import pc_control, pc_vision, pc_win_input, attachments, cloud_ai
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.pc_commands import ControlError, parse_action, parse_model, to_pixels
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.pipeline import Pipeline


class Desktop:
    def __init__(self):
        self.rows = [dict(id=90, title="Заметки", app="test.exe"),
                     dict(id=20, title="Отчёт", app="notepad.exe")]
        self.events = []
        self.active = 20
        self.image = Image.new("RGB", (800, 600), "white")
        self.pending = None
        self.captures = 0
        self.guarded = False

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

    def check(self, hwnd, cancel):
        assert self.guarded
        if cancel.is_set():
            raise InterruptedError
        if hwnd != self.active:
            raise ControlError("Цель изменилась")

    def focus(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError
        self.active = hwnd
        self.events.append(("focus", hwnd))

    def field(self, hwnd):
        return 123

    def area(self, hwnd):
        return -1000, 25, *self.image.size

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.captures += 1
        return self.image.copy(), self.area(hwnd)

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.events.append((hwnd, action))


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    svc = AssistantServices(tmp_path)
    svc.profile.update(volume=0)
    desktop = Desktop()
    svc.pc.driver_factory = lambda: desktop
    api = DesktopAPI()
    api._runtime = SimpleNamespace(services=svc)
    h = SimpleNamespace(svc=svc, pc=svc.pc, driver=desktop, turns=[], api=api, calls=[], replies=[])
    h.decide = lambda msg: 0

    async def stream(**kwargs):
        h.calls.append(kwargs["messages"])
        for part in h.replies.pop(0):
            yield part

    svc.cloud.stream = stream
    svc.keys.require = Mock(return_value="test-only")
    core = Mock()
    def publish(raw):
        msg = json.loads(raw)
        h.turns.append(msg)
        if msg["type"] == "pc.review":
            index = h.decide(msg)
            if index != "wait":
                assert api.resolve_pc_review(msg["token"], index)

    core.publish = publish
    h.pipe = Pipeline(core, Mock(), Mock(), svc, Mock(), services=svc)

    async def send(text, spoken=False):
        h.turns.clear()
        await asyncio.wait_for(h.pipe.run("control", 5, text=text, recognized_ms=7 if spoken else None), 2)
        assert h.turns[-1]["type"] == "chat.done", h.turns
        assert "memory_scope" not in h.turns[-1]
        assert not svc.recent and not desktop.guarded
        return h.turns[-1]["text"]
    h.send = send
    return h


@pytest.mark.parametrize("query,expected", [
    ("ПК, нажми Ctrl + F", dict(action="key", keys=["ctrl", "f"])),
    ("ПК, введи «Ёж и 🐾!»", dict(action="type", text="Ёж и 🐾!")),
    ("ПК, кликни 120, 80", dict(action="click", x=-880, y=105)),
    ("ПК, нажми 52 12", dict(action="click", x=-948, y=37)),
    ("ПК, правый клик 10 20", dict(action="right_click", x=-990, y=45)),
    ("ПК, двойной клик 10 20", dict(action="double_click", x=-990, y=45)),
    ("ПК, перемести мышь 10 20", dict(action="move", x=-990, y=45)),
    ("ПК, прокрути вверх на 2", dict(action="scroll", x=-600, y=325, amount=2)),
    ("ПК, перетащи 0 0 в 40 50", dict(action="drag", x=-1000, y=25, to_x=-960, to_y=75)),
])
def test_local_command_never_waits_for_tts_ocr_or_cloud(case, query, expected):
    case.svc.profile["volume"] = 100
    assert asyncio.run(case.send(query)) == "Готово."
    assert case.driver.events == [("focus", 90), (90, expected)]
    assert not case.driver.captures and not case.calls
    case.pipe.tts.synthesize_stream.assert_not_called()
    token = next(m["token"] for m in case.turns if m["type"] == "pc.review")
    assert not case.api.resolve_pc_review(token, 1) and not case.api.pc_preview(token)


def test_named_voice_only_scrolls_current_window(case):
    case.svc.profile["wake_name"] = "Луна"
    for query in ["ПК, прокрути вниз", "Астра, ПК, прокрути вниз"]:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(case.send(query, spoken=True))
    assert not case.driver.events
    assert asyncio.run(case.send("Луна, на компьютере прокрути вниз", spoken=True)) == "Готово."
    assert case.driver.events == [(20, dict(action="scroll", amount=-3, x=-600, y=325))]
    assert not any(m["type"] == "pc.review" for m in case.turns)
    assert case.turns[0]["type"] == "chat.user" and case.turns[0]["local_preview"]


def test_pc_utterance_finishing_after_microphone_stop_is_discarded(case):
    async def run():
        case.pipe.core.capture_running.return_value = True
        entered, release = asyncio.Event(), asyncio.Event()

        async def transcribe(*_args):
            entered.set()
            await release.wait()
            return "Астра, на компьютере прокрути вниз"

        case.pipe.stt.transcribe = transcribe
        task = asyncio.create_task(case.pipe.run("late-speech", 7, pcm=b"\0\1"*160))
        await asyncio.wait_for(entered.wait(), 1)
        case.pipe.core.capture_running.return_value = False
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not case.driver.events and not case.calls
        assert not any(m["type"] == "pc.review" for m in case.turns)

    asyncio.run(run())


def test_saved_window_selection_and_application_registry(case, monkeypatch):
    assert "Отчёт" in asyncio.run(case.send("ПК, окна"))
    assert "активировано" in asyncio.run(case.send("ПК, переключись на Блокнот"))
    case.driver.rows.append(dict(id=33, title="Второй", app="notepad.exe"))
    assert "однозначно" in asyncio.run(case.send("ПК, переключись на Блокнот"))
    assert case.driver.events == [("focus", 20)]
    launch = Mock(return_value="Готово.")
    monkeypatch.setattr(case.svc, "execute", launch)
    assert asyncio.run(case.send("ПК, открой блокнот")) == "Готово."
    assert launch.call_args.args[0]["target"] == "блокнот"
    assert "Запуск доступен" in asyncio.run(case.send("ПК, открой calc.exe --extra"))
    assert launch.call_count == 1


def test_offline_no_actions_on_denial_unknown_window_or_out_of_bounds(case):
    case.decide = lambda msg: None
    assert "у вас" in asyncio.run(case.send("ПК, напечатай тест"))
    assert "Не нашла" in asyncio.run(case.send("ПК, в окне Неизвестно: нажми Enter"))
    assert "облачная" in asyncio.run(case.send("ПК, найди красную кнопку"))
    assert not case.driver.events and not case.calls
    case.decide = lambda msg: 0
    assert "пределами" in asyncio.run(case.send("ПК, клик 900 200"))
    assert case.driver.events == [("focus", 90)]


def test_private_window_snapshot(case):
    assert "остался" in asyncio.run(case.send("ПК, снимок окна"))
    msg = next(m for m in case.turns if m["type"] == "chat.screen")
    assert case.api.screen_preview(msg["token"])["image"].startswith("/9j/")
    assert case.driver.captures == 1 and not case.calls
    case.svc.reset_thread()
    assert case.api.screen_preview(msg["token"]) is None


@pytest.mark.parametrize("query", ["ПК, снимок окна", "ПК, найди кнопку печати"])
def test_blank_capture_discarded_before_attachment_or_deepseek(case, monkeypatch, query):
    enable_cloud(case, monkeypatch, "deepseek")
    case.svc.profile["model"] = "deepseek-flash"
    case.driver.image = Image.new("RGB", (800, 600), "black")
    assert "пустой снимок" in asyncio.run(case.send(query))
    assert not case.calls and case.driver.events == [("focus", 90)]
    assert not any(m["type"] == "chat.screen" for m in case.turns)


def test_disabled_pc_command_never_opens_cloud_or_window(case, monkeypatch):
    enable_cloud(case, monkeypatch, "deepseek")
    case.svc.commands["пк, напечатай пример"] = dict(action="say", enabled=False)
    case.svc.commands["прокрути вниз"] = dict(action="app", enabled=False)
    for query in ["ПК, напечатай пример", "ПК, прокрути вниз"]:
        assert "отключена" in asyncio.run(case.send(query))
        assert not any(m["type"] == "pc.review" for m in case.turns)
    assert not case.calls and not case.driver.events


def test_duplicate_titles_distinct_in_review_and_bound_by_index(case):
    case.driver.rows = [dict(id=n, pid=7, app="notes.exe", title="Текст") for n in (400, 401)]
    case.decide = lambda msg: 1
    assert asyncio.run(case.send("ПК, нажми Tab")) == "Готово."
    labels = next(m["windows"] for m in case.turns if m["type"] == "pc.review")
    assert "400" in labels[0] and "401" in labels[1]
    assert case.driver.events[-1][0] == 401


@pytest.mark.parametrize("raw", [
    '{"action":"key","keys":["win","r"]}', '{"action":"key","keys":["alt","f4"]}',
    '{"action":"key","keys":["ctrl+f"]}', '{"action":"type","text":"a\\n"}',
    '{"action":"click","x":true,"y":10}', '{"action":"click","x":1,"y":10,"cmd":"calc"}',
    '{"action":"click","x":1,"x":4,"y":10}', '{"action":"click","x":-1,"y":10}',
    '[{"action":"type","text":"a"},{"action":"launch"}]', '{"action":"open","text":"cmd"}',
    'Текст {"action":"done","text":"Это ответ"}', '{"action":"scroll","amount":0,"x":0,"y":0}',
])
def test_reject_invalid_or_ambiguous_model_reply(raw):
    with pytest.raises(ControlError):
        parse_model(raw)


def enable_cloud(case, monkeypatch, provider="openai"):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    case.svc.profile.update(provider=provider, model="test-model")


@pytest.mark.parametrize("provider", ["deepseek", "openai"])
def test_screen_to_model_to_approval_to_new_frame(case, monkeypatch, provider):
    enable_cloud(case, monkeypatch, provider)
    async def ocr(image, positions):
        return [["Меню", 44, 33]]
    monkeypatch.setattr(attachments, "_ocr", ocr)
    case.driver.image = Image.new("RGB", (2880, 1440), "white")
    case.replies = [['{"action":"click",', '"x":44,"y":33}'], ['{"action":"done","text":"Меню открыто"}']]
    reviews = []
    def decide(msg):
        reviews.append(msg)
        assert not case.api.resolve_pc_review("invalid", 0)
        assert not case.api.resolve_pc_review(msg["token"], True)
        if msg["preview"]:
            assert case.api.pc_preview(msg["token"]).startswith("/9j/")
            assert len(msg["windows"]) == 1 and len(case.calls) == 1
            assert msg["point"] == [44.5 / 1440, 33.5 / 720]
            return 0
        assert provider in msg["cloud"].lower() and not case.calls and not case.driver.captures
        return 1
    case.decide = decide
    assert "Меню открыто" in asyncio.run(case.send("ПК, откройте меню в верхнем углу"))
    assert len(reviews) == len(case.calls) == 2
    assert case.driver.events == [("focus", 20), ("focus", 20), (20, dict(action="click", x=-911, y=92))]
    assert not case.api.pc_preview(reviews[1]["token"])
    user = case.calls[0][-1]
    assert ("images" in user) == (provider != "deepseek")
    assert ("Меню" in user["content"]) == (provider == "deepseek")
    assert "Отчёт" not in str(user["content"])
    assert case.driver.captures == 3


@pytest.mark.parametrize("cause", ["deny", "changed", "second-deny", "offline", "profile"])
def test_stale_model_action_never_runs(case, monkeypatch, cause):
    enable_cloud(case, monkeypatch)
    case.replies = [['{"action":"key","keys":["enter"]}']]
    def decide(msg):
        if cause == "deny":
            return None
        if msg["preview"]:
            if cause == "changed":
                case.driver.image = Image.new("RGB", (800, 600), "black")
            elif cause == "second-deny":
                return None
            elif cause == "profile":
                case.svc.save(profile=dict(case.svc.profile, model="changed"))
                return "wait"
            else:
                monkeypatch.setenv("ASTRA_OFFLINE", "1")
        return 0
    case.decide = decide
    if cause == "profile":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(case.send("ПК, выбери результат"))
    else:
        assert asyncio.run(case.send("ПК, выбери результат")) != "Готово."
    assert all(event[0] == "focus" for event in case.driver.events)
    if cause == "deny":
        assert not case.calls and not case.driver.events


@pytest.mark.parametrize("cause", ["input", "button", "focus"])
def test_intervention_while_waiting_for_model(case, monkeypatch, cause):
    enable_cloud(case, monkeypatch)
    async def stream(**kwargs):
        if cause == "focus":
            case.driver.active = 71
            yield '{"action":"click","x":12,"y":13}'
        else:
            if cause == "input":
                case.driver.pending.set()
            else:
                assert case.api.stop_pc_control()
            await asyncio.sleep(10)
            yield "too late"
    case.svc.cloud.stream = stream
    text = asyncio.run(case.send("ПК, выбери результат"))
    assert "изменилась" in text or "у вас" in text
    assert case.driver.events == [("focus", 90)]


def test_review_timeout_and_revocation(case, monkeypatch):
    case.decide = lambda m: "wait"
    monkeypatch.setattr(pc_control, "_REVIEW_SECONDS", .02)
    assert "истекло" in asyncio.run(case.send("ПК, нажми enter"))
    token = case.turns[0]["token"]
    assert not case.api.resolve_pc_review(token, 0) and not case.driver.events


def test_stop_before_approval_and_reuse(case):
    async def scenario():
        pending = asyncio.Event()
        def review(msg):
            pending.set()
            return "wait"
        case.decide = review
        task = asyncio.create_task(case.send("ПК, нажми Ctrl+A"))
        await pending.wait()
        token = case.turns[0]["token"]
        assert case.api.stop_pc_control()
        assert not case.api.resolve_pc_review(token, 0)
        assert "у вас" in await task
        case.decide = lambda msg: 0
        assert await case.send("ПК, нажми Ctrl+A") == "Готово."
    asyncio.run(scenario())


def test_mouse_scaling_and_rejected_shortcuts():
    assert pc_win_input._absolute(-1920, -1920, 3840) == 0
    assert pc_win_input._absolute(0, -1920, 3840) == 32768
    with pytest.raises(ControlError):
        pc_win_input._absolute(1920, -1920, 3840)
    with pytest.raises(ControlError):
        parse_action("Нажми Win+R")
    with pytest.raises(ControlError):
        to_pixels(dict(action="click", x=800, y=599), (100, 200, 800, 600))


def test_deepseek_flash_screen_permission_is_scoped_to_pc_mode():
    user = dict(role="user", content="json")
    photo = dict(user, images=(b"\xff\xd8test",))
    for model, pc_mode in (("deepseek-chat", True), ("deepseek-flash", False), ("other", True)):
        with pytest.raises(cloud_ai.CloudAIError):
            cloud_ai._request("deepseek", model, [photo], pc_mode=pc_mode)
    _, plain = cloud_ai._request("deepseek", "deepseek-flash", [user])
    assert not {"response_format", "thinking", "max_tokens"}.intersection(plain)
    _, payload = cloud_ai._request("deepseek", "deepseek-flash", [photo], pc_mode=True)
    assert payload["messages"][-1]["content"][-1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert payload["response_format"] == {"type": "json_object"} and payload["thinking"]["type"] == "disabled"


def test_flash_accepts_visual_task_by_voice_and_rechecks_after_action(case, monkeypatch):
    enable_cloud(case, monkeypatch, "deepseek")
    case.svc.profile["model"] = "deepseek-flash"
    case.replies = [['{"action":"click","x":55,"y":66}'], ['{"action":"done","text":"Панель видна."}']]
    monkeypatch.setattr(attachments, "_ocr", Mock(side_effect=AssertionError("No OCR for Flash")))
    reply = asyncio.run(case.send("Астра, на компьютере открой меню просмотра", spoken=True))
    assert "Панель видна" in reply
    assert case.driver.captures == 3 and len(case.calls) == 2
    assert case.driver.events[-1] == (90, dict(action="click", x=-945, y=91))
    assert len(case.calls[0][-1]["images"]) == 1
    assert "OCR" not in case.calls[0][-1]["content"]
    attachments._ocr.assert_not_called()
    first, second = [event for event in case.turns if event["type"] == "pc.review"]
    assert "deepseek-flash" in first["cloud"] and "снимки" in first["cloud"]
    assert second["preview"] and second["token"] != first["token"]


def test_old_frame_and_window_movement_cancel_click(case):
    def move_during_review(msg):
        case.driver.area = lambda hwnd: (20, 60, 800, 600)
        return 0
    case.decide = move_during_review
    assert "координаты" in asyncio.run(case.send("ПК, кликни 10 11"))
    assert case.driver.events == [("focus", 90)]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows OCR")
def test_detect_real_centres_on_generated_text():
    from PIL import ImageDraw, ImageFont
    driver = Desktop()
    ImageDraw.Draw(driver.image).text((40, 80), "Astra 123", fill="black", font=ImageFont.truetype("arial.ttf", 50))
    with driver.watch(threading.Event()) as _:
        frame = pc_vision.observe(driver, 20, driver.pending, text_only=True)
    assert not frame.jpeg
    assert any("123" in word and 130 < x < 300 and 80 < y < 160 for word, x, y in frame.words)

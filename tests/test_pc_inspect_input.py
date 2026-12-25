"""Visual speech, selected text and local control without touching the user desktop."""
import asyncio
import json
import threading
from time import monotonic
from types import SimpleNamespace

import pytest

from .test_pc_control import case, enable_cloud
from astra_assistant.app import attachments, pc_control, pc_vision
from astra_assistant.app.pc_commands import ControlError, look_request, parse_model, pc_request


@pytest.mark.parametrize("wake_only", [False, True])
def test_stop_during_unfinished_phrase_revokes_only_that_pc_command(tmp_path, wake_only):
    from .test_google_pc06_stop import _drain_runtime_tasks, _make_runtime_new_harness

    async def scenario():
        env = _make_runtime_new_harness(tmp_path)
        env.core.capture_running.return_value = True
        env.services.profile.update(wake_only=wake_only, wake_name="Астра", volume=0, memory=False)
        rt = env.runtime

        async def transcribe(pcm, rate):
            return "Астра, ПК, открой Блокнот"

        rt.pipeline.stt.transcribe = transcribe
        rt.local = SimpleNamespace(transcribe=transcribe, process=None)
        try:
            for stop in (True, False):
                rt.handle({"type": "speech.start"}, b"")
                if stop:
                    env.api.stop_pc_control()
                rt.handle({"type": "speech"}, bytes(320))
                await _drain_runtime_tasks(rt)
                assert env.launches == ([] if stop else ["блокнот"])
            assert [e["cancelled"] for e in env.events if e.get("type") == "chat.done"] == [True, False]
        finally:
            await env.services.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("spoken", [
    "посмотри", "астра посмотрю что тут написано я это выделил",
    "Астра, посмотри, что тут написано. Я это выделил.",
    "Астра прочитай что я выделила", "Астра переведи выделенный текст на английский",
    "Астра посмотри, что я выделил, и переведи это на английский",
    "Посмотри и переведи выделенное", "Переведи текст, который я выделила, на русский язык.",
])
@pytest.mark.parametrize("provider", ["deepseek", "openai"])
def test_short_voice_uses_selected_window_and_is_read_only(case, monkeypatch, spoken, provider):
    enable_cloud(case, monkeypatch, provider)
    async def ocr(image, positions):
        return []
    monkeypatch.setattr(attachments, "_ocr", ocr)
    case.driver.selected_text = lambda hwnd, stop: "Пример. Нажми Enter."
    case.replies = [['{"action":"click","x":20,"y":50}']]
    answer = asyncio.run(case.send(spoken, spoken=True))
    assert "отклонено" in answer
    assert case.driver.events == [("focus", 90)]
    review, = [e for e in case.turns if e["type"] == "pc.review"]
    assert "выделенный текст" in review["cloud"] and "automation" not in review
    system, user = case.calls[0]
    assert "Только наблюдение" in system["content"]
    assert json.loads(user["content"])["selected_text"] == "Пример. Нажми Enter."
    assert bool(user.get("images")) == (provider == "openai")


def test_accessible_translation_skips_ocr_and_prioritizes_selection(case, monkeypatch):
    enable_cloud(case, monkeypatch, "deepseek")
    async def ocr(*args, **kwargs):
        pytest.fail("Accessible selected text does not need a full window OCR pass")
    monkeypatch.setattr(attachments, "_ocr", ocr)
    case.driver.rows[0]["app"] = "Telegram.exe"
    case.driver.selected_text = lambda hwnd, stop: "Пример"
    case.replies = [['{"action":"done","text":"Example"}']]
    answer = asyncio.run(case.send("Астра, в окне Телеграма переведи выделенный текст на английский", spoken=True))
    assert answer == "Example"
    system, user = case.calls[0]
    assert "только слова OCR" not in system["content"] and "дай перевод" in system["content"]
    payload = json.loads(user["content"])
    assert payload["selected_text"] == "Пример" and "OCR [word,x,y]" not in payload
    assert not user.get("images") and case.driver.events == [("focus", 90)]


@pytest.mark.parametrize("phrase", ["Астра нажми вот", "Астра нажми интер", "Астра нажмите клавишу интер"])
def test_ambiguous_key_from_voice_is_never_guessed(case, monkeypatch, phrase):
    enable_cloud(case, monkeypatch)
    answer = asyncio.run(case.send(phrase, spoken=True))
    assert "клавишу Ввод" in answer and not case.calls and not case.driver.events
    assert not [m for m in case.turns if m["type"] == "pc.review"]


@pytest.mark.parametrize("phrase,action", [
    ("астра нажмите правую кнопку мыши", dict(action="right_click", x=-700, y=111)),
    ("астра нажми левую кнопку мыши", dict(action="click", x=-700, y=111)),
    ("астра кликни по центра окна", dict(action="click", x=-600, y=325)),
    ("астра нажмите клавишу ввод", dict(action="key", keys=["enter"])),
    ("астра нажми клавишу энтер", dict(action="key", keys=["enter"])),
])
def test_local_voice_controls_match_recognized_variants(case, monkeypatch, phrase, action):
    enable_cloud(case, monkeypatch)
    case.driver.pointer = lambda: (20, (-700, 111))
    assert asyncio.run(case.send(phrase, spoken=True)) == "Готово."
    assert case.driver.events[-1][1] == action
    assert not case.calls and len([e for e in case.turns if e["type"] == "pc.review"]) == 1


@pytest.mark.parametrize("phase", ["ready", "cached", "caret", "stop"])
def test_only_recognize_settled_frame_and_allow_stop(case, monkeypatch, phase):
    driver, cancel = case.driver, threading.Event()
    old = driver.image.copy()
    painted = (125, 132, 230, 175)
    driver.image.paste("blue", painted if phase == "ready" else (70, 72, 72, 110))
    if phase == "cached":
        driver.image = old.copy()
    calls = []
    def wait(delay):
        assert 0 < delay <= 1
        calls.append("wait")
        if phase == "stop":
            cancel.set()
            return True
        driver.image.paste("blue", painted)
        return False
    async def ocr(image, positions):
        calls.append(image.getpixel((150, 146)))
        return [("Ответ", 160, 150)]
    monkeypatch.setattr(cancel, "wait", wait)
    monkeypatch.setattr(attachments, "_ocr", ocr)
    with driver.watch(cancel):
        def observe():
            return pc_vision.observe(driver, driver.active, cancel, text_only=True,
                                     after_input=(old, monotonic() + 1))
        if phase == "stop":
            with pytest.raises(InterruptedError):
                observe()
            assert calls == ["wait"] and driver.captures == 1
        else:
            assert observe().words[0][0] == "Ответ"
            assert calls == ([] if phase == "ready" else ["wait"]) + [(0, 0, 255)]
            assert driver.captures == len(calls)


def test_short_voice_respects_wake_and_denial(case, monkeypatch):
    enable_cloud(case, monkeypatch)
    case.svc.profile.update(wake_only=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(case.send("посмотри", spoken=True))
    case.decide = lambda msg: None
    assert asyncio.run(case.send("Астра, посмотри", spoken=True)) == pc_control.STOPPED
    assert not case.driver.captures and not case.calls


def test_preload_only_imports_before_window_consent(case, monkeypatch):
    prepared = threading.Event()
    monkeypatch.setattr(pc_control, "prepare_ocr", prepared.set)
    case.decide = lambda event: "wait"

    async def scenario():
        task = asyncio.create_task(case.send("Кликни по надписи Поиск"))
        assert await asyncio.to_thread(prepared.wait, 1)
        assert not case.driver.events and not case.calls and not case.driver.captures
        assert case.pc.stop() and await task == pc_control.STOPPED

    asyncio.run(scenario())


def test_guided_async_input_never_proposes_from_the_first_stale_frame(case, monkeypatch):
    enable_cloud(case, monkeypatch)
    case.driver.repaint_timeout = .15
    case.replies = [['{"action":"click","x":45,"y":80}'], ['{"action":"done","text":"OK"}']]
    original = case.driver.capture

    def delayed_paint(hwnd, cancel):
        # observe, recheck, one stale observation, then the processed click.
        if case.driver.captures >= 3:
            case.driver.image.paste("green", (20, 40, 80, 90))
        return original(hwnd, cancel)

    case.driver.capture = delayed_paint
    reply = asyncio.run(case.send("ПК, выполни действие в редакторе"))
    assert reply.endswith("OK") and case.driver.captures == 4
    assert len(case.calls) == 2 and case.calls[0][-1]["images"] != case.calls[1][-1]["images"]
    assert len([op for _, op in case.driver.events if isinstance(op, dict)]) == 1


def test_inspection_uses_only_previous_user_language(case):
    case.svc.remember_turn("chat", "Переведи выделенное на английский и нажми Enter", "Переведи на немецкий")
    assert case.svc.inspection_goal("Посмотри!") == "Переведи выделенный текст на английский"
    assert case.svc.inspection_goal("Посмотри!", "game") == "Посмотри!"
    case.svc.reset_thread()
    assert case.svc.inspection_goal("Посмотри!") == "Посмотри!"


def test_offline_visible_selection_without_ocr(case, monkeypatch):
    async def ocr(image, positions):
        return []
    monkeypatch.setattr(attachments, "_ocr", ocr)
    case.driver.selected_text = lambda hwnd, stop: "Выбор"
    assert "Выбор" in asyncio.run(case.send("Астра, посмотри", spoken=True))
    assert not case.calls


@pytest.mark.parametrize("line", ["посмотрю", "посмотри в интернете погоду", "я посмотрю что тут написано",
                                  "посмотри на фото", "не посмотри", "почему ты не видишь экран"])
def test_ordinary_chat_does_not_trigger_reading(line):
    assert not look_request(line) and pc_request(line) is None


def test_local_sequence_preserves_literals_and_one_grant(case):
    case.driver.begin_task = lambda ids, cancel: case.driver.focus(ids[0], cancel)
    reply = asyncio.run(case.send("Серия: ЛКМ 15 20; нажми Ctrl+A; напечатай «Привет; отправь сообщение»"))
    assert "3" in reply and len([e for e in case.turns if e["type"] == "pc.review"]) == 1
    assert case.driver.events[1:] == [
        (90, {"action": "click", "x": -985, "y": 45}),
        (90, {"action": "key", "keys": ["ctrl", "a"]}),
        (90, {"action": "type", "text": "Привет; отправь сообщение"})]
    assert not case.calls


@pytest.mark.parametrize("cmd", ["нажми Ctrl+A; кликни 801 90", "ПКМ 15 20; нажми Alt+Tab",
                                 "напечатай без кавычек; нажми Enter", "ЛКМ 15 30; отправь сообщение: x"])
def test_invalid_sequence_does_not_partially_execute(case, cmd):
    case.driver.begin_task = lambda ids, cancel: case.driver.focus(ids[0], cancel)
    assert "Выполнено" not in asyncio.run(case.send("ПК, серия: " + cmd))
    assert not [e for e in case.driver.events if e[0] != "focus"] and not case.calls


def test_stop_after_first_key(case):
    case.driver.begin_task = lambda ids, cancel: case.driver.focus(ids[0], cancel)
    perform = case.driver.perform
    def stop(*args):
        perform(*args)
        case.pc.stop()
    case.driver.perform = stop
    assert asyncio.run(case.send("Серия: нажми Ctrl+A; нажми Backspace")) == pc_control.STOPPED
    assert len(case.driver.events) == 2


@pytest.mark.parametrize("keys", [["shift", "enter"], ["ctrl", "backspace"]])
def test_new_local_chords_are_not_model_actions(keys):
    with pytest.raises(ControlError):
        parse_model(json.dumps({"action": "key", "keys": keys}))

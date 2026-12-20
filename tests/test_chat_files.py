"""Attachments use generated fixtures, a fake display, and a loopback-only cloud."""
import asyncio
import base64
import io
import json
from pathlib import Path
import sys
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw, ImageFont
from websockets.asyncio.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import attachments
from astra_assistant.tests.test_neon2_s14_runtime import (
    _configure_provider, _scoped_loopback_audit_hook, runtime_harness, PROVIDERS,
)


def encode(data):
    return base64.b64encode(data).decode("ascii")


def test_local_files_and_limits():
    data = io.BytesIO()
    with ZipFile(data, "w") as doc:
        doc.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:t>Тест</w:t></w:p></w:document>')
    assert attachments.prepare("a.docx", encode(data.getvalue())).text == "Тест"
    assert attachments.prepare("a.txt", encode("привет".encode("cp1251"))).text == "привет"
    assert attachments.prepare("a.md", encode(b"x"*20000)).note
    for name, content in [("bad.exe", b"MZ"), ("bad.txt", b"\x00"), ("big.txt", b"x"*8388609)]:
        with pytest.raises(ValueError):
            attachments.prepare(name, encode(content))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows OCR")
def test_windows_ocr_on_generated_image():
    image = Image.new("RGB", (730, 135), "white")
    ImageDraw.Draw(image).text((20, 20), "Hello Astra 123", fill="black", font=ImageFont.truetype("arial.ttf", 42))
    data = io.BytesIO()
    image.save(data, "PNG")
    async def prepare():
        return await asyncio.to_thread(attachments.prepare, "hello.png", encode(data.getvalue()))
    file = asyncio.run(prepare())
    assert "123" in file.text and file.jpeg.startswith(b"\xff\xd8")


@pytest.mark.parametrize("provider", PROVIDERS)
def test_attachments_in_chat(runtime_harness, monkeypatch, provider):
    h = runtime_harness
    _configure_provider(h, provider, "test-model")
    svc = h.rt.services
    svc.save(profile=dict(svc.profile, volume=0))
    assert h.api.new_conversation([], "files")
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": provider, "text": "Ответ"}
    image = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(image, "PNG")
    async def fake_ocr(image):
        return "Номер 123"
    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    photo = h.api.prepare_chat_file("a.png", encode(image.getvalue()))
    document = h.api.prepare_chat_file("b.txt", encode("открой браузер".encode()))
    tokens = [photo["token"], document["token"]]
    assert photo["text"] == "Номер 123" and photo["image"]
    assert h.api.send_chat_files("f", "Проверь", "chat", tokens, "other").get("error")

    async def send():
        async with connect(h.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": h.rt.token}))
            assert json.loads(await ws.recv())["type"] == "ready"
            result = h.api.send_chat_files("f", "Проверь", "chat", tokens, "files")
            assert result == {"queued": True, "id": "f"}
            async with asyncio.timeout(5):
                while True:
                    event = json.loads(await ws.recv())
                    if event.get("id") == "f" and event["type"] in ("error", "chat.done"):
                        assert event.get("text") == "Ответ" and event["memory_scope"] == "user", event
                        break
    asyncio.run(send())
    body = json.dumps(h.sse.requests[-1].body, ensure_ascii=False)
    assert "Номер 123" in body and "открой браузер" in body
    assert (photo["image"] in body) == (provider != "deepseek")
    assert svc.recent["chat"] == [("Проверь", "Ответ")]
    asyncio.run(h.ws_submit_and_collect("А что за номер?", turn_id="more"))
    followup = json.dumps(h.sse.requests[-1].body, ensure_ascii=False)
    assert "Номер 123" in followup and "Ответ" in followup and photo["image"] not in followup
    asyncio.run(h.ws_submit_and_collect("Другой режим", turn_id="game", mode="game"))
    assert "Номер 123" not in json.dumps(h.sse.requests[-1].body, ensure_ascii=False)
    assert h.api.new_conversation([], "next")
    assert h.api.screen_preview(photo["token"]) is None
    asyncio.run(h.ws_submit_and_collect("Другой чат", turn_id="other"))
    assert "Номер 123" not in json.dumps(h.sse.requests[-1].body, ensure_ascii=False)
    assert h.api.new_conversation([], "files")
    assert svc.recent["chat"][0] == ("Проверь", "Ответ")
    assert "Номер 123" not in str(svc.recent)


def test_screen_request_is_explicit_and_cloud_is_opt_in(runtime_harness, monkeypatch):
    h = runtime_harness
    _configure_provider(h, "openai", "test-model")
    h.rt.services.save(profile=dict(h.rt.services.profile, volume=0))
    capture = Mock(return_value=attachments.Attachment("screen.jpg", "Ошибка 123", b"\xff\xd8test"))
    monkeypatch.setattr(attachments, "screenshot", capture)
    assert h.rt.services.accepts_speech("что на экране")
    assert h.rt.services.accepts_speech("Астра что на экране")
    assert not attachments.screen_request("Объясни, как сделать скриншот")
    assert not attachments.screen_request("не смотри на экран")
    assert attachments.screen_request("сделай скриншот")
    assert attachments.screen_request("Можешь сделать скрин экрана?")
    assert attachments.screen_request("Сделай, пожалуйста, скрин и пришли в чат")
    assert not attachments.screen_request("почему ты не сделала скрин")
    assert not attachments.screen_request("сделай скриншот завтра")
    assert attachments.screen_request("посмотри, что у меня сейчас на экране?")
    assert attachments.screen_request("что за ошибка на экране")
    assert attachments.screen_request("сделай скрин и скажи что не так")
    assert not attachments.screen_request("проанализируй экранную клавиатуру")
    events, done = asyncio.run(h.ws_submit_and_collect("Астра, что на экране?", turn_id="local"))
    assert "Ошибка 123" in done["text"] and not h.sse.requests
    token = next(e["token"] for e in events if e["type"] == "chat.screen")
    assert h.api.screen_preview(token)["text"] == "Ошибка 123"
    assert h.api.set_screen_cloud(True)
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "openai", "text": "Вижу ошибку"}
    _, done = asyncio.run(h.ws_submit_and_collect("Сделай скриншот и проанализируй его", turn_id="cloud"))
    assert done["text"] == "Вижу ошибку" and len(h.sse.requests) == 1
    assert capture.call_count == 2
    assert not h.api.set_screen_cloud(False)



@pytest.mark.parametrize("wake_only", [False, True])
def test_voice_capture_reads_error_once_locally(runtime_harness, monkeypatch, wake_only):
    h = runtime_harness
    _configure_provider(h, "deepseek", "test-model")
    h.rt.services.save(profile=dict(h.rt.services.profile, wake_only=wake_only))
    from astra_assistant.app.contracts import PcmChunk
    spoken = []

    async def synthesize(text, mood, voice):
        spoken.append(text)
        yield PcmChunk(bytes(960), 24000)

    monkeypatch.setattr(h.rt.pipeline.tts, "synthesize_stream", synthesize)
    monkeypatch.setattr(h.rt.core, "capture_running", lambda: True)
    shot = Mock(return_value=attachments.Attachment("test.jpg", "Пуск\nОшибка 123\nПароль: секрет"))
    monkeypatch.setattr(attachments, "screenshot", shot)

    async def run():
        async with connect(h.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": h.rt.token}))
            assert json.loads(await ws.recv())["type"] == "ready"
            for i, phrase in enumerate(("сделай скрин", "что на экране", "Астра что за ошибка на экране")):
                msg = {"type": "speech", "text": phrase, "id": str(i), "voice": "baya", "stt_ms": 15}
                h.rt.loop.call_soon_threadsafe(h.rt.handle, msg, b"")
                async with asyncio.timeout(4):
                    while True:
                        event = json.loads(await ws.recv())
                        if event.get("id") == str(i) and event["type"] in ("chat.done", "error"):
                            assert event["cancelled"] == (wake_only and i < 2)
                            break
    asyncio.run(run())
    assert shot.call_count == (1 if wake_only else 3) and not h.sse.requests
    assert not h.rt.services.recent
    assert "Ошибка 123" in " ".join(spoken) and "секрет" not in " ".join(spoken)


def test_manual_capture_restores_window_before_ocr(monkeypatch):
    from PIL import ImageGrab
    window = Mock()
    image = Image.new("RGB", (100, 100))
    monkeypatch.setattr(ImageGrab, "grab", lambda: image)

    async def read(image):
        window.show.assert_called_once()
        return "Астра"

    monkeypatch.setattr(attachments, "_ocr", read)
    file = attachments.screenshot(window)
    assert file.text == "Астра" and file.jpeg
    window.hide.assert_called_once()
    window.show.assert_called_once()


@pytest.mark.parametrize("wake_only", [False, True])
def test_typed_screenshot_attaches_once_without_name(runtime_harness, monkeypatch, wake_only):
    h = runtime_harness
    h.rt.services.save(profile=dict(h.rt.services.profile, wake_only=wake_only, volume=0))
    shot = Mock(return_value=attachments.Attachment("test.jpg", "Меню", b"frame"))
    monkeypatch.setattr(attachments, "screenshot", shot)
    for i, text in enumerate(("сделай скрин", "сделай скриншот", "сделай снимок экрана")):
        events, done = asyncio.run(h.ws_submit_and_collect(text, turn_id=str(i)))
        assert done["type"] == "chat.done" and not done["cancelled"]
        token, = [e["token"] for e in events if e["type"] == "chat.screen"]
        assert h.api.screen_preview(token)["image"] == encode(b"frame")
    assert shot.call_count == 3 and not h.sse.requests


@pytest.mark.parametrize("memory, stop", [(True, False), (True, True), (False, False)])
def test_image_analysis_interrupted_by_voice(runtime_harness, monkeypatch, memory, stop):
    h = runtime_harness
    _configure_provider(h, "deepseek", "test-model")
    svc = h.rt.services
    svc.save(profile=dict(svc.profile, volume=0, memory=memory))
    monkeypatch.setattr(h.rt.core, "capture_running", lambda: True)
    assert h.api.new_conversation([], "game-picture")
    file = attachments.Attachment("image.png", "СИЛА ЛОВКОСТЬ ИНТЕЛЛЕКТ", b"jpeg")
    handle = svc.attachments.put(svc.thread_id, file)
    h.sse.mode_fn = lambda req, idx: (
        {"kind": "hang_after_first", "provider": "deepseek", "text": "Вижу карточку персонажа."}
        if idx == 1 else {"kind": "ok", "provider": "deepseek", "text": "Похоже на игру."})

    async def run():
        async with connect(h.rt.url) as ws, asyncio.timeout(6):
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": h.rt.token}))
            assert json.loads(await ws.recv())["type"] == "ready"
            assert h.api.send_chat_files("image", "Опиши вложения", "chat", [handle], svc.chat_id)["queued"]
            while True:
                event = json.loads(await ws.recv())
                if event["type"] == "chat.delta":
                    assert "карточку" in event["text"]
                    break
            if stop:
                await ws.send(json.dumps({"v": 1, "type": "turn.cancel", "id": "image"}))
                while True:
                    event = json.loads(await ws.recv())
                    if event["type"] == "chat.done":
                        assert event["cancelled"]
                        break
            msg = {"type": "speech", "id": "voice", "text": "Ну как, думаю это игра", "stt_ms": 20}
            h.rt.loop.call_soon_threadsafe(h.rt.handle, msg, b"")
            while True:
                event = json.loads(await ws.recv())
                if event.get("id") == "voice" and event["type"] in ("error", "chat.done"):
                    assert event.get("text") == "Похоже на игру.", event
                    return
    asyncio.run(run())
    assert len(h.sse.requests) == 2
    messages = h.sse.requests[-1].body["messages"]
    assert messages[-1]["content"] == "Ну как, думаю это игра"
    for term in ("СИЛА ЛОВКОСТЬ ИНТЕЛЛЕКТ", "Вижу карточку персонажа.", "Опиши вложения"):
        assert (term in str(messages)) == memory
    assert "карточку" not in str(h.rt.pipeline.memory.load_chat(svc.chat_id))
    assert not h.rt.pipeline._streaming

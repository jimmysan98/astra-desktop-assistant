"""Screen mode uses synthetic displays. Cloud calls terminate at the local test server."""
import asyncio
import base64
import io
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from PIL import Image
from websockets.asyncio.client import connect

from .test_neon2_s14_runtime import _configure_provider, _scoped_loopback_audit_hook, runtime_harness
from .test_pc_control import case, enable_cloud
from astra_assistant.app import attachments, cloud_ai, displays, local_vision


@pytest.fixture
def monitors(monkeypatch):
    rows = [dict(id="main", label="Основной", primary=True),
            dict(id="left", label="Слева", primary=False)]
    monkeypatch.setattr(displays, "list_displays", lambda: rows)

    async def no_text(*args, **kwargs):
        return ""

    monkeypatch.setattr(attachments, "_ocr", no_text)
    grab = Mock(side_effect=lambda _: Image.new("RGB", (128, 96), "blue"))
    monkeypatch.setattr(displays, "grab", grab)
    monkeypatch.setattr("PIL.ImageGrab.grab", lambda: pytest.fail("Unexpected primary capture"))
    return grab


def configure(h, model="deepseek-flash"):
    _configure_provider(h, "deepseek", model)
    h.rt.services.save(profile=dict(h.rt.services.profile, volume=0))
    h.sse.mode_fn = lambda *_: dict(kind="ok", provider="deepseek", text="Разобрала картинку.")


def submit(h, text, turn):
    return asyncio.run(h.ws_submit_and_collect(text, turn_id=turn))


async def photo_turn(h, photo):
    async with connect(h.rt.url) as ws, asyncio.timeout(6):
        await ws.send(json.dumps(dict(v=1, type="auth", role="dashboard", token=h.rt.token)))
        assert json.loads(await ws.recv())["type"] == "ready"
        assert h.api.send_chat_files("image", "Опиши и проанализируй вложения.", "chat",
                                     [photo["token"]], h.rt.services.chat_id)["queued"]
        while True:
            event = json.loads(await ws.recv())
            if event.get("id") == "image" and event["type"] in ("error", "chat.done"):
                return event


@pytest.mark.parametrize("model", ["deepseek-flash", "deepseek-chat", "deepseek-reasoner"])
def test_picture_without_text_in_chat(runtime_harness, monitors, model):
    h = runtime_harness
    configure(h, model)
    # Supplying a file supersedes a running screen session.
    assert h.api.set_screen_mode(True)["remaining"]
    data = io.BytesIO()
    Image.new("RGB", (96, 96), "blue").save(data, "PNG")
    photo = h.api.prepare_chat_file("image.png", base64.b64encode(data.getvalue()).decode())
    assert photo["image"] and not photo["text"] and not photo["note"]
    result = asyncio.run(photo_turn(h, photo))
    assert result["type"] == "chat.done" and result["text"] == "Разобрала картинку."
    monitors.assert_not_called()
    body = h.sse.requests[0].body
    assert body["model"] == model
    assert not {"response_format", "thinking", "max_tokens"}.intersection(body)
    parts = body["messages"][-1]["content"]
    if model == "deepseek-flash":
        assert parts[1]["image_url"]["url"] == "data:image/jpeg;base64," + photo["image"]
    else:
        assert "синий" in parts and "локальное описание" in parts
        assert "image_url" not in str(body) and photo["image"] not in str(body)


def test_screen_mode_uses_current_frame_and_stops(runtime_harness, monitors):
    h = runtime_harness
    configure(h)
    assert h.api.select_screen("left")["selected"] == "left"
    local = h.api.capture_chat_screen()
    assert local["image"] and not h.sse.requests
    events, done = submit(h, "ПК, что видишь на всём экране?", "only")
    assert "синий" in done["text"] and not h.sse.requests and not h.rt.services.recent
    assert len([e for e in events if e["type"] == "chat.screen"]) == 1
    assert h.api.set_screen_cloud(True)
    assert 599 <= h.api.set_screen_mode(True)["remaining"] <= 600
    for i, colour in enumerate(("red", "green")):
        monitors.side_effect = lambda _, c=colour: Image.new("RGB", (64, 64), c)
        events, done = submit(h, ("Какой цвет?", "А сейчас?")[i], f"see{i}")
        assert done["text"] == "Разобрала картинку."
        assert not any(e["type"] == "pc.review" for e in events)
        token, = [e["token"] for e in events if e["type"] == "chat.screen"]
        image = h.api.screen_preview(token)["image"]
        body = str(h.sse.requests[i].body)
        assert image in body and body.count("data:image/jpeg") == 1
        if i:
            assert previous not in body
        previous = image
    _, done = submit(h, "Астра, выключи режим экрана", "stop")
    assert "выключен" in done["text"] and not h.api.screen_status()["remaining"]
    submit(h, "А теперь?", "normal")
    assert "image_url" not in str(h.sse.requests[-1].body)
    assert len(h.sse.requests) == 3
    assert [c.args for c in monitors.call_args_list] == [("left",)] * 4


def test_denied_image_falls_back_locally_without_retry(runtime_harness, monitors):
    h = runtime_harness
    configure(h)
    assert h.api.select_screen("left")["selected"] == "left"
    h.sse.mode_fn = lambda *_: dict(kind="http_error", status=415)
    done = asyncio.run(photo_turn(h, h.api.capture_chat_screen()))
    assert done["type"] == "chat.done" and "синий" in done["text"]
    assert "Модель не приняла" in done["text"] and "memory_scope" not in done
    assert len(h.sse.requests) == 1 and not h.rt.services.recent


def test_revoking_consent_during_processing_cancels_upload(runtime_harness, monitors, monkeypatch):
    h = runtime_harness
    configure(h, "deepseek-chat")
    assert h.api.set_screen_cloud(True)

    def revoke(_):
        h.api.set_screen_cloud(False)
        return "Локальное описание"

    monkeypatch.setattr(local_vision, "describe_image", revoke)
    _, done = submit(h, "Посмотри на весь экран", "cancel")
    assert done["cancelled"] and not h.sse.requests


def test_mode_ends_on_expiry_switch_or_invalid_selection(runtime_harness, monitors):
    h = runtime_harness
    configure(h)
    assert h.api.set_screen_cloud(True)
    assert h.api.set_screen_mode(True)["remaining"]
    assert h.api.select_screen("left")["enabled"] is False
    assert not h.api.screen_status()["remaining"]
    h.api.set_screen_mode(True)
    assert h.api.new_conversation([], "next")
    assert not h.api.screen_status()["remaining"]
    assert h.api.set_screen_mode(True)["remaining"]
    assert h.api.select_screen("unknown")["error"]
    assert not h.api.screen_status()["remaining"]
    assert h.api.set_screen_mode(True)["remaining"]
    svc = h.rt.services
    svc.screen = replace(svc.screen, until=1)
    submit(h, "Какой цвет?", "expired")
    monitors.assert_not_called()
    assert "image_url" not in str(h.sse.requests[-1].body)


def test_local_voice_and_window_commands_are_separate(case, monitors):
    case.svc.profile["memory"] = False
    assert case.api.set_screen_mode(True)["remaining"]
    assert "синий" in asyncio.run(case.send("Астра, какой цвет?", spoken=True))
    assert "синий" in asyncio.run(case.send("Посмотри"))
    assert "Сейчас" in asyncio.run(case.send("Астра, который час?", spoken=True))
    assert "белый" in asyncio.run(case.send("Опиши окно"))
    assert case.driver.events == [("focus", 90)]
    assert "выключен" in asyncio.run(case.send("Астра, выключи режим экрана", spoken=True))
    assert [call.args for call in monitors.call_args_list] == [("main",), ("main",)]
    assert not case.calls


def test_read_only_window_with_no_text_never_sends_jpeg_to_text_model(case, monitors, monkeypatch):
    enable_cloud(case, monkeypatch, "deepseek")
    case.replies = [['{"action":"done","text":"Белый фон."}']]
    assert asyncio.run(case.send("Что видишь в окне?")) == "Белый фон."
    user = case.calls[0][-1]
    assert "images" not in user and "белый" in user["content"]
    assert case.driver.events == [("focus", 90)]
    monitors.assert_not_called()


def test_automatic_capture_keeps_hidden_dashboard_hidden(monitors, monkeypatch):
    win = Mock()
    monkeypatch.setattr(attachments, "_visible_dashboard", lambda _: None)
    assert attachments.screenshot(win, display_id="left", automatic=True).jpeg
    win.hide.assert_not_called()
    win.show.assert_not_called()
    monitors.assert_called_once_with("left")


@pytest.mark.parametrize("text", ["Объясни, как сделать снимок экрана", "не смотри на экран",
                                  "что видно в окне", "«Опиши экран»", "ты видишь мой экран?"])
def test_not_a_direct_screen_request(text):
    assert not attachments.screen_request(text)


def test_text_only_model_cannot_be_granted_photo_capability():
    photo = dict(role="user", content="Опиши", images=(b"\xff\xd8image",))
    with pytest.raises(cloud_ai.CloudAIError):
        cloud_ai._request("deepseek", "deepseek-chat", [photo], chat_images=True)

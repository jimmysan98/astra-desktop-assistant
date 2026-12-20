"""Full Runtime/WebSocket/HTTP tests. The shared fixture denies non-loopback sockets."""
import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.asyncio.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import cloud_ai, desktop_intents
from astra_assistant.tests.test_neon2_s14_runtime import (
    _configure_provider, _scoped_loopback_audit_hook, runtime_harness, PROVIDERS,
)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_cloud_remembers_questions_and_reopens_only_selected_thread(runtime_harness, provider):
    h = runtime_harness
    model = "deepseek-flash" if provider == "deepseek" else "test-model"
    _configure_provider(h, provider, model)
    h.rt.services.save(profile=dict(h.rt.services.profile, volume=0))
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": provider, "text": f"Реплика {idx}"}

    def send(text, mode="chat"):
        _, done = asyncio.run(h.ws_submit_and_collect(text, turn_id=f"q{len(h.sse.requests)}", mode=mode))
        assert done["type"] == "chat.done" and not done["cancelled"], done
        return json.dumps(h.sse.requests[-1].body, ensure_ascii=False)

    first = "Обсудим вулкан Этна"
    assert h.api.new_conversation([], "etna")
    send(first, "task")
    send("А какая у него высота?")
    send("Объясни короче", "code")
    request = send("А где это находится?")
    assert all(text in request for text in (first, "высота", "Объясни короче", "Реплика 1", "Реплика 3"))
    assert "Этна" not in send("Начинаем игру", "game")
    assert h.api.new_conversation()
    assert "Обсудим вулкан Этна" not in send("Обсудим вулкан Везувий")
    assert h.api.new_conversation([{"scope": "user", "question": first, "answer": "Реплика 1"}])
    request = send("Давай продолжим")
    assert first in request and "Везувий" not in request and "Начинаем игру" not in request
    assert h.api.new_conversation([], "etna")
    request = send("Напомни высоту")
    assert first in request and "Реплика 4" in request
    assert "Везувий" not in request and "Начинаем игру" not in request


def test_deepseek_voice_command_search_and_followup_over_wire(runtime_harness, monkeypatch):
    h = runtime_harness
    _configure_provider(h, "deepseek", "deepseek-flash")
    h.rt.services.save(profile=dict(h.rt.services.profile, volume=0, web=True))
    opened = Mock()
    monkeypatch.setattr(desktop_intents.os, "startfile", opened, raising=False)
    monkeypatch.setattr(h.rt.core, "capture_running", lambda: True)
    search = AsyncMock(return_value=[dict(title="Космос", snippet="Спутник Сатурна с озёрами.",
                                         url="https://example.invalid/titan")])
    monkeypatch.setattr(cloud_ai, "search", search)
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": "Титан."}

    async def voice(text, turn_id):
        async with connect(h.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": h.rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3))["type"] == "ready"
            h.rt.loop.call_soon_threadsafe(h.rt.handle, {"type": "speech", "id": turn_id,
                                                        "text": text, "stt_ms": 12}, b"")
            async with asyncio.timeout(6):
                while True:
                    event = json.loads(await ws.recv())
                    if event.get("id") == turn_id and event["type"] in ("chat.done", "error"):
                        assert event["type"] == "chat.done" and not event.get("cancelled"), event
                        return event

    assert "браузер" in asyncio.run(voice("Астра, ты можешь открыть браузер?", "run"))["text"]
    assert opened.call_count == 1 and not h.sse.requests
    answer = asyncio.run(voice("Астра, найди информацию о Титане", "search"))
    assert answer["text"] == "Титан." and answer["memory_scope"] == "user"
    search.assert_awaited_once_with("Титане")
    assert "Спутник Сатурна с озёрами." in json.dumps(h.sse.requests[0].body, ensure_ascii=False)
    asyncio.run(voice("А какова его масса?", "question"))
    wire = h.sse.requests[-1].body["messages"]
    assert wire[-3:] == [{"role": "user", "content": "Астра, найди информацию о Титане"},
                         {"role": "assistant", "content": "Титан."},
                         {"role": "user", "content": "А какова его масса?"}]
    assert opened.call_count == 1 and len(h.sse.requests) == 2

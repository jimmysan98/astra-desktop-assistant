"""No external connections or real account data. DPAPI uses temporary files only."""
import asyncio
from contextlib import aclosing
import json
import os
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock, patch

import msgpack
import pytest
from websockets.asyncio.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import bridge, config, voice_access
from astra_assistant.app.providers import fish_audio as fish
from astra_assistant.app.voice_access import VoiceAccess, VoiceRouter, split_voice

VOICE = "a" * 32
KEY = "fake-key-for-mock-server"


@pytest.fixture(autouse=True)
def no_user_credentials(monkeypatch):
    for key in ("ASTRA_OFFLINE", "ASTRA_ALLOW_CLOUD", *voice_access.SERVICES.values()):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_bridge_settings_dpapi_and_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "USER_CONFIG_FILE", tmp_path / "app.json")
    monkeypatch.setattr(bridge, "config", config.AppConfig())
    b = bridge.AstraBridge()
    b._voices = VoiceAccess(tmp_path)
    assert not b.get_voice_access()["fish"]["saved"]
    assert "error" in b.set_voice_access("fish", True)
    assert "error" in b.set_voice_access("fish", True, "bad\nkey")
    assert "error" in b.set_voice_access("../x", True, KEY)
    access = b.set_voice_access("fish", True, KEY)
    assert KEY not in json.dumps(access)
    assert access["fish"] == {"saved": True, "enabled": True}
    assert access["elevenlabs"] == {"saved": False, "enabled": False}
    b._voices = VoiceAccess(tmp_path)
    saved = {"voice": "fish:" + VOICE, "theme": "titan", "mode": "game"}
    assert b.save_settings(saved) == saved
    assert config.AppConfig.load().voice_id == saved["voice"]
    assert b._voices.require("fish") == KEY
    assert all(KEY.encode() not in p.read_bytes() for p in tmp_path.iterdir())
    with pytest.raises(ValueError):
        b.save_settings({**saved, "api_key": KEY})
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    assert b.get_settings()["voice"] == "xenia"
    assert not b.get_voice_access()["fish"]["enabled"]
    assert "error" in b.set_voice_access("fish", True, KEY)
    with patch.object(voice_access, "catalog", new_callable=AsyncMock) as request:
        assert "error" in b.search_fish_voices("Example")
        request.assert_not_called()
    monkeypatch.delenv("ASTRA_OFFLINE")
    assert b.get_settings() == saved
    b.set_voice_access("fish", False)
    assert b.get_settings()["voice"] == "xenia"
    with pytest.raises(ValueError):
        b.save_settings(saved)
    b.set_voice_access("fish", True)
    assert b.get_settings()["voice"] == "xenia"
    assert b.set_voice_access("fish", False, forget=True)["fish"] == {"enabled": False, "saved": False}
    with pytest.raises(ValueError):
        b._voices.require("fish")


@pytest.mark.parametrize("bad", ["fish:abc", "fish:" + VOICE + "/x", "elevenlabs:.", "elevenlabs:aidar",
                                 "edge:cloud", "elevenlabs:x?other=2", "", None, {}])
def test_id_allowlist(bad):
    with pytest.raises(ValueError):
        split_voice(bad)


def test_catalog_loopback(monkeypatch):
    async def run():
        from aiohttp import web
        requests = []

        async def models(r):
            requests.append((dict(r.query), r.headers["Authorization"]))
            if "title" not in r.query:
                return web.Response(status=401, text=KEY)
            return web.json_response({"total": 29, "items": [
                {"_id": VOICE, "title": "Тест", "author": {"nickname": "Автор"}, "ignored": KEY},
                {"_id": "invalid", "title": "Malformed"},
            ]})

        app = web.Application()
        app.router.add_get("/model", models)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            monkeypatch.setattr(fish, "CATALOG", f"http://127.0.0.1:{runner.addresses[0][1]}/model")
            result = await fish.catalog(KEY, " Джарвис ", 2, True)
            assert requests == [({"page_number": "2", "page_size": "9", "title": "Джарвис", "self": "true"},
                                 "Bearer " + KEY)]
            assert result == {"items": [{"id": VOICE, "title": "Тест", "author": "Автор"}],
                              "page": 2, "more": True}
            with pytest.raises(fish.FishError) as denied:
                await fish.catalog(KEY, "", 1, False)
            assert KEY not in str(denied.value)
            with pytest.raises(fish.FishError):
                await fish.catalog(KEY, "", 0, False)
        finally:
            await runner.cleanup()
    asyncio.run(run())


@pytest.mark.parametrize("case", ["ok", "error", "odd", "cancel", "lost", "empty"])
def test_fish_audio_websocket_loopback(case, monkeypatch, tmp_path):
    async def run():
        requests = []
        closed = asyncio.Event()

        async def on_connect(ws):
            try:
                requests.append((ws.request.headers["Authorization"], ws.request.headers["model"]))
                for _ in range(3):
                    requests.append(msgpack.unpackb(await ws.recv(), raw=False))
                if case == "error":
                    await ws.send(msgpack.packb({"event": "error", "message": KEY}))
                    return
                if case != "empty":
                    await ws.send(msgpack.packb({"event": "audio", "audio": b"\x10" * 961}))
                if case == "cancel":
                    await ws.wait_closed()
                    return
                if case == "lost":
                    return
                if case == "ok":
                    await ws.send(msgpack.packb({"event": "audio", "audio": b"\x20" * 7}))
                await ws.send(msgpack.packb({"event": "finish", "reason": "stop"}))
            finally:
                closed.set()

        async with serve(on_connect, "127.0.0.1", 0) as server:
            monkeypatch.setattr(fish, "LIVE", "ws://127.0.0.1:%d/v1/tts/live" % server.sockets[0].getsockname()[1])
            monkeypatch.setenv("ASTRA_FISH_KEY", KEY)
            monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "1")
            router = VoiceRouter(None, VoiceAccess(tmp_path))
            async with aclosing(router.synthesize_stream("Тест", "neutral", "fish:" + VOICE)) as stream:
                if case == "ok":
                    chunks = [x async for x in stream]
                    assert all(x.sample_rate == 24000 and len(x.pcm) <= 960 for x in chunks)
                    assert b"".join(x.pcm for x in chunks) == b"\x10" * 961 + b"\x20" * 7
                elif case == "cancel":
                    assert len((await anext(stream)).pcm) == 960
                else:
                    with pytest.raises(fish.FishError) as error:
                        [x async for x in stream]
                    assert KEY not in str(error.value)
            await asyncio.wait_for(closed.wait(), 2)
        assert requests[0] == ("Bearer " + KEY, "s3-pro")
        assert requests[1]["event"] == "start"
        assert requests[1]["request"]["reference_id"] == VOICE
        assert requests[1]["request"]["format"] == "pcm"
        assert requests[2:] == [{"event":"text","text":"Тест"},{"event":"stop"}]
    asyncio.run(run())


def test_local_prompts_never_start_models(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)

    async def run():
        router = VoiceRouter(None, VoiceAccess(tmp_path))
        for voice in voice_access.LOCAL[1:]:
            for phrase in voice_access.PROMPTS:
                chunks = [c async for c in router.synthesize_stream(phrase, "neutral", voice)]
                assert chunks and all(0 < len(c.pcm) <= 960 and c.sample_rate == 24000 for c in chunks)
        with pytest.raises(ValueError):
            await anext(router.synthesize_stream("Тест", "neutral", "fish:" + VOICE))
    asyncio.run(run())

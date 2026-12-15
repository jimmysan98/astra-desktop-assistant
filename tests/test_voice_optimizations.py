"""Warm and idle voice paths. No real outputs, accounts, microphones or cloud."""
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest
from websockets.asyncio.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import portable_core, voice_access
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.voice_access import VoiceRouter


class Local:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def synthesize_stream(self, text, emotion, voice):
        self.calls.append((text, emotion, voice))
        yield PcmChunk(b"\x01\x02", 24000)
        if self.fail:
            raise RuntimeError("Interrupted after first chunk")
        yield PcmChunk(b"\x03\x04", 24000)


async def render(router, text, emotion="neutral", voice="xenia"):
    return [chunk async for chunk in router.synthesize_stream(text, emotion, voice)]


def test_cached_system_voice_is_exact_and_isolated():
    local = Local()
    router = VoiceRouter(local, None)

    async def run():
        text = "Сейчас 12:05."
        expected = await render(router, text)
        assert await render(router, text) == expected
        assert len(local.calls) == 1
        await render(router, text, "happy")
        await render(router, text, voice="baya")
        await render(router, "Сейчас 12:06.")
        assert len(local.calls) == 4
        router.cache.clear()
        assert router.cache.size == 0
        await render(router, text)
        assert len(local.calls) == 5
    asyncio.run(run())


def test_no_personal_cloud_failed_or_cancelled_audio_in_cache(monkeypatch):
    local = Local()
    access = Mock()
    access.require.return_value = "fixture"
    monkeypatch.setattr(voice_access, "FishAudio", lambda *_: local)
    router = VoiceRouter(local, access)

    async def run():
        for _ in range(2):
            await render(router, "Мой адрес изменился.")
            await render(router, "Сейчас 12:05. Личные данные.")
            await render(router, "Да", voice="fish:" + "a"*32)
        assert len(local.calls) == 6 and access.require.call_count == 2
        async with aclosing(router.synthesize_stream("Да", "neutral", "xenia")) as stream:
            await anext(stream)
        local.fail = True
        with pytest.raises(RuntimeError):
            await render(router, "Нет")
        assert router.cache.size == 0 and not router.cache.entries
    asyncio.run(run())


def test_cache_limits_by_lru_bytes_and_phrase_size():
    local = Local()
    router = VoiceRouter(local, None)
    router.cache.max_entries = 2

    async def run():
        for text in ("Да", "Нет", "Да", "Поняла", "Да", "Нет"):
            await render(router, text)
        assert len(local.calls) == 4
        assert router.cache.size == 8
        router.cache.max_bytes = 5
        await render(router, "Я слушаю")
        assert router.cache.size == 4 and len(router.cache.entries) == 1
        router.cache.clear()
        router.cache.max_phrase = 2
        await render(router, "Да")
        assert not router.cache.entries
    asyncio.run(run())


def test_prebuilt_prompt_keeps_playing_without_worker_or_second_read(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)
    monkeypatch.setattr(voice_access, "RESOURCES_DIR", tmp_path)
    path = tmp_path / "prompts" / "xenia-ready.pcm"
    path.parent.mkdir()
    path.write_bytes(b"\x01\x00" * 960)
    router = VoiceRouter(None, None)

    async def run():
        first = await render(router, "Слушаю.")
        path.unlink()
        assert first == await render(router, "Слушаю.")
        assert len(first) == 2
    asyncio.run(run())


def test_telemetry_runs_only_for_authenticated_dashboard():
    async def run():
        core = portable_core.PortableCore()
        url = await core.open("session", lambda *_: None)

        async def login(role):
            ws = await connect(url, proxy=None)
            await ws.send(json.dumps({"v":1, "type":"auth", "role":role, "token":"session"}))
            assert json.loads(await ws.recv())["type"] == "ready"
            return ws

        try:
            assert core._metrics is None
            avatar = await login("avatar")
            assert core._metrics is None
            dash = await login("dashboard")
            assert json.loads(await asyncio.wait_for(dash.recv(), 2))["type"] == "telemetry"
            timer = core._metrics
            other = await login("dashboard")
            assert core._metrics is timer
            await dash.close()
            assert core._metrics is not None
            await other.close()
            async with asyncio.timeout(2):
                while core._metrics is not None:
                    await asyncio.sleep(.01)
            assert not core._clients["dashboard"]
            await avatar.close()
        finally:
            await core.close()
    asyncio.run(run())


def test_no_avatar_skips_idle_lipsync_but_preserves_capture_levels():
    core = portable_core.PortableCore()
    core._out = Mock(samplerate=24000)
    core._loop = Mock()
    epoch = core.begin_playback()
    pcm = b"\0\x40" * 400
    assert core.write_pcm(epoch, pcm, 24000)
    assert core._level == 0 and not core._mouth
    core._input = Mock()
    core._input.is_alive.return_value = True
    assert core.write_pcm(epoch, pcm, 24000)
    assert core._level == .5
    core._loop.call_soon_threadsafe.assert_not_called()
    core._clients["avatar"].add(object())
    assert core.write_pcm(epoch, pcm, 24000)
    assert core._loop.call_soon_threadsafe.call_count == 1
    assert len(core._loop.call_soon_threadsafe.call_args.args[2]) == 32

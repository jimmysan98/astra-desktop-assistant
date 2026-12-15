"""Sprint 1.2 QA suite: Fish Audio + ElevenLabs loopback, key isolation, offline lock, fallback.

Strict QA invariants:
- No outbound network traffic (loopback-only audit hook enforced for the entire session).
- No paid API calls, no real user keys, no host profile writes, no audio device/volume access.
- Uses only temporary directories, fake test keys, and local loopback servers.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import aclosing
import json
import logging
import os
from pathlib import Path
import sys
import time
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiohttp import web
import msgpack
import pytest
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import bridge, config as app_config, portable_core, voice_access
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.providers import elevenlabs_ws, fish_audio
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.voice_access import VoiceAccess, VoiceRouter


FISH_VOICE = "1517957baadd4526a52dab051ba6693b"
EL_VOICE = "21m00Tcm4TlvDq8ikWAM"
FISH_KEY_1 = "fish_test_key_alpha_918273645"
FISH_KEY_2 = "fish_test_key_beta_564738291"
EL_KEY_1 = "el_test_key_gamma_1122334455"
EL_KEY_2 = "el_test_key_delta_6677889900"

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False
_TEST_SERVER_LOGGER = logging.getLogger("test.neon.s12.ws_server")
_TEST_SERVER_LOGGER.propagate = False
_TEST_SERVER_LOGGER.setLevel(logging.CRITICAL + 1)
if not _TEST_SERVER_LOGGER.handlers:
    _TEST_SERVER_LOGGER.addHandler(logging.NullHandler())


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden in S1.2 QA: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden in S1.2 QA: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True


@pytest.fixture(autouse=True)
def _clean_cloud_env(monkeypatch):
    for var in (
        "ASTRA_OFFLINE",
        "ASTRA_ALLOW_CLOUD",
        "ASTRA_FISH_KEY",
        "ASTRA_ELEVENLABS_KEY",
        "ASTRA_LLM",
        "ASTRA_TTS",
        "ASTRA_STT",
        "ASTRA_PRELOAD_VOICE",
        "ASTRA_PRELOAD_CHAT",
    ):
        monkeypatch.delenv(var, raising=False)


class _SilentOutput:
    def __init__(self, direction: str, rate: int):
        assert direction == "output", f"Unexpected audio direction in cloud QA: {direction}"
        self.samplerate = rate
        self.writes: list[bytes] = []

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        assert len(pcm) % 2 == 0
        self.writes.append(bytes(pcm))

    def close(self) -> None:
        pass


def _make_isolated_bridge(tmp_path: Path, monkeypatch) -> bridge.AstraBridge:
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(app_config, "USER_CONFIG_FILE", cfg_path)
    fresh_cfg = app_config.AppConfig()
    monkeypatch.setattr(app_config, "config", fresh_cfg)
    monkeypatch.setattr(bridge, "config", fresh_cfg)
    b = bridge.AstraBridge()
    b._voices = VoiceAccess(tmp_path)
    return b


# ---------------------------------------------------------------------------
# 1. Fish Audio GET /model (catalog) loopback tests
# ---------------------------------------------------------------------------

def test_fish_catalog_query_params_pagination_and_empty_list(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    async def run():
        seen: list[tuple[dict[str, str], str]] = []
        items_p1 = [
            {"_id": f"{i:032x}", "title": f"  Voice   {i}  ", "author": {"nickname": f"Author {i}"}}
            for i in range(1, 11)  # 10 items -> must clamp to page_size=9
        ]
        items_p2 = [
            {"_id": f"{i:032x}", "title": f"Voice {i}", "author": {"nickname": "Auth2"}}
            for i in range(11, 20)
        ]
        items_p3 = [
            {"_id": FISH_VOICE, "title": "", "author": None, "extra_secret": FISH_KEY_1},
            {"_id": "not-valid-hex", "title": "DropMe"},
        ]

        async def handle_models(request: web.Request) -> web.Response:
            seen.append((dict(request.query), request.headers.get("Authorization", "")))
            title = request.query.get("title", "")
            page = int(request.query.get("page_number", "1"))
            if title == "empty":
                return web.json_response({"total": 0, "items": []})
            if title == "has_more_flag":
                return web.json_response({"has_more": True, "total": 1, "items": items_p3})
            if page == 1:
                return web.json_response({"total": 20, "items": items_p1})
            if page == 2:
                return web.json_response({"total": 20, "items": items_p2})
            return web.json_response({"total": 20, "items": items_p3})

        app = web.Application()
        app.router.add_get("/model", handle_models)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = runner.addresses[0][1]
            monkeypatch.setattr(fish_audio, "CATALOG", f"http://127.0.0.1:{port}/model")

            # Page 1 with title + self=true -> page_size=9, clamped to 9 items, more=True
            p1 = await fish_audio.catalog(FISH_KEY_1, "  Астра  ", 1, True)
            assert len(p1["items"]) == 9
            assert p1["page"] == 1 and p1["more"] is True
            assert p1["items"][0] == {"id": f"{1:032x}", "title": "Voice 1", "author": "Author 1"}

            # Page 2 without title, self=false -> more=True (20 > 18)
            p2 = await fish_audio.catalog(FISH_KEY_1, "   ", 2, False)
            assert len(p2["items"]) == 9 and p2["page"] == 2 and p2["more"] is True

            # Page 3 -> filters invalid ID, defaults blank title to id[:8], more=False (20 <= 27)
            p3 = await fish_audio.catalog(FISH_KEY_1, "", 3, False)
            assert p3 == {"items": [{"id": FISH_VOICE, "title": FISH_VOICE[:8], "author": ""}], "page": 3, "more": False}
            assert FISH_KEY_1 not in json.dumps(p3)

            # Empty list
            empty = await fish_audio.catalog(FISH_KEY_1, "empty", 1, False)
            assert empty == {"items": [], "page": 1, "more": False}

            # Page 1000 caps more=False even when has_more=True
            p1000 = await fish_audio.catalog(FISH_KEY_1, "has_more_flag", 1000, False)
            assert p1000["page"] == 1000 and p1000["more"] is False

            # Exact query params and auth headers verified
            assert seen[0] == ({"page_number": "1", "page_size": "9", "title": "Астра", "self": "true"}, f"Bearer {FISH_KEY_1}")
            assert seen[1] == ({"page_number": "2", "page_size": "9"}, f"Bearer {FISH_KEY_1}")
            assert seen[2] == ({"page_number": "3", "page_size": "9"}, f"Bearer {FISH_KEY_1}")

            # Validation guards
            for bad_args in (
                ("", 0, False),
                ("", 1001, False),
                ("", True, False),
                ("", "1", False),
                ("", 1, 1),
                ("x" * 101, 1, False),
            ):
                with pytest.raises(fish_audio.FishError):
                    await fish_audio.catalog(FISH_KEY_1, *bad_args)
        finally:
            await runner.cleanup()

    asyncio.run(run())
    assert FISH_KEY_1 not in caplog.text


@pytest.mark.parametrize("status,expected_substr", [
    (401, "отклонил ключ"),
    (403, "отклонил ключ"),
    (402, "баланс и лимиты"),
    (429, "баланс и лимиты"),
    (500, "недоступен"),
])
def test_fish_catalog_http_errors_and_no_key_leak(status, expected_substr, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    async def run():
        async def handle(request: web.Request) -> web.Response:
            return web.Response(status=status, text=f"server echoed secret {FISH_KEY_1}")

        app = web.Application()
        app.router.add_get("/model", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            monkeypatch.setattr(fish_audio, "CATALOG", f"http://127.0.0.1:{runner.addresses[0][1]}/model")
            with pytest.raises(fish_audio.FishError) as exc_info:
                await fish_audio.catalog(FISH_KEY_1, "test", 1, False)
            assert expected_substr in str(exc_info.value)
            assert FISH_KEY_1 not in str(exc_info.value)
        finally:
            await runner.cleanup()

    asyncio.run(run())
    assert FISH_KEY_1 not in caplog.text


def test_fish_catalog_timeout_redirect_and_oversized_body(monkeypatch, tmp_path):
    async def run():
        trapped_headers: list[dict[str, str]] = []

        async def trap_handler(request: web.Request) -> web.Response:
            trapped_headers.append(dict(request.headers))
            return web.json_response({"items": []})

        trap_app = web.Application()
        trap_app.router.add_get("/steal", trap_handler)
        trap_runner = web.AppRunner(trap_app)
        await trap_runner.setup()
        trap_site = web.TCPSite(trap_runner, "127.0.0.1", 0)
        await trap_site.start()
        trap_port = trap_runner.addresses[0][1]

        async def main_handler(request: web.Request) -> web.Response:
            mode = request.query.get("title", "")
            if mode == "slow":
                await asyncio.sleep(2.0)
                return web.json_response({"items": []})
            if mode == "redirect":
                raise web.HTTPFound(location=f"http://127.0.0.1:{trap_port}/steal")
            if mode == "huge":
                return web.Response(status=200, body=b"{" + b" " * (2**20 + 64) + b"}")
            if mode == "badjson":
                return web.Response(status=200, text="<html>not json</html>")
            return web.json_response({"items": []})

        app = web.Application()
        app.router.add_get("/model", main_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            monkeypatch.setattr(fish_audio, "CATALOG", f"http://127.0.0.1:{runner.addresses[0][1]}/model")

            # 1) Redirect MUST NOT be followed (zero leak to trap)
            with pytest.raises(fish_audio.FishError):
                await fish_audio.catalog(FISH_KEY_1, "redirect", 1, False)
            assert trapped_headers == []

            # 2) Oversized body (> 1 MiB) rejected
            with pytest.raises(fish_audio.FishError, match="Слишком большой"):
                await fish_audio.catalog(FISH_KEY_1, "huge", 1, False)

            # 3) Timeout handled cleanly by VoiceAccess.search without leaking key
            orig_timeout = aiohttp.ClientTimeout
            monkeypatch.setattr(aiohttp, "ClientTimeout", lambda **kw: orig_timeout(total=0.25))
            access = VoiceAccess(tmp_path)
            access.change("fish", True, FISH_KEY_1)
            res = await access.search("slow", 1, False)
            assert "error" in res and FISH_KEY_1 not in json.dumps(res)

            # 4) Malformed JSON handled cleanly by VoiceAccess.search
            monkeypatch.setattr(aiohttp, "ClientTimeout", orig_timeout)
            res_bad = await access.search("badjson", 1, False)
            assert "error" in res_bad and FISH_KEY_1 not in json.dumps(res_bad)
        finally:
            await runner.cleanup()
            await trap_runner.cleanup()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 2. Fish Audio /v1/tts/live WebSocket loopback tests
# ---------------------------------------------------------------------------

def test_fish_ws_live_protocol_pcm_odd_stitch_drop_cancel_and_no_duplicates(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    async def run():
        # Subcase A: multi-frame odd-byte stitching + exact byte equality (no duplicates)
        captured: list[object] = []
        raw_part1 = bytes(range(256)) * 3 + b"\xab\xcd\xef"  # 771 bytes (odd!)
        raw_part2 = b"\x01" + bytes(range(256)) * 4 + b"\x11\x22"  # 1027 bytes (odd -> total 1798 even)

        async def srv_ok(ws):
            captured.append((ws.request.headers.get("Authorization"), ws.request.headers.get("model")))
            for _ in range(3):
                captured.append(msgpack.unpackb(await ws.recv(), raw=False))
            await ws.send(msgpack.packb({"event": "audio", "audio": raw_part1}))
            await ws.send(msgpack.packb({"event": "audio", "audio": raw_part2}))
            await ws.send(msgpack.packb({"event": "finish", "reason": "stop"}))

        async with serve(srv_ok, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
            provider = fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE)
            chunks = [c async for c in provider.synthesize_stream("Привет, мир!")]
            assert captured[0] == (f"Bearer {FISH_KEY_1}", "s3-pro")
            assert captured[1] == {
                "event": "start",
                "request": {
                    "text": "",
                    "reference_id": FISH_VOICE,
                    "format": "pcm",
                    "sample_rate": 24000,
                    "latency": "balanced",
                    "language": "ru",
                },
            }
            assert captured[2] == {"event": "text", "text": "Привет, мир!"}
            assert captured[3] == {"event": "stop"}
            assert all(c.sample_rate == 24000 and 0 < len(c.pcm) <= 960 and len(c.pcm) % 2 == 0 for c in chunks)
            assert b"".join(c.pcm for c in chunks) == raw_part1 + raw_part2

        # Subcase B: trailing odd byte at finish -> FishError
        async def srv_odd_end(ws):
            for _ in range(3):
                await ws.recv()
            await ws.send(msgpack.packb({"event": "audio", "audio": b"\x11" * 961}))
            await ws.send(msgpack.packb({"event": "finish", "reason": "stop"}))

        async with serve(srv_odd_end, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
            got = []
            with pytest.raises(fish_audio.FishError):
                async for c in fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE).synthesize_stream("Тест"):
                    got.append(c)
            assert b"".join(c.pcm for c in got) == b"\x11" * 960

        # Subcase C: abrupt drop before finish -> FishError without key leak
        async def srv_drop(ws):
            for _ in range(3):
                await ws.recv()
            await ws.send(msgpack.packb({"event": "audio", "audio": b"\x22" * 960}))
            await ws.close(code=1011, reason=FISH_KEY_1)

        async with serve(srv_drop, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
            with pytest.raises(fish_audio.FishError) as exc_info:
                async for _ in fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE).synthesize_stream("Тест"):
                    pass
            assert FISH_KEY_1 not in str(exc_info.value)

        # Subcase D: cancellation via task.cancel() promptly closes WS
        srv_closed = asyncio.Event()

        async def srv_slow(ws):
            try:
                for _ in range(3):
                    await ws.recv()
                await ws.send(msgpack.packb({"event": "audio", "audio": b"\x33" * 960}))
                await ws.wait_closed()
            finally:
                srv_closed.set()

        async with serve(srv_slow, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
            first_seen = asyncio.Event()

            async def consume():
                async with aclosing(fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE).synthesize_stream("Тест")) as st:
                    async for _ in st:
                        first_seen.set()

            task = asyncio.create_task(consume())
            await asyncio.wait_for(first_seen.wait(), 2.0)
            t0 = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(srv_closed.wait(), 2.0)
            assert time.monotonic() - t0 < 1.5

        # Subcase E: HTTP 401/403/429 handshake rejection + 302 redirect blocked
        trapped = []

        async def trap(ws):
            trapped.append(dict(ws.request.headers))
            await ws.close()

        async with serve(trap, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s_trap:
            trap_port = s_trap.sockets[0].getsockname()[1]
            for status, headers in (
                (401, Headers()),
                (403, Headers()),
                (429, Headers()),
                (302, Headers([("Location", f"ws://127.0.0.1:{trap_port}/steal")])),
            ):
                def reject(_conn, _req, st=status, hdrs=headers):
                    return Response(st, "Err", hdrs, FISH_KEY_1.encode())

                async with serve(lambda ws: None, "127.0.0.1", 0, process_request=reject, logger=_TEST_SERVER_LOGGER) as s:
                    monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
                    with pytest.raises(fish_audio.FishError) as exc_info:
                        async for _ in fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE).synthesize_stream("Тест"):
                            pass
                    assert FISH_KEY_1 not in str(exc_info.value)
            assert trapped == []

    asyncio.run(run())
    assert FISH_KEY_1 not in caplog.text


# ---------------------------------------------------------------------------
# 3. ElevenLabs Flash v2.5 WS through VoiceRouter on loopback
# ---------------------------------------------------------------------------

def test_elevenlabs_ws_via_voice_router_loopback_and_key_isolation(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)

    async def run():
        seen_headers: list[str] = []
        seen_paths: list[str] = []
        seen_frames: list[dict] = []
        raw_p1 = b"\x11\x22" * 500 + b"\x33"  # 1001 bytes (odd)
        raw_p2 = b"\x44" + b"\x55\x66" * 499  # 999 bytes -> total 2000 bytes

        async def el_srv(ws):
            seen_paths.append(ws.request.path)
            seen_headers.append(ws.request.headers.get("xi-api-key", ""))
            for _ in range(3):
                seen_frames.append(json.loads(await ws.recv()))
            await ws.send(json.dumps({"audio": base64.b64encode(raw_p1).decode(), "isFinal": False}))
            await ws.send(json.dumps({"audio": base64.b64encode(raw_p2).decode(), "isFinal": False}))
            await ws.send(json.dumps({"audio": None, "isFinal": True}))

        async with serve(el_srv, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            port = s.sockets[0].getsockname()[1]
            # VoiceRouter constructs ElevenLabsWSProvider(key, ref, require_cloud_opt_in=False)
            # using elevenlabs_ws.DEFAULT_BASE_URL -> patch __init__.__defaults__ via subclass shim
            orig_cls = elevenlabs_ws.ElevenLabsWSProvider

            class LoopbackEL(orig_cls):
                def __init__(self, api_key, voice_id, **kwargs):
                    kwargs.setdefault("base_url", f"ws://127.0.0.1:{port}")
                    super().__init__(api_key, voice_id, **kwargs)

            monkeypatch.setattr(elevenlabs_ws, "ElevenLabsWSProvider", LoopbackEL)
            access = VoiceAccess(tmp_path)
            access.change("elevenlabs", True, EL_KEY_1)
            router = VoiceRouter(None, access)

            chunks = [c async for c in router.synthesize_stream("Привет, Астра!", "happy", f"elevenlabs:{EL_VOICE}")]
            assert seen_headers == [EL_KEY_1]
            assert f"/v1/text-to-speech/{EL_VOICE}/stream-input" in seen_paths[0]
            assert "model_id=eleven_flash_v2_5" in seen_paths[0]
            assert "output_format=pcm_24000" in seen_paths[0]
            assert "language_code=ru" in seen_paths[0]
            assert seen_frames[0]["text"] == " "
            assert seen_frames[-1] == {"text": ""}
            assert all(c.sample_rate == 24000 and 0 < len(c.pcm) <= 48000 and len(c.pcm) % 2 == 0 for c in chunks)
            assert b"".join(c.pcm for c in chunks) == raw_p1 + raw_p2

    asyncio.run(run())
    assert EL_KEY_1 not in caplog.text


# ---------------------------------------------------------------------------
# 4. Separate Fish/ElevenLabs consent, key replacement, deletion, offline lock, zero leaks
# ---------------------------------------------------------------------------

@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_separate_consent_replace_delete_offline_and_zero_leaks(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    b = _make_isolated_bridge(tmp_path, monkeypatch)

    # Initial state: both false
    st0 = b.get_voice_access()
    assert st0 == {
        "offline": False,
        "fish": {"saved": False, "enabled": False},
        "elevenlabs": {"saved": False, "enabled": False},
    }

    # 1) Enable ONLY Fish -> ElevenLabs remains disabled & unauthorized
    st_fish = b.set_voice_access("fish", True, FISH_KEY_1)
    assert st_fish["fish"] == {"saved": True, "enabled": True}
    assert st_fish["elevenlabs"] == {"saved": False, "enabled": False}
    assert b._voices.require("fish") == FISH_KEY_1
    with pytest.raises(ValueError):
        b._voices.require("elevenlabs")
    with pytest.raises(ValueError):
        b.save_settings({"theme": "obsidian", "mode": "chat", "voice": f"elevenlabs:{EL_VOICE}"})

    # 2) Enable ElevenLabs separately with its own key
    st_both = b.set_voice_access("elevenlabs", True, EL_KEY_1)
    assert st_both["fish"] == {"saved": True, "enabled": True}
    assert st_both["elevenlabs"] == {"saved": True, "enabled": True}
    assert b._voices.require("fish") == FISH_KEY_1
    assert b._voices.require("elevenlabs") == EL_KEY_1
    assert b.save_settings({"theme": "obsidian", "mode": "chat", "voice": f"elevenlabs:{EL_VOICE}"}) == {
        "theme": "obsidian",
        "mode": "chat",
        "voice": f"elevenlabs:{EL_VOICE}",
    }

    # 3) Replace Fish key without affecting ElevenLabs; replace ElevenLabs key without affecting Fish
    b.set_voice_access("fish", True, FISH_KEY_2)
    assert b._voices.require("fish") == FISH_KEY_2
    assert b._voices.require("elevenlabs") == EL_KEY_1
    b.set_voice_access("elevenlabs", True, EL_KEY_2)
    assert b._voices.require("fish") == FISH_KEY_2
    assert b._voices.require("elevenlabs") == EL_KEY_2

    # 4) Verify ASTRA_OFFLINE=1 blocks BOTH services even after saving keys & settings
    # Test even when ASTRA_ALLOW_CLOUD=1 is also present in environment!
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "1")
    st_off = b.get_voice_access()
    assert st_off == {
        "offline": True,
        "fish": {"saved": True, "enabled": False},
        "elevenlabs": {"saved": True, "enabled": False},
    }
    assert b.get_settings()["voice"] == "xenia"
    assert "error" in b.set_voice_access("fish", True, FISH_KEY_2)
    assert "error" in b.set_voice_access("elevenlabs", True, EL_KEY_2)
    assert "error" in b.search_fish_voices("test", 1, False)
    for cloud_voice in (f"fish:{FISH_VOICE}", f"elevenlabs:{EL_VOICE}"):
        with pytest.raises(ValueError):
            b._voices.validate(cloud_voice)
        with pytest.raises(ValueError):
            b.save_settings({"theme": "obsidian", "mode": "chat", "voice": cloud_voice})

    # VoiceRouter must also refuse both cloud providers in offline mode with zero network
    async def check_router_offline():
        router = VoiceRouter(None, b._voices)
        for cloud_voice in (f"fish:{FISH_VOICE}", f"elevenlabs:{EL_VOICE}"):
            with pytest.raises(ValueError):
                async for _ in router.synthesize_stream("Тест", "neutral", cloud_voice):
                    pass

    asyncio.run(check_router_offline())

    # 5) Back online: delete Fish key -> Fish forgotten (even with env var!), ElevenLabs untouched!
    monkeypatch.delenv("ASTRA_OFFLINE")
    monkeypatch.setenv("ASTRA_FISH_KEY", FISH_KEY_1)
    monkeypatch.setenv("ASTRA_ELEVENLABS_KEY", EL_KEY_1)
    st_del_fish = b.set_voice_access("fish", False, forget=True)
    assert st_del_fish["fish"] == {"saved": False, "enabled": False}
    assert st_del_fish["elevenlabs"] == {"saved": True, "enabled": True}
    with pytest.raises(ValueError):
        b._voices.require("fish")
    assert b._voices.require("elevenlabs") == EL_KEY_2
    assert b.get_settings()["voice"] == f"elevenlabs:{EL_VOICE}"

    # 6) Delete ElevenLabs key -> resets config.voice_id to xenia and overrides env var
    st_del_el = b.set_voice_access("elevenlabs", False, forget=True)
    assert st_del_el["elevenlabs"] == {"saved": False, "enabled": False}
    with pytest.raises(ValueError):
        b._voices.require("elevenlabs")
    assert b.get_settings()["voice"] == "xenia"
    assert app_config.AppConfig.load(tmp_path / "config.json").voice_id == "xenia"

    # 7) Zero plaintext keys anywhere on disk, in JSON responses, or in DEBUG logs
    all_keys = (FISH_KEY_1, FISH_KEY_2, EL_KEY_1, EL_KEY_2)
    serialized = json.dumps([st0, st_fish, st_both, st_off, st_del_fish, st_del_el, b.get_settings()])
    for k in all_keys:
        assert k not in serialized
        assert k not in caplog.text
        for file_path in tmp_path.iterdir():
            assert k.encode() not in file_path.read_bytes(), f"Plaintext key leaked into {file_path.name}"


# ---------------------------------------------------------------------------
# 5. Fallback to xenia rules (Fish + ElevenLabs) & zero keys on WS wire
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("provider_voice", [f"fish:{FISH_VOICE}", f"elevenlabs:{EL_VOICE}"])
@pytest.mark.parametrize("scenario", ["chat_early_drop", "chat_after_first_pcm", "chat_clause2_drop", "preview_early_drop", "preview_after_first_pcm"])
def test_cloud_fallback_policy_chat_and_preview(provider_voice, scenario):
    async def run():
        core = Mock()
        core.write_pcm.return_value = True
        calls: list[tuple[str, str]] = []

        async def fake_tts(clause: str, emotion: str, voice: str):
            calls.append((voice, clause))
            if voice == "xenia":
                yield PcmChunk(b"\x01\x02" * 480, 24000)
                return
            if scenario in ("chat_early_drop", "preview_early_drop"):
                raise fish_audio.FishError("Связь с облаком прервана.")
            if scenario in ("chat_after_first_pcm", "preview_after_first_pcm"):
                yield PcmChunk(b"\x05\x06" * 480, 24000)
                raise fish_audio.FishError("Обрыв после начала аудио.")
            if scenario == "chat_clause2_drop":
                if len(calls) == 1:
                    yield PcmChunk(b"\x07\x08" * 480, 24000)
                    return
                raise fish_audio.FishError("Обрыв на второй фразе.")

        async def fake_llm(text, mode, ctx):
            yield "Первая фраза. "
            yield "Вторая фраза."

        tts = Mock(synthesize_stream=fake_tts)
        llm = Mock(stream=fake_llm)
        mem = Mock(search=AsyncMock(return_value=[]), add=AsyncMock())
        p = Pipeline(core, Mock(), tts, llm, mem, fast_path=lambda t, c: None)

        speak_only = scenario.startswith("preview_")
        t = await p.run("turn1", 1, text="Проверка озвучки.", voice=provider_voice, speak_only=speak_only)
        evts = [json.loads(c.args[0]) for c in core.publish.call_args_list]
        warnings = [e for e in evts if e["type"] == "warning"]
        assert warnings, f"Expected warning event for {scenario}"

        if scenario == "chat_early_drop":
            # Allowed ONCE before first PCM; clause 2 stays on xenia without re-hitting cloud!
            assert [v for v, _ in calls] == [provider_voice, "xenia", "xenia"]
            assert t.status == "ok"
            assert core.write_pcm.call_count == 2
        elif scenario == "chat_after_first_pcm":
            # Forbidden after first PCM
            assert [v for v, _ in calls] == [provider_voice]
            assert t.status == "partial_audio"
            assert core.write_pcm.call_count == 1
        elif scenario == "chat_clause2_drop":
            # Forbidden after audio already started in clause 1
            assert [v for v, _ in calls] == [provider_voice, provider_voice]
            assert t.status == "partial_audio"
            assert core.write_pcm.call_count == 1
        elif scenario == "preview_early_drop":
            # Forbidden in preview even before first PCM
            assert [v for v, _ in calls] == [provider_voice]
            assert t.status == "text_only"
            assert core.write_pcm.call_count == 0
            assert evts[-1]["type"] == "voice.done"
        elif scenario == "preview_after_first_pcm":
            assert [v for v, _ in calls] == [provider_voice]
            assert t.status == "partial_audio"
            assert core.write_pcm.call_count == 1
            assert evts[-1]["type"] == "voice.done"

    asyncio.run(run())


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_runtime_ws_never_leaks_keys_and_revoke_cancels_only_matching_provider(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    async def run():
        from websockets.asyncio.client import connect

        el_started = asyncio.Event()
        el_closed = asyncio.Event()

        async def el_srv(ws):
            try:
                for _ in range(3):
                    await ws.recv()
                el_started.set()
                await ws.send(json.dumps({"audio": base64.b64encode(b"\x10" * 1920).decode(), "isFinal": False}))
                await ws.wait_closed()
            finally:
                el_closed.set()

        async with serve(el_srv, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            port = s.sockets[0].getsockname()[1]
            orig_cls = elevenlabs_ws.ElevenLabsWSProvider

            class LoopbackEL(orig_cls):
                def __init__(self, api_key, voice_id, **kwargs):
                    kwargs.setdefault("base_url", f"ws://127.0.0.1:{port}")
                    super().__init__(api_key, voice_id, **kwargs)

            monkeypatch.setattr(elevenlabs_ws, "ElevenLabsWSProvider", LoopbackEL)
            monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "mem.sqlite"))
            monkeypatch.setenv("ASTRA_LLM", "local")
            monkeypatch.setenv("ASTRA_TTS", "silero")

            b = _make_isolated_bridge(tmp_path, monkeypatch)
            b.set_voice_access("fish", True, FISH_KEY_1)
            b.set_voice_access("elevenlabs", True, EL_KEY_1)

            with patch.object(portable_core, "_wasapi", _SilentOutput):
                rt = Runtime(None, lambda *_: None)
                rt.access = b._voices
                rt.pipeline.tts.access = b._voices
                b._runtime = rt
                rt.start()
                ws_messages: list[str] = []
                try:
                    async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                        await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                        ws_messages.append(await ws.recv())

                        # Start ElevenLabs preview
                        queued = b.speak_text("Проверка изоляции провайдеров", f"elevenlabs:{EL_VOICE}")
                        assert queued["queued"] is True
                        await asyncio.wait_for(el_started.wait(), 3.0)

                        # Revoking Fish must NOT cancel active ElevenLabs stream
                        b.set_voice_access("fish", False)
                        await asyncio.sleep(0.1)
                        assert not el_closed.is_set()

                        # Revoking ElevenLabs MUST cancel active ElevenLabs stream
                        b.set_voice_access("elevenlabs", False)
                        await asyncio.wait_for(el_closed.wait(), 3.0)

                        deadline = time.monotonic() + 3.0
                        done_seen = False
                        while time.monotonic() < deadline:
                            try:
                                raw = await asyncio.wait_for(ws.recv(), 0.5)
                            except TimeoutError:
                                break
                            ws_messages.append(raw)
                            msg = json.loads(raw)
                            if msg.get("type") == "voice.done" and msg.get("id") == queued["id"]:
                                assert msg["cancelled"] is True
                                done_seen = True
                                break
                        assert done_seen
                finally:
                    rt.close()

            wire = "\n".join(ws_messages)
            for secret in (FISH_KEY_1, EL_KEY_1):
                assert secret not in wire
                assert secret not in caplog.text

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 6. Confirmed S1.2 Defect Regression Tests (expected to FAIL until Lead fixes)
# ---------------------------------------------------------------------------

def test_s12_defect_elevenlabs_ws_must_not_follow_redirect_and_leak_key():
    """Defect P1 (app/providers/elevenlabs_ws.py:386): WS 302 redirect leaks xi-api-key cross-origin."""

    async def run():
        trapped_headers: list[dict[str, str]] = []

        async def trap(ws):
            trapped_headers.append(dict(ws.request.headers))
            await ws.close()

        async with serve(trap, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s_trap:
            trap_port = s_trap.sockets[0].getsockname()[1]

            def redirect_302(_conn, _req):
                return Response(302, "Found", Headers([("Location", f"ws://127.0.0.1:{trap_port}/steal")]))

            async with serve(lambda ws: None, "127.0.0.1", 0, process_request=redirect_302, logger=_TEST_SERVER_LOGGER) as s_src:
                src_port = s_src.sockets[0].getsockname()[1]
                provider = elevenlabs_ws.ElevenLabsWSProvider(
                    EL_KEY_1, EL_VOICE, base_url=f"ws://127.0.0.1:{src_port}"
                )
                with pytest.raises(elevenlabs_ws.ElevenLabsError):
                    async for _ in provider.synthesize_stream("Тест редиректа"):
                        pass
        assert trapped_headers == [], f"xi-api-key leaked across HTTP 302 WS redirect: {trapped_headers!r}"

    asyncio.run(run())


def test_s12_defect_pipeline_barge_in_must_close_tts_stream_before_return(monkeypatch):
    """Defect P2 (app/pipeline.py:190,198,201): missing aclosing() defers WS close past Pipeline.run() exit."""

    async def run():
        ws_closed = asyncio.Event()

        async def srv(ws):
            try:
                for _ in range(3):
                    await ws.recv()
                await ws.send(msgpack.packb({"event": "audio", "audio": b"\x10" * 1920}))
                await ws.wait_closed()
            finally:
                ws_closed.set()

        async with serve(srv, "127.0.0.1", 0, logger=_TEST_SERVER_LOGGER) as s:
            monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
            core = Mock()
            core.write_pcm.return_value = False  # Simulate barge-in / stale epoch
            fa = fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE)
            p = Pipeline(core, Mock(), fa, Mock(), Mock(search=AsyncMock(return_value=[]), add=AsyncMock()),
                         fast_path=lambda t, c: "Привет.")
            with pytest.raises(asyncio.CancelledError):
                await p.run("barge1", 1, text="Привет.", voice=f"fish:{FISH_VOICE}", speak_only=True)
            assert ws_closed.is_set(), "Upstream Fish Audio WS was still open when Pipeline.run() exited"

    asyncio.run(run())


def test_s12_defect_fish_ws_503_error_must_not_mention_catalog(monkeypatch):
    """Defect P2 (app/providers/fish_audio.py:29,137): /v1/tts/live HTTP 503 reports 'Каталог'."""

    async def run():
        def err_503(_conn, _req):
            return Response(503, "Service Unavailable", Headers(), b"upstream unavailable")

        async with serve(lambda ws: None, "127.0.0.1", 0, process_request=err_503, logger=_TEST_SERVER_LOGGER) as s:
            monkeypatch.setattr(fish_audio, "LIVE", f"ws://127.0.0.1:{s.sockets[0].getsockname()[1]}/v1/tts/live")
            with pytest.raises(fish_audio.FishError) as exc_info:
                async for _ in fish_audio.FishAudio(FISH_KEY_1, FISH_VOICE).synthesize_stream("Тест"):
                    pass
            assert "Каталог" not in str(exc_info.value), f"Wrong subsystem message for live TTS: {exc_info.value!r}"

    asyncio.run(run())

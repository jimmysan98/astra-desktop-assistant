"""Tests for app/providers/elevenlabs_ws.py using local loopback WebSocket servers.

Zero external network calls, zero paid API calls, zero real API keys.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import aclosing, asynccontextmanager
import json
import logging
import struct
import time
from typing import Any, Callable, Awaitable
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.asyncio.server import ServerConnection, serve as ws_serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from app.contracts import PcmChunk
from app.providers.elevenlabs_ws import (
    DEFAULT_MODEL_ID,
    MAX_WRITE_PCM_BYTES,
    SAMPLE_RATE_HZ,
    ElevenLabsAuthError,
    ElevenLabsConnectionError,
    ElevenLabsError,
    ElevenLabsProtocolError,
    ElevenLabsTimeoutError,
    ElevenLabsWSProvider,
)


FAKE_API_KEY = "test-fake-key-do-not-log-99182736"
FAKE_VOICE_ID = "voiceTest0123456789"


def _make_pcm(num_samples: int, value: int = 1234) -> bytes:
    return struct.pack(f"<{num_samples}h", *([value] * num_samples))


_TEST_SERVER_LOGGER = logging.getLogger("tests.neon.ws_server")
_TEST_SERVER_LOGGER.propagate = False
_TEST_SERVER_LOGGER.setLevel(logging.CRITICAL + 1)
_TEST_SERVER_LOGGER.addHandler(logging.NullHandler())


@asynccontextmanager
async def _local_ws_server(
    handler: Callable[[ServerConnection], Awaitable[None]],
    *,
    process_request: Any = None,
):
    server = await ws_serve(
        handler,
        "127.0.0.1",
        0,
        process_request=process_request,
        logger=_TEST_SERVER_LOGGER,
    )
    try:
        sock = next(iter(server.sockets))
        port = sock.getsockname()[1]
        yield f"ws://127.0.0.1:{port}"
    finally:
        server.close()
        await server.wait_closed()


def test_constructor_validation_and_secret_redaction() -> None:
    provider = ElevenLabsWSProvider(api_key=FAKE_API_KEY, voice_id=FAKE_VOICE_ID)
    assert provider.voice_id == FAKE_VOICE_ID
    assert provider.model_id == DEFAULT_MODEL_ID
    assert FAKE_API_KEY not in repr(provider)

    with pytest.raises(ValueError):
        ElevenLabsWSProvider(api_key="", voice_id=FAKE_VOICE_ID)
    with pytest.raises(ValueError):
        ElevenLabsWSProvider(api_key="bad\r\nkey", voice_id=FAKE_VOICE_ID)
    # Silero / Edge names must never be accepted as ElevenLabs voice_id
    for bad_voice in ("", "xenia", "aidar", "kseniya", "ru-RU-SvetlanaNeural", "../evil"):
        with pytest.raises(ValueError):
            ElevenLabsWSProvider(api_key=FAKE_API_KEY, voice_id=bad_voice)
    # Plaintext ws:// to non-loopback is rejected
    with pytest.raises(ValueError):
        ElevenLabsWSProvider(
            api_key=FAKE_API_KEY,
            voice_id=FAKE_VOICE_ID,
            base_url="ws://api.elevenlabs.io",
        )


def test_cloud_opt_in_blocks_external_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ASTRA_ALLOW_CLOUD", raising=False)
    provider = ElevenLabsWSProvider(api_key=FAKE_API_KEY, voice_id=FAKE_VOICE_ID)

    async def _run() -> None:
        async with aclosing(provider.synthesize_stream("Привет", "neutral", "xenia")) as stream:
            with pytest.raises(ElevenLabsError, match="ASTRA_ALLOW_CLOUD"):
                await anext(stream)

    asyncio.run(_run())


def test_empty_text_is_noop_and_text_limit_enforced() -> None:
    async def _run() -> None:
        connections = 0

        async def _handler(ws: ServerConnection) -> None:
            nonlocal connections
            connections += 1
            await ws.close()

        async with _local_ws_server(_handler) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                max_text_chars=32,
            )
            chunks = []
            async with aclosing(provider.synthesize_stream("   ", "neutral", "xenia")) as stream:
                async for c in stream:
                    chunks.append(c)
            assert chunks == []
            assert connections == 0

            with pytest.raises(ValueError, match="max_text_chars"):
                async with aclosing(provider.synthesize_stream("а" * 40, "neutral", "xenia")) as stream:
                    async for _ in stream:
                        pass

    asyncio.run(_run())


def test_happy_path_protocol_pcm_24000_and_voice_id_isolation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify Flash v2.5 RU WS handshake, headers, BOS/text/EOS frames, PCM stitching, and no key leak."""
    caplog.set_level(logging.DEBUG)

    async def _run() -> None:
        captured: dict[str, Any] = {"messages": [], "headers": {}, "path": ""}
        expected_pcm = _make_pcm(2400, 777) + _make_pcm(1200, -555)
        # Deliberately split across an odd byte boundary to verify PCM alignment handling.
        part1 = expected_pcm[:1001]
        part2 = expected_pcm[1001:]

        async def _handler(ws: ServerConnection) -> None:
            captured["path"] = ws.request.path
            captured["headers"] = dict(ws.request.headers)
            async for raw in ws:
                msg = json.loads(raw)
                captured["messages"].append(msg)
                if msg.get("text") == "":
                    await ws.send(json.dumps({
                        "audio": base64.b64encode(part1).decode("ascii"),
                        "isFinal": False,
                    }))
                    await ws.send(json.dumps({
                        "audio": base64.b64encode(part2).decode("ascii"),
                        "isFinal": True,
                    }))
                    break

        async with _local_ws_server(_handler) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                emit_chunk_bytes=1920,
            )
            received: list[PcmChunk] = []
            # Pass Silero speaker name 'xenia' as `voice` to prove it is NOT used as voice_id.
            async with aclosing(provider.synthesize_stream("Привет, +18%!", "happy", "xenia")) as stream:
                async for chunk in stream:
                    assert isinstance(chunk, PcmChunk)
                    assert chunk.sample_rate == SAMPLE_RATE_HZ
                    assert len(chunk.pcm) % 2 == 0
                    assert 0 < len(chunk.pcm) <= MAX_WRITE_PCM_BYTES
                    received.append(chunk)

        parsed = urlsplit(captured["path"])
        assert parsed.path == f"/v1/text-to-speech/{FAKE_VOICE_ID}/stream-input"
        assert "xenia" not in captured["path"]
        assert FAKE_API_KEY not in captured["path"]

        qs = parse_qs(parsed.query)
        assert qs["model_id"] == ["eleven_flash_v2_5"]
        assert qs["output_format"] == ["pcm_24000"]
        assert qs["language_code"] == ["ru"]
        assert captured["headers"].get("xi-api-key") == FAKE_API_KEY

        # BOS -> text -> EOS
        msgs = captured["messages"]
        assert len(msgs) >= 3
        assert msgs[0]["text"] == " "
        assert msgs[0]["voice_settings"]["speed"] == pytest.approx(1.05)
        assert "восемнадцать" in msgs[1]["text"]
        assert msgs[-1] == {"text": ""}

        assert b"".join(c.pcm for c in received) == expected_pcm

    asyncio.run(_run())
    assert FAKE_API_KEY not in caplog.text


def test_cancel_before_first_pcm_closes_ws_promptly() -> None:
    async def _run() -> None:
        server_connected = asyncio.Event()
        server_closed = asyncio.Event()

        async def _handler(ws: ServerConnection) -> None:
            server_connected.set()
            try:
                async for _ in ws:
                    pass
            finally:
                server_closed.set()

        async with _local_ws_server(_handler) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                first_audio_timeout_s=10.0,
                close_timeout_s=1.0,
            )

            async def _consume() -> None:
                async with aclosing(provider.synthesize_stream("Ждём ответ", "neutral", "")) as stream:
                    async for _ in stream:
                        pass

            task = asyncio.create_task(_consume())
            await asyncio.wait_for(server_connected.wait(), timeout=2.0)
            t0 = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            cancel_elapsed = time.monotonic() - t0
            assert cancel_elapsed < 1.5, f"Cancellation waited too long: {cancel_elapsed:.2f}s"
            await asyncio.wait_for(server_closed.wait(), timeout=2.0)

    asyncio.run(_run())


def test_cancel_after_first_pcm_closes_ws_without_retry() -> None:
    async def _run() -> None:
        connections = 0
        server_closed = asyncio.Event()
        chunk_pcm = _make_pcm(960, 500)

        async def _handler(ws: ServerConnection) -> None:
            nonlocal connections
            connections += 1
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("text") == "":
                        await ws.send(json.dumps({
                            "audio": base64.b64encode(chunk_pcm).decode("ascii"),
                            "isFinal": False,
                        }))
                        # Keep socket open until client cancels/closes mid-stream.
                        await ws.wait_closed()
                        break
            finally:
                server_closed.set()

        async with _local_ws_server(_handler) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                chunk_timeout_s=10.0,
                close_timeout_s=1.0,
            )

            got_first = asyncio.Event()

            async def _consume() -> list[PcmChunk]:
                out: list[PcmChunk] = []
                async with aclosing(provider.synthesize_stream("Первая фраза", "neutral", "")) as stream:
                    async for chunk in stream:
                        out.append(chunk)
                        got_first.set()
                return out

            task = asyncio.create_task(_consume())
            await asyncio.wait_for(got_first.wait(), timeout=2.0)
            t0 = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert time.monotonic() - t0 < 1.5
            await asyncio.wait_for(server_closed.wait(), timeout=2.0)
            assert connections == 1

    asyncio.run(_run())


def test_ws_disconnect_before_and_after_first_pcm_no_retry() -> None:
    async def _run() -> None:
        # Case A: abnormal drop before first PCM
        conn_before = 0

        async def _drop_before(ws: ServerConnection) -> None:
            nonlocal conn_before
            conn_before += 1
            await ws.recv()
            await ws.close(code=1011, reason="internal failure")

        async with _local_ws_server(_drop_before) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            with pytest.raises(ElevenLabsConnectionError):
                async with aclosing(provider.synthesize_stream("Тест разрыва", "neutral", "")) as stream:
                    async for _ in stream:
                        pass
            assert conn_before == 1

        # Case B: drop AFTER first PCM — must raise and NEVER reconnect/repeat
        conn_after = 0
        chunk_pcm = _make_pcm(960, 321)

        async def _drop_after(ws: ServerConnection) -> None:
            nonlocal conn_after
            conn_after += 1
            async for raw in ws:
                if json.loads(raw).get("text") == "":
                    await ws.send(json.dumps({
                        "audio": base64.b64encode(chunk_pcm).decode("ascii"),
                        "isFinal": False,
                    }))
                    await ws.close(code=1011, reason="mid-stream failure")
                    break

        async with _local_ws_server(_drop_after) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            chunks: list[PcmChunk] = []
            with pytest.raises(ElevenLabsConnectionError):
                async with aclosing(provider.synthesize_stream("Тест разрыва 2", "neutral", "")) as stream:
                    async for chunk in stream:
                        chunks.append(chunk)
            assert len(chunks) == 1
            assert chunks[0].pcm == chunk_pcm
            assert conn_after == 1

        # Case C: clean 1000 close without isFinal is still premature close error
        async def _close_without_final(ws: ServerConnection) -> None:
            async for raw in ws:
                if json.loads(raw).get("text") == "":
                    await ws.send(json.dumps({
                        "audio": base64.b64encode(chunk_pcm).decode("ascii"),
                        "isFinal": False,
                    }))
                    await ws.close(code=1000, reason="done without isFinal")
                    break

        async with _local_ws_server(_close_without_final) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            with pytest.raises(ElevenLabsConnectionError):
                async with aclosing(provider.synthesize_stream("Без финала", "neutral", "")) as stream:
                    async for _ in stream:
                        pass

    asyncio.run(_run())


@pytest.mark.parametrize(
    "bad_payload",
    [
        b"\x00\x01\x02\x03",  # binary frame
        "not-valid-json{",  # broken JSON
        json.dumps([1, 2, 3]),  # non-object JSON
        json.dumps({"audio": "!!!not-base64!!!", "isFinal": False}),  # invalid base64
        json.dumps({"audio": 12345, "isFinal": False}),  # wrong audio type
        json.dumps({"audio": base64.b64encode(b"\x01\x02\x03").decode("ascii"), "isFinal": True}),  # odd PCM byte
        json.dumps({"error": "max_active_conversations", "code": 1008, "message": "limit"}),  # error payload
        json.dumps({"isFinal": True}),  # isFinal with zero PCM
    ],
)
def test_invalid_frames_raise_protocol_error(bad_payload: str | bytes) -> None:
    async def _run() -> None:
        async def _handler(ws: ServerConnection) -> None:
            async for raw in ws:
                if json.loads(raw).get("text") == "":
                    await ws.send(bad_payload)
                    break

        async with _local_ws_server(_handler) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            with pytest.raises(ElevenLabsProtocolError):
                async with aclosing(provider.synthesize_stream("Проверка кадра", "neutral", "")) as stream:
                    async for _ in stream:
                        pass

    asyncio.run(_run())


def test_auth_errors_http_401_and_ws_frame_without_leaking_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    async def _run() -> None:
        # Case 1: HTTP 401 during WebSocket handshake
        def _reject_401(_conn: ServerConnection, _req: Any) -> Response:
            return Response(401, "Unauthorized", Headers(), b"Invalid API key")

        async def _noop(ws: ServerConnection) -> None:
            await ws.close()

        async with _local_ws_server(_noop, process_request=_reject_401) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            with pytest.raises(ElevenLabsAuthError) as exc_info:
                async with aclosing(provider.synthesize_stream("Тест ключа", "neutral", "")) as stream:
                    async for _ in stream:
                        pass
            assert FAKE_API_KEY not in str(exc_info.value)

        # Case 2: JSON auth error frame after handshake
        async def _auth_json_error(ws: ServerConnection) -> None:
            await ws.recv()
            await ws.send(json.dumps({
                "error": "invalid_api_key",
                "code": 401,
                "message": f"Invalid key {FAKE_API_KEY}",
            }))

        async with _local_ws_server(_auth_json_error) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            with pytest.raises(ElevenLabsAuthError) as exc_info2:
                async with aclosing(provider.synthesize_stream("Тест ключа 2", "neutral", "")) as stream:
                    async for _ in stream:
                        pass
            assert FAKE_API_KEY not in str(exc_info2.value)

        # Case 3: Close code 1008 Unauthorized
        async def _close_1008(ws: ServerConnection) -> None:
            await ws.recv()
            await ws.close(code=1008, reason="Unauthorized")

        async with _local_ws_server(_close_1008) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
            )
            with pytest.raises(ElevenLabsAuthError):
                async with aclosing(provider.synthesize_stream("Тест ключа 3", "neutral", "")) as stream:
                    async for _ in stream:
                        pass

    asyncio.run(_run())
    assert FAKE_API_KEY not in caplog.text


def test_first_audio_timeout_and_pcm_limit() -> None:
    async def _run() -> None:
        # First audio timeout
        server_closed = asyncio.Event()

        async def _silent(ws: ServerConnection) -> None:
            try:
                async for _ in ws:
                    pass
            finally:
                server_closed.set()

        async with _local_ws_server(_silent) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                first_audio_timeout_s=0.25,
                close_timeout_s=0.5,
            )
            t0 = time.monotonic()
            with pytest.raises(ElevenLabsTimeoutError):
                async with aclosing(provider.synthesize_stream("Тишина", "neutral", "")) as stream:
                    async for _ in stream:
                        pass
            assert time.monotonic() - t0 < 2.0
            await asyncio.wait_for(server_closed.wait(), timeout=2.0)

        # Exceeding max_total_pcm_bytes
        big_pcm = _make_pcm(2000, 100)  # 4000 bytes

        async def _oversized(ws: ServerConnection) -> None:
            async for raw in ws:
                if json.loads(raw).get("text") == "":
                    await ws.send(json.dumps({
                        "audio": base64.b64encode(big_pcm).decode("ascii"),
                        "isFinal": True,
                    }))
                    break

        async with _local_ws_server(_oversized) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                max_total_pcm_bytes=2000,
            )
            with pytest.raises(ElevenLabsProtocolError, match="max_total_pcm_bytes"):
                async with aclosing(provider.synthesize_stream("Много PCM", "neutral", "")) as stream:
                    async for _ in stream:
                        pass

    asyncio.run(_run())


def test_early_break_aclosing_and_midstream_chunk_timeout_no_retry() -> None:
    async def _run() -> None:
        chunk_pcm = _make_pcm(960, 444)

        # Case 1: caller breaks after first PCM inside aclosing() -> WS closes immediately
        server_closed = asyncio.Event()
        conns_break = 0

        async def _hold_open(ws: ServerConnection) -> None:
            nonlocal conns_break
            conns_break += 1
            try:
                async for raw in ws:
                    if json.loads(raw).get("text") == "":
                        await ws.send(json.dumps({
                            "audio": base64.b64encode(chunk_pcm).decode("ascii"),
                            "isFinal": False,
                        }))
                        await ws.wait_closed()
                        break
            finally:
                server_closed.set()

        async with _local_ws_server(_hold_open) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                chunk_timeout_s=10.0,
                close_timeout_s=1.0,
            )
            got = 0
            async with aclosing(provider.synthesize_stream("Ранний выход", "neutral", "")) as stream:
                async for chunk in stream:
                    got += len(chunk.pcm)
                    break
            assert got == len(chunk_pcm)
            await asyncio.wait_for(server_closed.wait(), timeout=2.0)
            assert conns_break == 1

        # Case 2: mid-stream chunk timeout after first PCM -> ElevenLabsTimeoutError, no retry
        conns_timeout = 0
        server_closed_2 = asyncio.Event()

        async def _stall_after_first(ws: ServerConnection) -> None:
            nonlocal conns_timeout
            conns_timeout += 1
            try:
                async for raw in ws:
                    if json.loads(raw).get("text") == "":
                        await ws.send(json.dumps({
                            "audio": base64.b64encode(chunk_pcm).decode("ascii"),
                            "isFinal": False,
                        }))
                        await ws.wait_closed()
                        break
            finally:
                server_closed_2.set()

        async with _local_ws_server(_stall_after_first) as base_url:
            provider = ElevenLabsWSProvider(
                api_key=FAKE_API_KEY,
                voice_id=FAKE_VOICE_ID,
                base_url=base_url,
                first_audio_timeout_s=2.0,
                chunk_timeout_s=0.25,
                close_timeout_s=0.5,
            )
            received = []
            with pytest.raises(ElevenLabsTimeoutError):
                async with aclosing(provider.synthesize_stream("Пауза в середине", "neutral", "")) as stream:
                    async for chunk in stream:
                        received.append(chunk)
            assert len(received) == 1
            assert conns_timeout == 1
            await asyncio.wait_for(server_closed_2.wait(), timeout=2.0)

    asyncio.run(_run())


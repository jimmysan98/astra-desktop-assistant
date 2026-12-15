"""Tests for app/cloud_session.py using fake streams and local loopback aiohttp/TCP servers.

Strictly zero external network access, zero real credentials, zero local LLM loads.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing, asynccontextmanager
import gc
import json
import logging
import os
from pathlib import Path
import socket
import sys
import time
from typing import Any

from aiohttp import web
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import cloud_ai  # noqa: E402
from app.cloud_ai import CloudAIError  # noqa: E402
from app.cloud_session import CloudSession, CloudSessionError, PROVIDERS  # noqa: E402


TEST_KEY = "fixture-secret-key-never-real-12345"
SECRET_BODY = "SENSITIVE_UPSTREAM_BODY_999"
SECRET_DIALOGUE = "СЕКРЕТНЫЙ_ТЕКСТ_ПОЛЬЗОВАТЕЛЯ_777"
ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}

_HOOK_INSTALLED = False


def _loopback_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        address = args[1]
        host = address[0] if isinstance(address, tuple) and address else address
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} to {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup for {host!r}")


if not _HOOK_INSTALLED:
    sys.addaudithook(_loopback_audit_hook)
    _HOOK_INSTALLED = True


def _sample_messages(text: str = "Привет, Астра") -> list[dict[str, str]]:
    return [
        {"role": "system", "content": "Отвечай кратко."},
        {"role": "user", "content": text},
    ]


async def _collect(aiter) -> list[str]:
    out: list[str] = []
    async with aclosing(aiter) as stream:
        async for chunk in stream:
            out.append(chunk)
    return out


def _sse_bytes(*events: Any) -> bytes:
    parts = []
    for item in events:
        payload = json.dumps(item, ensure_ascii=False).encode("utf-8") if isinstance(item, dict) else str(item).encode("utf-8")
        parts.append(b"data: " + payload + b"\r\n\r\n")
    return b"".join(parts)


@asynccontextmanager
async def _loopback_aiohttp_server(handler):
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


def test_loopback_audit_hook_blocks_external_hosts() -> None:
    with pytest.raises(AssertionError, match="Blocked non-loopback"):
        socket.getaddrinfo("example.com", 443)


def test_constructor_validation() -> None:
    with pytest.raises(ValueError):
        CloudSession(stream_fn="not-callable")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        CloudSession(first_delta_timeout_s=0)
    with pytest.raises(ValueError):
        CloudSession(delta_timeout_s=-1.0)
    with pytest.raises(ValueError):
        CloudSession(first_delta_timeout_s=float("nan"))
    with pytest.raises(ValueError):
        CloudSession(total_timeout_s=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        CloudSession(max_stats=0)
    with pytest.raises(ValueError):
        CloudSession(max_stats=True)  # type: ignore[arg-type]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_all_seven_providers_fake_stream(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    seen_calls: list[tuple[str, str, str, list[dict[str, str]]]] = []

    async def fake_stream(prov: str, model: str, key: str, messages: list[dict[str, str]]):
        seen_calls.append((prov, model, key, messages))
        # Mutate copy to verify caller list is isolated
        messages.append({"role": "user", "content": "mutated"})
        yield "Привет"
        yield ""
        yield " мир!"

    async def run() -> None:
        caller_msgs = _sample_messages()
        session = CloudSession(stream_fn=fake_stream)
        try:
            chunks = await _collect(
                session.stream(
                    turn_id=f"turn-{provider}",
                    thread_id="thread-1",
                    provider=provider,
                    model="models/gemini-2.5-flash" if provider == "gemini" else "test-model-v1",
                    key=TEST_KEY,
                    messages=caller_msgs,
                )
            )
            assert chunks == ["Привет", " мир!"]
            assert len(caller_msgs) == 2
            assert len(seen_calls) == 1
            assert seen_calls[0][0] == provider
            st = session.stats(f"turn-{provider}")
            assert set(st.keys()) == {"ttft_ms", "elapsed_ms", "chunks", "status", "cancel_ms"}
            assert st["status"] == "ok"
            assert st["chunks"] == 2
            assert st["cancel_ms"] is None
            assert 0.0 <= st["ttft_ms"] <= st["elapsed_ms"]
            assert session.active_turn_id is None
            assert session.active_thread_id is None
        finally:
            await session.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("provider", PROVIDERS)
def test_all_seven_providers_real_aiohttp_loopback(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    recorded_requests: list[dict[str, Any]] = []

    async def sse_handler(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        recorded_requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "headers": dict(request.headers),
                "body": body,
            }
        )
        resp = web.StreamResponse(
            status=200,
            headers={"Content-Type": "text/event-stream; charset=utf-8"},
        )
        await resp.prepare(request)
        if provider == "anthropic":
            payload = (
                _sse_bytes(
                    {"type": "message_start"},
                    {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "secret"}},
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Да"}},
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "!"}},
                    {"type": "message_stop"},
                )
            )
        elif provider == "gemini":
            payload = _sse_bytes(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"thought": True, "text": "internal"},
                                    {"text": "Да"},
                                    {"text": "!"},
                                ]
                            }
                        }
                    ]
                },
                {"candidates": [{"finishReason": "STOP"}]},
            )
        else:
            payload = _sse_bytes(
                {"choices": [{"index": 0, "delta": {"reasoning_content": "hidden"}}]},
                {"choices": [{"index": 0, "delta": {"content": "Да"}}]},
                {"choices": [{"index": 0, "delta": {"content": "!"}}]},
                "[DONE]",
            )
        await resp.write(payload)
        await resp.write_eof()
        return resp

    async def run() -> None:
        async with _loopback_aiohttp_server(sse_handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, provider, base_url)
            session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
            try:
                model = "models/gemini-2.5-flash" if provider == "gemini" else "model-v1"
                tokens = await _collect(
                    session.stream(
                        turn_id=f"lb-{provider}",
                        thread_id="chat-loopback",
                        provider=provider,
                        model=model,
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
                assert "".join(tokens) == "Да!"
                st = session.stats(f"lb-{provider}")
                assert st["status"] == "ok"
                assert st["chunks"] >= 1
                assert st["ttft_ms"] >= 0.0
                assert st["elapsed_ms"] >= st["ttft_ms"]
            finally:
                await session.aclose()

        assert len(recorded_requests) == 1
        req = recorded_requests[0]
        assert TEST_KEY not in req["path"]
        assert TEST_KEY not in json.dumps(req["query"])
        if provider == "gemini":
            assert req["headers"].get("x-goog-api-key") == TEST_KEY
            assert req["path"] == "/models/gemini-2.5-flash:streamGenerateContent"
            assert req["query"] == {"alt": "sse"}
        elif provider == "anthropic":
            assert req["headers"].get("x-api-key") == TEST_KEY
            assert req["headers"].get("anthropic-version") == "2023-06-01"
            assert req["path"] == "/messages"
        else:
            assert req["headers"].get("Authorization") == f"Bearer {TEST_KEY}"
            assert req["path"] == "/chat/completions"

    asyncio.run(run())


def test_offline_and_provider_none_block_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def should_never_run(*_args):
        nonlocal calls
        calls += 1
        yield "nope"

    async def run() -> None:
        session = CloudSession(stream_fn=should_never_run)
        try:
            monkeypatch.setenv("ASTRA_OFFLINE", "1")
            with pytest.raises(CloudAIError) as off_exc:
                await _collect(
                    session.stream(
                        turn_id="off-1",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
            assert off_exc.value.code == "offline"
            assert session.stats("off-1")["status"] == "offline"

            monkeypatch.setenv("ASTRA_OFFLINE", "0")
            with pytest.raises(CloudAIError) as none_exc:
                await _collect(
                    session.stream(
                        turn_id="none-1",
                        thread_id="t1",
                        provider="none",
                        model="",
                        key="",
                        messages=_sample_messages(),
                    )
                )
            assert none_exc.value.code == "disabled"
            assert session.stats("none-1")["status"] == "disabled"

            with pytest.raises(CloudAIError) as bad_prov:
                await _collect(
                    session.stream(
                        turn_id="bad-p",
                        thread_id="t1",
                        provider="invented_provider",
                        model="m",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
            assert bad_prov.value.code == "provider"
            assert session.stats("bad-p")["status"] == "error"
            assert calls == 0
        finally:
            await session.aclose()

    asyncio.run(run())


def test_offline_toggle_mid_stream_stops_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    closed = False

    async def two_tokens(*_args):
        nonlocal closed
        try:
            yield "первый"
            await asyncio.sleep(0.01)
            yield "второй"
        finally:
            closed = True

    async def run() -> None:
        session = CloudSession(stream_fn=two_tokens)
        got: list[str] = []
        try:
            with pytest.raises(CloudAIError) as exc:
                async with aclosing(
                    session.stream(
                        turn_id="mid-off",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                ) as s:
                    async for tok in s:
                        got.append(tok)
                        monkeypatch.setenv("ASTRA_OFFLINE", "1")
            assert exc.value.code == "offline"
            assert got == ["первый"]
            assert closed is True
            assert session.stats("mid-off")["status"] == "offline"
        finally:
            await session.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("http_status", "expected_code"),
    [(401, "auth"), (429, "rate_limit"), (503, "http")],
)
def test_http_errors_no_retry_no_secret_leak_and_next_turn_recovers(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    http_status: int,
    expected_code: str,
) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    caplog.set_level(logging.DEBUG, logger="astra")
    hits = 0

    async def handler(request: web.Request) -> web.StreamResponse:
        nonlocal hits
        hits += 1
        if hits == 1:
            return web.json_response(
                {"error": {"message": f"bad {SECRET_BODY} key={TEST_KEY}"}},
                status=http_status,
            )
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await resp.write(_sse_bytes({"choices": [{"index": 0, "delta": {"content": "Восстановлено"}}]}, "[DONE]"))
        await resp.write_eof()
        return resp

    async def run() -> None:
        async with _loopback_aiohttp_server(handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, "openai", base_url)
            session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
            try:
                with pytest.raises(CloudAIError) as exc:
                    await _collect(
                        session.stream(
                            turn_id=f"err-{http_status}",
                            thread_id="t1",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=_sample_messages(SECRET_DIALOGUE),
                        )
                    )
                assert exc.value.code == expected_code
                assert exc.value.status == http_status
                assert hits == 1  # No automatic retry or provider switching
                assert TEST_KEY not in str(exc.value)
                assert SECRET_BODY not in str(exc.value)
                assert SECRET_DIALOGUE not in str(exc.value)
                assert session.stats(f"err-{http_status}")["status"] == "error"

                # Error in Turn 1 must not break Turn 2
                ok = await _collect(
                    session.stream(
                        turn_id=f"ok-after-{http_status}",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
                assert ok == ["Восстановлено"]
                assert hits == 2
                assert session.stats(f"ok-after-{http_status}")["status"] == "ok"
            finally:
                await session.aclose()

    asyncio.run(run())
    logged = caplog.text
    assert TEST_KEY not in logged
    assert SECRET_BODY not in logged
    assert SECRET_DIALOGUE not in logged


def test_drop_after_first_token_loopback_no_retry_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    attempts = 0

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal attempts
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.split(": ", 1) for line in head.decode("ascii").splitlines()[1:] if ": " in line)
            await reader.readexactly(int(headers["Content-Length"]))
            attempts += 1
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            if attempts == 1:
                writer.write(_sse_bytes({"choices": [{"index": 0, "delta": {"content": "Начало"}}]}))
                await writer.drain()
                # Abrupt EOF without [DONE]
            else:
                writer.write(_sse_bytes({"choices": [{"index": 0, "delta": {"content": "Ок"}}]}, "[DONE]"))
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def run() -> None:
        server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            monkeypatch.setitem(cloud_ai._BASE, "openai", f"http://127.0.0.1:{port}")
            session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
            try:
                got: list[str] = []
                with pytest.raises(CloudAIError) as exc:
                    async with aclosing(
                        session.stream(
                            turn_id="drop-1",
                            thread_id="chat-1",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=_sample_messages(),
                        )
                    ) as s:
                        async for tok in s:
                            got.append(tok)
                assert got == ["Начало"]
                assert exc.value.code == "incomplete"
                assert attempts == 1
                st = session.stats("drop-1")
                assert st["status"] == "error"
                assert st["chunks"] == 1
                assert st["ttft_ms"] is not None

                got2 = await _collect(
                    session.stream(
                        turn_id="drop-2",
                        thread_id="chat-1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
                assert got2 == ["Ок"]
                assert attempts == 2
            finally:
                await session.aclose()

    asyncio.run(run())


def test_hang_before_first_token_and_after_first_token_timeouts_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    mode = "hang_before_first"
    client_disconnected = asyncio.Event()

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.split(": ", 1) for line in head.decode("ascii").splitlines()[1:] if ": " in line)
            await reader.readexactly(int(headers["Content-Length"]))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            if mode == "hang_after_first":
                writer.write(_sse_bytes({"choices": [{"index": 0, "delta": {"content": "Первый"}}]}))
            await writer.drain()
            await reader.read(1024)
        finally:
            writer.close()
            client_disconnected.set()

    async def run() -> None:
        nonlocal mode
        server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            monkeypatch.setitem(cloud_ai._BASE, "openai", f"http://127.0.0.1:{port}")
            session = CloudSession(
                stream_fn=cloud_ai.stream,
                first_delta_timeout_s=0.08,
                delta_timeout_s=0.10,
            )
            try:
                # 1. Hang before first delta
                t0 = time.perf_counter()
                with pytest.raises(CloudAIError) as exc1:
                    await _collect(
                        session.stream(
                            turn_id="hang-ttft",
                            thread_id="t1",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=_sample_messages(),
                        )
                    )
                dt1 = time.perf_counter() - t0
                assert exc1.value.code == "timeout"
                assert dt1 < 0.6
                await asyncio.wait_for(client_disconnected.wait(), 1.0)
                st1 = session.stats("hang-ttft")
                assert st1["status"] == "timeout"
                assert st1["ttft_ms"] is None
                assert st1["chunks"] == 0

                # 2. Hang after first delta
                mode = "hang_after_first"
                client_disconnected.clear()
                session2 = CloudSession(
                    stream_fn=cloud_ai.stream,
                    first_delta_timeout_s=1.0,
                    delta_timeout_s=0.08,
                )
                try:
                    got: list[str] = []
                    with pytest.raises(CloudAIError) as exc2:
                        async with aclosing(
                            session2.stream(
                                turn_id="hang-delta",
                                thread_id="t1",
                                provider="openai",
                                model="gpt-4.1",
                                key=TEST_KEY,
                                messages=_sample_messages(),
                            )
                        ) as s:
                            async for tok in s:
                                got.append(tok)
                    assert got == ["Первый"]
                    assert exc2.value.code == "timeout"
                    await asyncio.wait_for(client_disconnected.wait(), 1.0)
                    st2 = session2.stats("hang-delta")
                    assert st2["status"] == "timeout"
                    assert st2["ttft_ms"] is not None
                    assert st2["chunks"] == 1
                finally:
                    await session2.aclose()
            finally:
                await session.aclose()

    asyncio.run(run())


def test_empty_keepalives_do_not_bypass_first_delta_timeout_and_slow_consumer_does_not_timeout() -> None:
    async def keepalive_then_hang(*_args):
        for _ in range(10):
            yield ""
            await asyncio.sleep(0.02)

    async def fast_producer(*_args):
        yield "раз"
        yield "два"
        yield "три"

    async def run() -> None:
        s1 = CloudSession(stream_fn=keepalive_then_hang, first_delta_timeout_s=0.06, delta_timeout_s=0.5)
        try:
            with pytest.raises(CloudAIError) as exc:
                await _collect(
                    s1.stream(
                        turn_id="ka",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
            assert exc.value.code == "timeout"
        finally:
            await s1.aclose()

        # Consumer sleeps 0.08s > delta_timeout_s=0.04s; upstream is fast -> must NOT falsely timeout
        s2 = CloudSession(stream_fn=fast_producer, first_delta_timeout_s=0.5, delta_timeout_s=0.04)
        try:
            got: list[str] = []
            async with aclosing(
                s2.stream(
                    turn_id="slow-cons",
                    thread_id="t1",
                    provider="openai",
                    model="gpt-4.1",
                    key=TEST_KEY,
                    messages=_sample_messages(),
                )
            ) as strm:
                async for tok in strm:
                    got.append(tok)
                    await asyncio.sleep(0.08)
            assert got == ["раз", "два", "три"]
            assert s2.stats("slow-cons")["status"] == "ok"
        finally:
            await s2.aclose()

    asyncio.run(run())


def test_cancel_while_waiting_loopback_closes_socket_and_records_cancel_ms(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    server_started = asyncio.Event()
    server_closed = asyncio.Event()

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.split(": ", 1) for line in head.decode("ascii").splitlines()[1:] if ": " in line)
            await reader.readexactly(int(headers["Content-Length"]))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            writer.write(_sse_bytes({"choices": [{"index": 0, "delta": {"content": "Часть"}}]}))
            await writer.drain()
            server_started.set()
            await reader.read(1024)
        finally:
            writer.close()
            server_closed.set()

    async def run() -> None:
        server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            monkeypatch.setitem(cloud_ai._BASE, "openai", f"http://127.0.0.1:{port}")
            session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
            try:
                got: list[str] = []
                got_first = asyncio.Event()

                async def consume() -> None:
                    async with aclosing(
                        session.stream(
                            turn_id="cancel-wait",
                            thread_id="t1",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=_sample_messages(),
                        )
                    ) as s:
                        async for tok in s:
                            got.append(tok)
                            got_first.set()

                task = asyncio.create_task(consume())
                await asyncio.wait_for(server_started.wait(), 2.0)
                await asyncio.wait_for(got_first.wait(), 2.0)

                cancelled = await session.cancel("cancel-wait")
                assert cancelled is True
                await asyncio.wait_for(server_closed.wait(), 1.0)
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 1.0)

                assert got == ["Часть"]
                st = session.stats("cancel-wait")
                assert st["status"] == "cancelled"
                assert st["chunks"] == 1
                assert st["cancel_ms"] is not None and st["cancel_ms"] >= 0.0
                # Idempotent repeat cancel returns False
                assert await session.cancel("cancel-wait") is False
            finally:
                await session.aclose()

    asyncio.run(run())


def test_early_consumer_aclosing_closes_loopback_http_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    server_closed = asyncio.Event()

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.split(": ", 1) for line in head.decode("ascii").splitlines()[1:] if ": " in line)
            await reader.readexactly(int(headers["Content-Length"]))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            writer.write(_sse_bytes({"choices": [{"index": 0, "delta": {"content": "Стоп"}}]}))
            await writer.drain()
            await reader.read(1024)
        finally:
            writer.close()
            server_closed.set()

    async def run() -> None:
        server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            monkeypatch.setitem(cloud_ai._BASE, "openai", f"http://127.0.0.1:{port}")
            session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
            try:
                async with aclosing(
                    session.stream(
                        turn_id="early-1",
                        thread_id="chat-1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                ) as s:
                    first = await anext(s)
                    assert first == "Стоп"
                await asyncio.wait_for(server_closed.wait(), 1.0)
                st = session.stats("early-1")
                assert st["status"] == "cancelled"
                assert st["chunks"] == 1
                assert st["cancel_ms"] is not None
                assert session.active_turn_id is None
            finally:
                await session.aclose()

    asyncio.run(run())


def test_switch_thread_and_provider_closes_old_http_before_opening_new() -> None:
    timeline: list[str] = []
    first_ready = asyncio.Event()

    async def fake_stream(provider: str, model: str, key: str, messages: list[dict[str, str]]):
        timeline.append(f"open:{provider}:{messages[-1]['content']}")
        try:
            if provider == "openai":
                yield "старый-"
                first_ready.set()
                await asyncio.sleep(10)
            else:
                yield "новый-"
                yield "ответ"
        finally:
            await asyncio.sleep(0.01)
            timeline.append(f"close:{provider}:{messages[-1]['content']}")

    async def run() -> None:
        session = CloudSession(stream_fn=fake_stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
        try:
            old_tokens: list[str] = []

            async def run_old() -> None:
                async with aclosing(
                    session.stream(
                        turn_id="t-old",
                        thread_id="chat-A",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages("вопрос А"),
                    )
                ) as s:
                    async for tok in s:
                        old_tokens.append(tok)

            t_old = asyncio.create_task(run_old())
            await asyncio.wait_for(first_ready.wait(), 1.0)
            assert session.active_thread_id == "chat-A"

            new_tokens = await _collect(
                session.stream(
                    turn_id="t-new",
                    thread_id="chat-B",
                    provider="anthropic",
                    model="claude-opus-5-5",
                    key=TEST_KEY,
                    messages=_sample_messages("вопрос Б"),
                )
            )
            assert new_tokens == ["новый-", "ответ"]
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(t_old, 1.0)

            assert old_tokens == ["старый-"]
            assert timeline == [
                "open:openai:вопрос А",
                "close:openai:вопрос А",
                "open:anthropic:вопрос Б",
                "close:anthropic:вопрос Б",
            ]
            assert session.stats("t-old")["status"] == "cancelled"
            assert session.stats("t-new")["status"] == "ok"
            assert session.active_thread_id is None
        finally:
            await session.aclose()

    asyncio.run(run())


def test_rapid_a_to_b_to_c_and_stale_cancel_a() -> None:
    events: list[str] = []
    a_entered = asyncio.Event()
    allow_a_close = asyncio.Event()

    async def fake_stream(provider: str, model: str, key: str, messages: list[dict[str, str]]):
        tag = messages[-1]["content"]
        events.append(f"open:{tag}")
        try:
            if tag == "A":
                yield "tok-A"
                a_entered.set()
                await asyncio.sleep(10)
            elif tag == "B":
                yield "tok-B"
            else:
                yield "tok-C1"
                yield "tok-C2"
        finally:
            if tag == "A":
                await allow_a_close.wait()
            events.append(f"close:{tag}")

    async def run() -> None:
        session = CloudSession(stream_fn=fake_stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
        try:
            task_a = asyncio.create_task(
                _collect(
                    session.stream(
                        turn_id="A",
                        thread_id="chat-1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages("A"),
                    )
                )
            )
            await asyncio.wait_for(a_entered.wait(), 1.0)

            task_b = asyncio.create_task(
                _collect(
                    session.stream(
                        turn_id="B",
                        thread_id="chat-1",
                        provider="deepseek",
                        model="deepseek-chat",
                        key=TEST_KEY,
                        messages=_sample_messages("B"),
                    )
                )
            )
            await asyncio.sleep(0)

            # C arrives before A has even finished closing!
            c_started = asyncio.Event()

            async def run_c() -> list[str]:
                c_started.set()
                return await _collect(
                    session.stream(
                        turn_id="C",
                        thread_id="chat-1",
                        provider="qwen",
                        model="qwen3.8-max",
                        key=TEST_KEY,
                        messages=_sample_messages("C"),
                    )
                )

            task_c = asyncio.create_task(run_c())
            await asyncio.wait_for(c_started.wait(), 1.0)
            await asyncio.sleep(0.01)

            # Stale cancel(A) while B->C transition is running must be a no-op and NOT break C
            assert await session.cancel("A") is False
            allow_a_close.set()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task_a, 1.0)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task_b, 1.0)
            c_result = await asyncio.wait_for(task_c, 1.0)
            assert c_result == ["tok-C1", "tok-C2"]

            # B must NEVER have opened an upstream stream!
            assert events == ["open:A", "close:A", "open:C", "close:C"]
            assert session.stats("A")["status"] == "cancelled"
            assert session.stats("B")["status"] == "cancelled"
            assert session.stats("C")["status"] == "ok"

            # Another stale cancel(A) after C completed
            assert await session.cancel("A") is False
        finally:
            await session.aclose()

    asyncio.run(run())


def test_double_aclose_and_use_after_aclose_and_no_task_leaks() -> None:
    stream_closed = asyncio.Event()
    stream_started = asyncio.Event()

    async def slow_stream(*_args):
        try:
            yield "начало"
            stream_started.set()
            await asyncio.sleep(10)
        finally:
            stream_closed.set()

    async def run() -> None:
        baseline_tasks = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
        session = CloudSession(stream_fn=slow_stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)

        task = asyncio.create_task(
            _collect(
                session.stream(
                    turn_id="active-at-close",
                    thread_id="t1",
                    provider="openai",
                    model="gpt-4.1",
                    key=TEST_KEY,
                    messages=_sample_messages(),
                )
            )
        )
        await asyncio.wait_for(stream_started.wait(), 1.0)

        await session.aclose()
        await session.aclose()  # Double aclose must be idempotent
        assert stream_closed.is_set()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1.0)

        with pytest.raises(CloudSessionError) as closed_exc:
            await _collect(
                session.stream(
                    turn_id="after-close",
                    thread_id="t1",
                    provider="openai",
                    model="gpt-4.1",
                    key=TEST_KEY,
                    messages=_sample_messages(),
                )
            )
        assert closed_exc.value.code == "closed"

        await asyncio.sleep(0)
        remaining = {t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()}
        assert remaining == baseline_tasks

    asyncio.run(run())


def test_bounded_64_stats_eviction_and_secret_scrubbing(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="astra")

    async def fake_stream(provider: str, model: str, key: str, messages: list[dict[str, str]]):
        if messages[-1]["content"] == "boom":
            raise RuntimeError(f"secret body={SECRET_BODY} url=https://x/?key={TEST_KEY}")
        yield "ответ"

    session = CloudSession(stream_fn=fake_stream)

    async def run_turns() -> None:
        for i in range(75):
            tid = f"turn-{i:03d}"
            res = await _collect(
                session.stream(
                    turn_id=tid,
                    thread_id="thread-stats",
                    provider="openai",
                    model="gpt-4.1",
                    key=TEST_KEY,
                    messages=_sample_messages(SECRET_DIALOGUE),
                )
            )
            assert res == ["ответ"]

        # Turn 75 raises raw RuntimeError containing secrets
        with pytest.raises(CloudAIError) as err:
            await _collect(
                session.stream(
                    turn_id="turn-err",
                    thread_id="thread-stats",
                    provider="openai",
                    model="gpt-4.1",
                    key=TEST_KEY,
                    messages=_sample_messages("boom"),
                )
            )
        assert err.value.code == "stream_error"
        assert TEST_KEY not in str(err.value)
        assert SECRET_BODY not in str(err.value)
        assert err.value.__cause__ is None and err.value.__context__ is None

        # Only last 64 turns retained (turn-012..turn-074 + turn-err)
        assert len(session._stats) == 64
        for evicted_idx in range(12):
            assert session.stats(f"turn-{evicted_idx:03d}") == {}
        for kept_idx in range(12, 75):
            st = session.stats(f"turn-{kept_idx:03d}")
            assert st["status"] == "ok"
            assert st["chunks"] == 1
        assert session.stats("turn-err")["status"] == "error"
        await session.aclose()

    # Also verify CloudSession constructed outside loop works cleanly on asyncio.run
    asyncio.run(run_turns())

    all_metrics = json.dumps({k: session.stats(k) for k in list(session._stats)}, ensure_ascii=False)
    assert TEST_KEY not in all_metrics
    assert SECRET_DIALOGUE not in all_metrics
    assert SECRET_BODY not in all_metrics
    assert TEST_KEY not in caplog.text
    assert SECRET_DIALOGUE not in caplog.text
    assert SECRET_BODY not in caplog.text


def test_reusable_across_sequential_event_loops() -> None:
    async def ok_stream(*_args):
        yield "ok"

    session = CloudSession(stream_fn=ok_stream)

    async def one(tid: str) -> list[str]:
        return await _collect(
            session.stream(
                turn_id=tid,
                thread_id="t1",
                provider="openai",
                model="gpt-4.1",
                key=TEST_KEY,
                messages=_sample_messages(),
            )
        )

    assert asyncio.run(one("loop-1")) == ["ok"]
    assert asyncio.run(one("loop-2")) == ["ok"]
    asyncio.run(session.aclose())


def test_swallowed_cancelled_error_in_fake_stream_still_closes() -> None:
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def naughty_stream(*_args):
        try:
            entered.set()
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            yield "should-never-reach-consumer"
        finally:
            closed.set()

    async def run() -> None:
        session = CloudSession(stream_fn=naughty_stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
        try:
            task = asyncio.create_task(
                _collect(
                    session.stream(
                        turn_id="naughty",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                )
            )
            await asyncio.wait_for(entered.wait(), 1.0)
            assert await session.cancel("naughty") is True
            await asyncio.wait_for(closed.wait(), 1.0)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1.0)
            st = session.stats("naughty")
            assert st["chunks"] == 0
            assert st["status"] == "cancelled"
        finally:
            await session.aclose()

    asyncio.run(run())


def test_cancel_pending_turn_before_it_opens_stream() -> None:
    a_entered = asyncio.Event()
    allow_a_close = asyncio.Event()
    opened: list[str] = []

    async def fake_stream(provider: str, model: str, key: str, messages: list[dict[str, str]]):
        tag = messages[-1]["content"]
        opened.append(tag)
        try:
            if tag == "A":
                yield "A1"
                a_entered.set()
                await asyncio.sleep(10)
            else:
                yield "B1"
        finally:
            if tag == "A":
                await allow_a_close.wait()

    async def run() -> None:
        session = CloudSession(stream_fn=fake_stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
        try:
            task_a = asyncio.create_task(
                _collect(
                    session.stream(
                        turn_id="A",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages("A"),
                    )
                )
            )
            await asyncio.wait_for(a_entered.wait(), 1.0)

            task_b = asyncio.create_task(
                _collect(
                    session.stream(
                        turn_id="B",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages("B"),
                    )
                )
            )
            await asyncio.sleep(0)

            # Cancel B while B is waiting in transition lock for A to finish closing
            assert await session.cancel("B") is True
            allow_a_close.set()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task_a, 1.0)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task_b, 1.0)

            assert opened == ["A"]
            assert session.stats("B")["status"] == "cancelled"
            assert session.stats("B")["cancel_ms"] is not None
        finally:
            await session.aclose()

    asyncio.run(run())


def test_cancel_completed_turn_is_noop_and_offline_preempts_active() -> None:
    a_entered = asyncio.Event()
    a_closed = asyncio.Event()

    async def fake_stream(provider: str, model: str, key: str, messages: list[dict[str, str]]):
        if messages[-1]["content"] == "quick":
            yield "ok"
            return
        try:
            yield "hold"
            a_entered.set()
            await asyncio.sleep(10)
        finally:
            a_closed.set()

    async def run() -> None:
        session = CloudSession(stream_fn=fake_stream)
        try:
            assert await _collect(
                session.stream(
                    turn_id="done-turn",
                    thread_id="t1",
                    provider="openai",
                    model="gpt-4.1",
                    key=TEST_KEY,
                    messages=_sample_messages("quick"),
                )
            ) == ["ok"]
            assert await session.cancel("done-turn") is False
            assert session.stats("done-turn")["status"] == "ok"

            task_a = asyncio.create_task(
                _collect(
                    session.stream(
                        turn_id="active-a",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages("hold"),
                    )
                )
            )
            await asyncio.wait_for(a_entered.wait(), 1.0)

            # Switching to provider="none" must still close active-a before rejecting
            with pytest.raises(CloudAIError) as exc:
                await _collect(
                    session.stream(
                        turn_id="turn-none",
                        thread_id="t1",
                        provider="none",
                        model="",
                        key="",
                        messages=_sample_messages("x"),
                    )
                )
            assert exc.value.code == "disabled"
            assert a_closed.is_set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task_a, 1.0)
            assert session.active_turn_id is None
        finally:
            await session.aclose()

    asyncio.run(run())


def test_direct_task_cancel_closes_loopback_socket_without_resource_warnings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    server_waiting = asyncio.Event()
    server_closed = asyncio.Event()

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.split(": ", 1) for line in head.decode("ascii").splitlines()[1:] if ": " in line)
            await reader.readexactly(int(headers["Content-Length"]))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            await writer.drain()
            server_waiting.set()
            await reader.read(1024)
        finally:
            writer.close()
            server_closed.set()

    async def run() -> None:
        server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            monkeypatch.setitem(cloud_ai._BASE, "openai", f"http://127.0.0.1:{port}")
            session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
            try:
                task = asyncio.create_task(
                    _collect(
                        session.stream(
                            turn_id="task-cancel-lb",
                            thread_id="t1",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=_sample_messages(),
                        )
                    )
                )
                await asyncio.wait_for(server_waiting.wait(), 2.0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 1.0)
                await asyncio.wait_for(server_closed.wait(), 1.0)
                st = session.stats("task-cancel-lb")
                assert st["status"] == "cancelled"
                assert st["cancel_ms"] is not None
            finally:
                await session.aclose()
        gc.collect()

    asyncio.run(run())


def test_invalid_inputs_fail_closed_before_stream_fn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    calls = 0

    async def should_not_run(*_args):
        nonlocal calls
        calls += 1
        yield "nope"

    invalid_cases = [
        {"turn_id": "", "thread_id": "t1", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY, "messages": _sample_messages()},
        {"turn_id": "a\nb", "thread_id": "t1", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY, "messages": _sample_messages()},
        {"turn_id": "t1", "thread_id": "   ", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY, "messages": _sample_messages()},
        {"turn_id": "t2", "thread_id": "c1", "provider": "gemini", "model": "models/../../evil?x=1", "key": TEST_KEY, "messages": _sample_messages()},
        {"turn_id": "t3", "thread_id": "c1", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY + "\r\nX: 1", "messages": _sample_messages()},
        {"turn_id": "t4", "thread_id": "c1", "provider": "openai", "model": "gpt-4.1", "key": "", "messages": _sample_messages()},
        {"turn_id": "t5", "thread_id": "c1", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY, "messages": [{"role": "tool", "content": "x"}]},
        {"turn_id": "t6", "thread_id": "c1", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY, "messages": [{"role": "system", "content": "only"}]},
        {"turn_id": "t7", "thread_id": "c1", "provider": "openai", "model": "gpt-4.1", "key": TEST_KEY, "messages": [{"role": "user", "content": "я" * 100000}]},
    ]

    async def run() -> None:
        session = CloudSession(stream_fn=should_not_run)
        try:
            for case in invalid_cases:
                with pytest.raises(CloudAIError):
                    await _collect(session.stream(**case))
            assert calls == 0
        finally:
            await session.aclose()

    asyncio.run(run())


def test_total_timeout_caps_slow_trickle_stream() -> None:
    closed = asyncio.Event()

    async def trickle(*_args):
        try:
            for _ in range(20):
                yield "х"
                await asyncio.sleep(0.025)
        finally:
            closed.set()

    async def run() -> None:
        session = CloudSession(
            stream_fn=trickle,
            first_delta_timeout_s=0.5,
            delta_timeout_s=0.5,
            total_timeout_s=0.09,
        )
        try:
            got: list[str] = []
            with pytest.raises(CloudAIError) as exc:
                async with aclosing(
                    session.stream(
                        turn_id="total-cap",
                        thread_id="t1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(),
                    )
                ) as s:
                    async for tok in s:
                        got.append(tok)
            assert exc.value.code == "timeout"
            assert 1 <= len(got) < 20
            await asyncio.wait_for(closed.wait(), 1.0)
            st = session.stats("total-cap")
            assert st["status"] == "timeout"
            assert st["chunks"] == len(got)
        finally:
            await session.aclose()

    asyncio.run(run())


def test_minimal_async_iterator_without_aclose_and_pipeline_barge_in() -> None:
    from unittest.mock import AsyncMock, Mock
    from app.contracts import PcmChunk
    from app.pipeline import Pipeline

    class MinimalIter:
        def __init__(self):
            self.i = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            self.i += 1
            if self.i == 1:
                return "Привет!"
            await asyncio.sleep(10)
            return "Никогда"

    async def run() -> None:
        session = CloudSession(stream_fn=lambda *_: MinimalIter(), first_delta_timeout_s=2.0, delta_timeout_s=2.0)
        try:
            core = Mock()
            core.write_pcm.return_value = True
            core.capture_running.return_value = False
            memory = Mock(search=AsyncMock(return_value=[]), add=AsyncMock())

            class FakeLLM:
                def stream(self, text: str, mode: str, context: list[str]):
                    return session.stream(
                        turn_id="pipe-turn-1",
                        thread_id="pipe-chat",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=_sample_messages(text),
                    )

            tts_started = asyncio.Event()

            class FakeTTS:
                async def synthesize_stream(self, text: str, emotion: str, voice: str):
                    tts_started.set()
                    yield PcmChunk(b"\0\1" * 160, 16000)
                    await asyncio.sleep(10)

            pipe = Pipeline(core, None, FakeTTS(), FakeLLM(), memory)
            task = asyncio.create_task(pipe.run("pipe-turn-1", 1, text="Расскажи сказку"))
            await asyncio.wait_for(tts_started.wait(), 1.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1.0)

            st = session.stats("pipe-turn-1")
            assert st["status"] == "cancelled"
            assert st["chunks"] == 1
            assert st["cancel_ms"] is not None
            published = [json.loads(c.args[0]) for c in core.publish.call_args_list]
            assert published[-1]["type"] == "chat.done"
            assert published[-1]["cancelled"] is True
        finally:
            await session.aclose()

    asyncio.run(run())

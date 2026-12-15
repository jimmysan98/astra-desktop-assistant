"""Sprint 1.4 end-to-end runtime integration tests for CloudSession.

Exercises the full chain:
    Runtime -> Pipeline -> AssistantServices -> CloudSession -> cloud_ai

Safety & isolation invariants:
- Loopback-only sys.addaudithook scoped strictly to this module's execution.
- Isolated tmp_path for config.USER_CONFIG_FILE, voice_access.USER_CONFIG_FILE,
  desktop.json, DPAPI keys, and ASTRA_MEMORY_DB.
- Mocked portable_core._wasapi for in-memory PCM capture (no audio hardware).
- Synthetic local SSE server on 127.0.0.1 in a daemon thread (zero external network).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import gc
import json
import logging
import os
from pathlib import Path
import queue
import sys
import threading
import time
import types
from typing import Any
from urllib.parse import urlsplit

import psutil
import pytest
from websockets.asyncio.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (  # noqa: E402
    cloud_ai,
    desktop_api,
    live_stt,
    portable_core,
    voice_access,
)
from astra_assistant.app.assistant_services import DEFAULT, PROVIDERS  # noqa: E402
from astra_assistant.app.desktop_api import DesktopAPI  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402

_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]

TEST_KEY = "sk-fixture-s14-never-real-98765"
TEST_KEY_ALT = "sk-fixture-s14-alt-never-real-54321"
SECRET_BODY = "UPSTREAM_SECRET_BODY_DO_NOT_LEAK"
ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}

_HOOK_INSTALLED = False
_HOOK_ENABLED = False


def _loopback_only_audit(event: str, args: tuple[Any, ...]) -> None:
    if not _HOOK_ENABLED:
        return
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        addr = args[1]
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} -> {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _scoped_loopback_audit_hook():
    global _HOOK_INSTALLED, _HOOK_ENABLED
    if not _HOOK_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _HOOK_INSTALLED = True
    _HOOK_ENABLED = True
    try:
        yield
    finally:
        _HOOK_ENABLED = False


def _sse_event(payload: Any) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if isinstance(payload, dict) else str(payload).encode("utf-8")
    return b"data: " + raw + b"\r\n\r\n"


def _provider_events(provider: str, text: str, *, include_end: bool = True) -> list[bytes]:
    if provider == "anthropic":
        events = [
            b"event: message_start\r\n" + _sse_event({"type": "message_start"}),
            _sse_event({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hidden"}}),
            _sse_event({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}),
        ]
        if include_end:
            events.append(_sse_event({"type": "message_stop"}))
        return events
    if provider == "gemini":
        part = {"candidates": [{"content": {"parts": [{"thought": True, "text": "hidden"}, {"text": text}]}}]}
        events = [_sse_event(part)]
        if include_end:
            events.append(_sse_event({"candidates": [{"finishReason": "STOP"}]}))
        return events
    events = [
        _sse_event({"choices": [{"index": 0, "delta": {"reasoning_content": "hidden"}}]}),
        _sse_event({"choices": [{"index": 0, "delta": {"content": text}}]}),
    ]
    if include_end:
        events.append(_sse_event("[DONE]"))
    return events


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]


class LoopbackSSEServer:
    """Thread-isolated local TCP SSE server on 127.0.0.1 with fine-grained failure injection."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="LoopbackSSEServer", daemon=True)
        self.base_url = ""
        self.requests: list[RecordedRequest] = []
        self.active_connections = 0
        self.max_concurrent_connections = 0
        self.lock = threading.Lock()
        self.closed_events: list[threading.Event] = []
        self.request_seen = threading.Event()
        self.mode_fn = None  # Callable[[RecordedRequest, int], dict[str, Any]]

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(timeout=5.0), "LoopbackSSEServer failed to start"

    def close(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stop_on_loop)
        self._thread.join(timeout=5.0)

    def _stop_on_loop(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in asyncio.all_tasks(self._loop):
            if task is not asyncio.current_task(self._loop):
                task.cancel()
        if self._loop is not None:
            self._loop.stop()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        loop.run_until_complete(self._start_server())
        try:
            loop.run_forever()
        finally:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            if self._server is not None:
                self._server.close()
                loop.run_until_complete(self._server.wait_closed())
            loop.close()

    async def _start_server(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._ready.set()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        closed_ev = threading.Event()
        with self.lock:
            self.active_connections += 1
            if self.active_connections > self.max_concurrent_connections:
                self.max_concurrent_connections = self.active_connections
            self.closed_events.append(closed_ev)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("ascii").splitlines()
            method, path, _ = lines[0].split(" ", 2)
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ": " in line:
                    k, v = line.split(": ", 1)
                    headers[k] = v
            length = int(headers.get("Content-Length", "0"))
            raw_body = await reader.readexactly(length) if length else b""
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            req = RecordedRequest(method=method, path=path, headers=headers, body=body)
            with self.lock:
                self.requests.append(req)
                idx = len(self.requests)
            self.request_seen.set()

            spec = self.mode_fn(req, idx) if self.mode_fn is not None else {"kind": "ok", "provider": "openai", "text": "Привет!"}
            kind = spec.get("kind", "ok")

            if kind == "http_error":
                status = int(spec["status"])
                payload = json.dumps({"error": {"message": f"{SECRET_BODY} key={TEST_KEY}"}}).encode("utf-8")
                writer.write(
                    f"HTTP/1.1 {status} Error\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + payload
                )
                await writer.drain()
                return

            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            await writer.drain()

            if kind == "hang_before_first":
                await reader.read(1024)
                return

            if kind == "delay_then_hang_after_first":
                await asyncio.sleep(float(spec.get("first_delay_s", 0.0)))
                for chunk in _provider_events(spec.get("provider", "openai"), spec.get("text", "Привет"), include_end=False):
                    writer.write(chunk)
                await writer.drain()
                await reader.read(1024)
                return

            if kind == "two_chunks_delayed":
                provider = spec.get("provider", "openai")
                writer.write(_provider_events(provider, spec.get("first", "Привет!"), include_end=False)[-1])
                await writer.drain()
                await asyncio.sleep(float(spec.get("delay_s", 0.05)))
                for chunk in _provider_events(provider, spec.get("second", "Готово."), include_end=True)[1:]:
                    writer.write(chunk)
                await writer.drain()
                return

            if kind == "hang_after_first":
                for chunk in _provider_events(spec.get("provider", "openai"), spec.get("text", "Привет"), include_end=False):
                    writer.write(chunk)
                await writer.drain()
                await reader.read(1024)
                return

            if kind == "split_utf8_ok":
                raw = b"".join(_provider_events("openai", spec["text"], include_end=True))
                marker = spec["split_char"].encode("utf-8")
                pos = raw.index(marker) + int(spec.get("split_offset", 1))
                writer.write(raw[:pos])
                await writer.drain()
                await asyncio.sleep(0.015)
                writer.write(raw[pos:])
                await writer.drain()
                return

            if kind == "split_utf8_eof":
                raw = b"".join(_provider_events("openai", spec["text"], include_end=False))
                marker = spec["split_char"].encode("utf-8")
                pos = raw.index(marker) + 1
                writer.write(raw[:pos])
                await writer.drain()
                return

            if kind == "eof_no_done":
                for chunk in _provider_events(spec["provider"], spec.get("text", "Привет!"), include_end=False):
                    writer.write(chunk)
                await writer.drain()
                return

            # Default "ok"
            for chunk in _provider_events(spec.get("provider", "openai"), spec.get("text", "Привет!"), include_end=True):
                writer.write(chunk)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            with self.lock:
                self.active_connections -= 1
            closed_ev.set()


class RecordingWasapi:
    instances: list["RecordingWasapi"] = []
    on_write_hook = None  # Optional Callable[[RecordingWasapi, bytes], None]

    def __init__(self, direction: str, rate: int, device_name: str = "") -> None:
        assert direction == "output", f"Unexpected WASAPI direction: {direction}"
        self.direction = direction
        self.samplerate = rate
        self.device_name = device_name
        self.pcm = bytearray()
        self.writes: list[bytes] = []
        self.closed = False
        RecordingWasapi.instances.append(self)

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        chunk = bytes(pcm)
        self.writes.append(chunk)
        self.pcm.extend(chunk)
        hook = RecordingWasapi.on_write_hook
        if hook is not None:
            hook(self, chunk)

    def close(self) -> None:
        self.closed = True


@dataclass
class Harness:
    rt: Runtime
    api: DesktopAPI
    sse: LoopbackSSEServer
    tmp_path: Path

    async def ws_submit_and_collect(
        self,
        text: str,
        *,
        turn_id: str,
        mode: str = "chat",
        timeout_s: float = 5.0,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        events: list[dict[str, Any]] = []
        async with ws_connect(self.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": self.rt.token}))
            ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout_s))
            assert ready["type"] == "ready"
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": turn_id, "mode": mode, "text": text}))
            deadline = time.monotonic() + timeout_s
            while True:
                rem = deadline - time.monotonic()
                assert rem > 0, f"Timed out waiting for terminal WS event for {turn_id}; got={events}"
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                if msg.get("type") == "telemetry":
                    continue
                events.append(msg)
                if msg.get("id") == turn_id and msg.get("type") in ("chat.done", "error"):
                    return events, msg


@pytest.fixture
def runtime_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(_APP_CONFIG_MOD, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(voice_access, "USER_CONFIG_FILE", cfg_file)
    saved_cfg = (_APP_CONFIG_MOD.config.mode, _APP_CONFIG_MOD.config.theme, _APP_CONFIG_MOD.config.voice_id)
    _APP_CONFIG_MOD.config.mode = "chat"
    _APP_CONFIG_MOD.config.theme = "obsidian"
    _APP_CONFIG_MOD.config.voice_id = "xenia"

    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    monkeypatch.delenv("ASTRA_CLOUD_FIRST_DELTA_TIMEOUT_S", raising=False)
    monkeypatch.delenv("ASTRA_CLOUD_DELTA_TIMEOUT_S", raising=False)
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)

    RecordingWasapi.instances.clear()
    RecordingWasapi.on_write_hook = None
    monkeypatch.setattr(portable_core, "_wasapi", RecordingWasapi)

    sse = LoopbackSSEServer()
    sse.start()
    for prov in PROVIDERS:
        monkeypatch.setitem(cloud_ai._BASE, prov, sse.base_url)

    rt = Runtime(None, lambda *_: None)
    rt.start()
    api = DesktopAPI()
    api._runtime = rt

    try:
        yield Harness(rt=rt, api=api, sse=sse, tmp_path=tmp_path)
    finally:
        RecordingWasapi.on_write_hook = None
        rt.close()
        assert not rt.thread.is_alive()
        assert psutil.Process().children() == []
        sse.close()
        _APP_CONFIG_MOD.config.mode, _APP_CONFIG_MOD.config.theme, _APP_CONFIG_MOD.config.voice_id = saved_cfg
        gc.collect()


def _configure_provider(harness: Harness, provider: str, model: str, key: str = TEST_KEY) -> None:
    res = harness.api.set_ai_key(provider, key)
    assert res["keys"][provider] is True
    saved = harness.api.save_profile(dict(DEFAULT, provider=provider, model=model, memory=True))
    assert saved == {"ok": True}


def test_loopback_audit_hook_blocks_external_hosts() -> None:
    import socket

    with pytest.raises(AssertionError):
        socket.getaddrinfo("example.com", 443)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_all_seven_providers_full_runtime_chain(
    runtime_harness: Harness,
    caplog: pytest.LogCaptureFixture,
    provider: str,
) -> None:
    caplog.set_level(logging.DEBUG, logger="astra")
    model = "models/gemini-2.5-flash" if provider == "gemini" else "test-model-v1"
    _configure_provider(runtime_harness, provider, model)
    runtime_harness.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": provider, "text": "Привет!"}

    events, terminal = asyncio.run(runtime_harness.ws_submit_and_collect("Скажи привет", turn_id=f"p7-{provider}"))
    assert terminal["type"] == "chat.done"
    assert terminal["cancelled"] is False
    assert terminal["text"] == "Привет!"

    st = runtime_harness.rt.services.cloud.stats(f"p7-{provider}")
    assert st["status"] == "ok"
    assert st["chunks"] >= 1
    assert st["ttft_ms"] is not None and st["ttft_ms"] >= 0.0

    # Real VoiceRouter PCM written to mocked WASAPI output
    total_pcm = sum(len(inst.pcm) for inst in RecordingWasapi.instances)
    assert total_pcm > 0

    assert len(runtime_harness.sse.requests) == 1
    req = runtime_harness.sse.requests[0]
    assert TEST_KEY not in req.path
    if provider == "gemini":
        assert req.headers.get("x-goog-api-key") == TEST_KEY
        assert req.path == "/models/gemini-2.5-flash:streamGenerateContent?alt=sse"
    elif provider == "anthropic":
        assert req.headers.get("x-api-key") == TEST_KEY
        assert req.headers.get("anthropic-version") == "2023-06-01"
        assert req.path == "/messages"
    else:
        assert req.headers.get("Authorization") == f"Bearer {TEST_KEY}"
        assert req.path == "/chat/completions"

    assert TEST_KEY not in json.dumps(events, ensure_ascii=False)
    assert TEST_KEY not in json.dumps(runtime_harness.api.get_profile(), ensure_ascii=False)
    assert TEST_KEY not in caplog.text


def test_split_utf8_across_tcp_chunks_ok_and_midchar_eof_recovery(runtime_harness: Harness) -> None:
    _configure_provider(runtime_harness, "openai", "gpt-4.1")

    # 1. Split right inside 2-byte UTF-8 Cyrillic 'П' (full PCM path)
    # and inside 3-byte '…' + 4-byte '😀' across TCP chunks (volume=0 avoids cold Torch load).
    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "split_utf8_ok", "text": "Привет!", "split_char": "П", "split_offset": 1}
        if idx == 1
        else {"kind": "split_utf8_ok", "text": "Привет…😀", "split_char": "😀", "split_offset": 2}
    )
    _events, terminal = asyncio.run(runtime_harness.ws_submit_and_collect("Вопрос 1", turn_id="utf8-ok"))
    assert terminal["type"] == "chat.done"
    assert terminal["cancelled"] is False
    assert terminal["text"] == "Привет!"
    assert "\ufffd" not in terminal["text"]

    assert runtime_harness.api.save_profile(dict(runtime_harness.rt.services.profile, volume=0)) == {"ok": True}
    _events_4b, terminal_4b = asyncio.run(runtime_harness.ws_submit_and_collect("Вопрос 1б", turn_id="utf8-4b"))
    assert terminal_4b["type"] == "chat.done"
    assert terminal_4b["text"] == "Привет…😀"
    assert "\ufffd" not in terminal_4b["text"]
    assert runtime_harness.api.save_profile(dict(runtime_harness.rt.services.profile, volume=100)) == {"ok": True}

    # 2. Split mid-UTF-8 followed by abrupt TCP EOF
    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "split_utf8_eof", "text": "Привет!", "split_char": "П"}
        if idx == 3
        else {"kind": "ok", "provider": "openai", "text": "Готово."}
    )
    _events2, err_term = asyncio.run(runtime_harness.ws_submit_and_collect("Вопрос 2", turn_id="utf8-eof"))
    assert err_term["type"] == "error"
    assert "прервалось" in err_term["message"]
    assert runtime_harness.rt.services.cloud.stats("utf8-eof")["status"] == "error"

    # Subsequent turn recovers cleanly
    _events3, ok_term = asyncio.run(runtime_harness.ws_submit_and_collect("Вопрос 3", turn_id="utf8-rec"))
    assert ok_term["type"] == "chat.done" and ok_term["text"] == "Готово."


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
def test_eof_without_terminal_marker_fails_cleanly_and_recovers(
    runtime_harness: Harness,
    provider: str,
) -> None:
    model = "models/gemini-2.5-flash" if provider == "gemini" else "test-model"
    _configure_provider(runtime_harness, provider, model)
    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "eof_no_done", "provider": provider, "text": "Привет!"}
        if idx == 1
        else {"kind": "ok", "provider": provider, "text": "Готово."}
    )

    _e1, err_term = asyncio.run(runtime_harness.ws_submit_and_collect("Тест EOF", turn_id=f"eof-{provider}"))
    assert err_term["type"] == "error"
    assert "прервалось" in err_term["message"]
    assert runtime_harness.rt.services.cloud.stats(f"eof-{provider}")["status"] == "error"
    assert len(runtime_harness.sse.requests) == 1  # No retry

    # Incomplete reply must not enter recent conversation history
    _e2, ok_term = asyncio.run(runtime_harness.ws_submit_and_collect("Повтор", turn_id=f"eof-ok-{provider}"))
    assert ok_term["type"] == "chat.done" and ok_term["text"] == "Готово."
    assert len(runtime_harness.sse.requests) == 2
    assert "Привет!" not in json.dumps(runtime_harness.sse.requests[1].body, ensure_ascii=False)


@pytest.mark.parametrize(
    ("status", "expected_snippet"),
    [(401, "API-ключ"), (429, "Лимит"), (503, "недоступна")],
)
def test_http_401_429_503_no_retry_no_secret_leak_and_recovery(
    runtime_harness: Harness,
    caplog: pytest.LogCaptureFixture,
    status: int,
    expected_snippet: str,
) -> None:
    caplog.set_level(logging.DEBUG, logger="astra")
    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "http_error", "status": status}
        if idx == 1
        else {"kind": "ok", "provider": "openai", "text": "Готово."}
    )

    events1, term1 = asyncio.run(runtime_harness.ws_submit_and_collect("Запрос", turn_id=f"http-{status}"))
    assert term1["type"] == "error"
    assert expected_snippet in term1["message"]
    assert len(runtime_harness.sse.requests) == 1
    assert runtime_harness.rt.services.cloud.stats(f"http-{status}")["status"] == "error"

    events2, term2 = asyncio.run(runtime_harness.ws_submit_and_collect("Следующий", turn_id=f"http-ok-{status}"))
    assert term2["type"] == "chat.done" and term2["text"] == "Готово."

    dump = json.dumps(events1 + events2, ensure_ascii=False) + caplog.text
    assert TEST_KEY not in dump
    assert SECRET_BODY not in dump


def test_separate_timeouts_defaults_and_independent_triggers(runtime_harness: Harness) -> None:
    # Verify actual CloudSession defaults constructed by AssistantServices.__init__
    cloud = runtime_harness.rt.services.cloud
    assert cloud._first_delta_timeout_s == 15.0
    assert cloud._delta_timeout_s == 8.0
    assert cloud._total_timeout_s == 180.0

    _configure_provider(runtime_harness, "openai", "gpt-4.1")

    # 1. Pre-first-delta stall: first_delta=0.08s < delta=0.40s
    cloud._first_delta_timeout_s = 0.08
    cloud._delta_timeout_s = 0.40
    runtime_harness.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first"}
    t0 = time.perf_counter()
    _e1, term1 = asyncio.run(runtime_harness.ws_submit_and_collect("Висим до токена", turn_id="to-first"))
    dt1 = time.perf_counter() - t0
    assert term1["type"] == "error"
    assert "не ответила вовремя" in term1["message"]
    assert dt1 < 0.8
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    st1 = cloud.stats("to-first")
    assert st1["status"] == "timeout"
    assert st1["ttft_ms"] is None
    assert st1["chunks"] == 0

    # 2. First delta delayed 0.16s (> delta=0.08s, < first_delta=0.45s!), then stalls before 2nd delta
    cloud._first_delta_timeout_s = 0.45
    cloud._delta_timeout_s = 0.08
    runtime_harness.sse.mode_fn = lambda req, idx: {
        "kind": "delay_then_hang_after_first",
        "provider": "openai",
        "text": "Привет!",
        "first_delay_s": 0.16,
    }
    _e2, term2 = asyncio.run(runtime_harness.ws_submit_and_collect("Висим после токена", turn_id="to-inter"))
    assert term2["type"] == "error"
    assert "не ответила вовремя" in term2["message"]
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    st2 = cloud.stats("to-inter")
    assert st2["status"] == "timeout"
    assert st2["ttft_ms"] is not None and st2["ttft_ms"] >= 130.0
    assert st2["chunks"] >= 1


def test_cancel_before_first_token_and_during_pcm_playback(runtime_harness: Harness) -> None:
    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    cloud = runtime_harness.rt.services.cloud

    # 1. Cancel before first token via WS turn.cancel
    runtime_harness.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first"}
    runtime_harness.sse.request_seen.clear()

    async def cancel_pre_ttft() -> dict[str, Any]:
        async with ws_connect(runtime_harness.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": runtime_harness.rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "c-pre", "mode": "chat", "text": "Жди"}))
            assert await asyncio.to_thread(runtime_harness.sse.request_seen.wait, 3.0)
            await ws.send(json.dumps({"v": 1, "type": "turn.cancel", "id": "c-pre"}))
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == "c-pre" and ev.get("type") == "chat.done":
                    return ev

    done_pre = asyncio.run(cancel_pre_ttft())
    assert done_pre["cancelled"] is True
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    assert sum(len(i.pcm) for i in RecordingWasapi.instances) == 0
    assert cloud.stats("c-pre")["status"] == "cancelled"
    assert cloud.stats("c-pre")["cancel_ms"] is not None

    # 2. Cancel during PCM playback
    runtime_harness.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "openai", "text": "Привет! Это Астра. Готово."}
    first_pcm_written = threading.Event()
    writes_after_cancel: list[int] = []
    cancelled_epoch_gate = threading.Event()

    def write_hook(out: RecordingWasapi, _chunk: bytes) -> None:
        if len(out.writes) == 1:
            first_pcm_written.set()
            cancelled_epoch_gate.wait(timeout=2.0)
        elif cancelled_epoch_gate.is_set():
            writes_after_cancel.append(len(out.writes))

    RecordingWasapi.on_write_hook = write_hook

    async def cancel_during_pcm() -> dict[str, Any]:
        async with ws_connect(runtime_harness.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": runtime_harness.rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "c-pcm", "mode": "chat", "text": "Говори"}))
            assert await asyncio.to_thread(first_pcm_written.wait, 3.0)
            epoch_before = runtime_harness.rt.core._epoch
            await ws.send(json.dumps({"v": 1, "type": "turn.cancel", "id": "c-pcm"}))
            # Wait for PortableCore.cancel_playback to advance epoch before unblocking write()
            deadline = time.monotonic() + 2.0
            while runtime_harness.rt.core._epoch == epoch_before and time.monotonic() < deadline:
                await asyncio.sleep(0.002)
            assert runtime_harness.rt.core._epoch != epoch_before
            cancelled_epoch_gate.set()
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == "c-pcm" and ev.get("type") == "chat.done":
                    return ev

    done_pcm = asyncio.run(cancel_during_pcm())
    RecordingWasapi.on_write_hook = None
    assert done_pcm["cancelled"] is True
    assert writes_after_cancel == []
    assert len(RecordingWasapi.instances[-1].writes) == 1


def test_cancel_on_new_conversation_and_profile_model_provider_change(runtime_harness: Harness) -> None:
    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    assert runtime_harness.api.set_ai_key("anthropic", TEST_KEY_ALT)["keys"]["anthropic"] is True

    # Seed one completed turn into recent memory of thread 1
    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "ok", "provider": "openai", "text": "Привет!"}
        if idx in (1, 4)
        else {"kind": "hang_after_first", "provider": "openai", "text": "Привет!"}
        if idx in (2, 3)
        else {"kind": "ok", "provider": "anthropic", "text": "Готово."}
    )
    _e, done0 = asyncio.run(runtime_harness.ws_submit_and_collect("Помни_чат_1", turn_id="mem-1"))
    assert done0["type"] == "chat.done" and done0["text"] == "Привет!"
    assert len(runtime_harness.rt.services.recent.get("chat", [])) == 1

    async def run_interrupt(turn_id: str, action) -> dict[str, Any]:
        async with ws_connect(runtime_harness.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": runtime_harness.rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            runtime_harness.sse.request_seen.clear()
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": turn_id, "mode": "chat", "text": "Долгий"}))
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == turn_id and ev.get("type") == "chat.delta":
                    break
            action()
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == turn_id and ev.get("type") == "chat.done":
                    return ev

    # 1. new_conversation() cancels active request, rotates thread_id, clears recent
    old_thread = runtime_harness.rt.services.thread_id
    done1 = asyncio.run(run_interrupt("nc-1", runtime_harness.api.new_conversation))
    assert done1["cancelled"] is True
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    assert runtime_harness.rt.services.thread_id != old_thread
    assert runtime_harness.rt.services.recent == {}

    # 2. save_profile(model=...) cancels active request & rotates thread_id
    old_thread2 = runtime_harness.rt.services.thread_id
    done2 = asyncio.run(
        run_interrupt(
            "pm-1",
            lambda: runtime_harness.api.save_profile(dict(runtime_harness.rt.services.profile, model="gpt-4.1-mini")),
        )
    )
    assert done2["cancelled"] is True
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    assert runtime_harness.rt.services.thread_id != old_thread2

    # Verify stale chat-1 context does not leak after new_conversation/model switch
    _e, done3 = asyncio.run(runtime_harness.ws_submit_and_collect("Свежий вопрос", turn_id="fresh-1"))
    assert done3["text"] == "Привет!"
    assert "Помни_чат_1" not in json.dumps(runtime_harness.sse.requests[-1].body, ensure_ascii=False)

    # 3. save_profile(provider="anthropic", model="claude-opus-4") cancels active openai turn & switches adapter
    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "hang_after_first", "provider": "openai", "text": "Привет!"}
        if req.path == "/chat/completions"
        else {"kind": "ok", "provider": "anthropic", "text": "Готово."}
    )
    done4 = asyncio.run(
        run_interrupt(
            "pp-1",
            lambda: runtime_harness.api.save_profile(
                dict(runtime_harness.rt.services.profile, provider="anthropic", model="claude-opus-4")
            ),
        )
    )
    assert done4["cancelled"] is True
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    _e, done5 = asyncio.run(runtime_harness.ws_submit_and_collect("После смены", turn_id="pp-2"))
    assert done5["type"] == "chat.done" and done5["text"] == "Готово."
    assert runtime_harness.sse.requests[-1].path == "/messages"


def test_set_ai_key_forget_resets_provider_to_none_and_cancels_active_turn(runtime_harness: Harness) -> None:
    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    runtime_harness.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first"}
    runtime_harness.sse.request_seen.clear()

    async def forget_active() -> tuple[dict[str, Any], dict[str, Any]]:
        async with ws_connect(runtime_harness.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": runtime_harness.rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "fk-1", "mode": "chat", "text": "Запрос"}))
            assert await asyncio.to_thread(runtime_harness.sse.request_seen.wait, 3.0)

            res = runtime_harness.api.set_ai_key("openai", "", forget=True)
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == "fk-1" and ev.get("type") == "chat.done":
                    return res, ev

    res, done_ev = asyncio.run(forget_active())
    assert res["reset"] is True
    assert res["keys"]["openai"] is False
    assert done_ev["cancelled"] is True
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)

    # Profile in memory and persisted desktop.json must both be reset to provider="none", model=""
    prof = runtime_harness.api.get_profile()
    assert prof["provider"] == "none"
    assert prof["model"] == ""
    disk_prof = json.loads((runtime_harness.tmp_path / "desktop.json").read_text("utf-8"))["profile"]
    assert disk_prof["provider"] == "none"
    assert disk_prof["model"] == ""

    # Subsequent turn must not open any HTTP connection
    before_reqs = len(runtime_harness.sse.requests)
    _events, err = asyncio.run(runtime_harness.ws_submit_and_collect("Проверка", turn_id="fk-after"))
    assert err["type"] == "error"
    assert "выберите облачную модель" in err["message"]
    assert len(runtime_harness.sse.requests) == before_reqs


@pytest.mark.parametrize("offline_val", ["1", "true", "yes", "on", " True "])
def test_offline_env_values_block_http_connections(
    runtime_harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    offline_val: str,
) -> None:
    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    monkeypatch.setenv("ASTRA_OFFLINE", offline_val)
    assert voice_access.offline() is True

    _events, err = asyncio.run(runtime_harness.ws_submit_and_collect("Не ходи в сеть", turn_id=f"off-{offline_val.strip()}"))
    assert err["type"] == "error"
    assert "Автономный режим" in err["message"]
    assert len(runtime_harness.sse.requests) == 0


def test_mid_stream_offline_toggle_and_runtime_close_with_active_http(
    runtime_harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    runtime_harness.sse.mode_fn = lambda req, idx: {
        "kind": "two_chunks_delayed",
        "provider": "openai",
        "first": "Привет!",
        "second": "Готово.",
        "delay_s": 0.05,
    }

    async def toggle_mid() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        deltas: list[dict[str, Any]] = []
        async with ws_connect(runtime_harness.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": runtime_harness.rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "mid-off", "mode": "chat", "text": "Поток"}))
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == "mid-off" and ev.get("type") == "chat.delta":
                    deltas.append(ev)
                    monkeypatch.setenv("ASTRA_OFFLINE", "true")
                elif ev.get("id") == "mid-off" and ev.get("type") in ("error", "chat.done"):
                    return deltas, ev

    deltas, term = asyncio.run(toggle_mid())
    assert [d["text"] for d in deltas] == ["Привет!"]
    assert term["type"] == "error"
    assert "отключён" in term["message"]
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    assert runtime_harness.rt.services.recent == {}

    # Now start an active hanging turn and call rt.close() directly
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    runtime_harness.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first"}
    runtime_harness.sse.request_seen.clear()
    runtime_harness.rt.submit("Висящий запрос перед закрытием")
    assert runtime_harness.sse.request_seen.wait(timeout=3.0)

    rt_loop = runtime_harness.rt.loop
    runtime_harness.rt.close()
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    assert not runtime_harness.rt.thread.is_alive()
    assert rt_loop.is_closed()
    assert runtime_harness.rt.services.cloud.active_turn_id is None
    assert len(runtime_harness.rt.services.cloud._closing_tasks) == 0
    assert psutil.Process().children() == []


def _fake_sounddevice(
    devices: list[dict[str, Any]],
    default_input: int = 2,
    *,
    with_wasapi: bool = True,
) -> tuple[types.ModuleType, dict[str, int]]:
    calls = {"terminate": 0, "initialize": 0}
    hostapis: list[dict[str, Any]] = [{"name": "MME", "devices": [], "default_input_device": -1}]
    if with_wasapi:
        hostapis.append(
            {
                "name": "Windows WASAPI",
                "devices": list(range(len(devices))),
                "default_input_device": default_input,
            }
        )

    mod = types.ModuleType("sounddevice")
    mod.query_hostapis = lambda: hostapis  # type: ignore[attr-defined]
    mod.query_devices = lambda: devices  # type: ignore[attr-defined]
    mod._terminate = lambda: calls.__setitem__("terminate", calls["terminate"] + 1)  # type: ignore[attr-defined]
    mod._initialize = lambda: calls.__setitem__("initialize", calls["initialize"] + 1)  # type: ignore[attr-defined]
    return mod, calls


class _FakeWasapiInput:
    """In-memory silent WASAPI input stream mock (zero hardware access)."""

    def __init__(self, rate: int, device_name: str = "") -> None:
        self.samplerate = rate
        self.device_name = device_name
        self.entered = False
        self.closed = False

    def __enter__(self) -> "_FakeWasapiInput":
        self.entered = True
        return self

    def __exit__(self, *args: Any) -> None:
        self.closed = True

    def read(self, count: int) -> tuple[bytes, bool]:
        time.sleep(0.01)
        return b"\x00" * (count * 2), False


def test_live_microphone_switch_cancels_active_cloud_sse_turn_without_leaks(
    runtime_harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mic_fifine = "Microphone (fifine Microphone)"
    mic_steam = "Микрофон (Steam Streaming Microphone)"
    mic_default = "Микрофон (2- Fuxi-H3 )"
    devices = [
        {"name": mic_fifine, "max_input_channels": 2},
        {"name": mic_steam, "max_input_channels": 1},
        {"name": mic_default, "max_input_channels": 2},
        {"name": "Speakers (Realtek)", "max_input_channels": 0},
    ]
    fake_sd, _sd_calls = _fake_sounddevice(devices, default_input=2)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    opened_inputs: list[_FakeWasapiInput] = []

    def fake_wasapi_duplex(direction: str, rate: int, device_name: str = "") -> Any:
        if direction == "input":
            stream = _FakeWasapiInput(rate, device_name)
            opened_inputs.append(stream)
            return stream
        return RecordingWasapi(direction, rate, device_name)

    monkeypatch.setattr(portable_core, "_wasapi", fake_wasapi_duplex)

    _configure_provider(runtime_harness, "openai", "gpt-4.1")
    rt = runtime_harness.rt
    api = runtime_harness.api

    # Select Fifine and start real PortableCore capture loop (VAD + LiveVosk + fake input stream)
    assert api.save_profile(dict(rt.services.profile, microphone=mic_fifine)) == {"ok": True}
    assert rt.capture(True) is True
    assert rt.core.capture_running() is True
    assert len(opened_inputs) == 1
    assert opened_inputs[0].device_name == mic_fifine
    assert opened_inputs[0].closed is False

    # Spy on rt.cancel_dialogue() while preserving real execution
    cancel_calls = 0
    orig_cancel_dialogue = rt.cancel_dialogue

    def tracked_cancel_dialogue() -> None:
        nonlocal cancel_calls
        cancel_calls += 1
        orig_cancel_dialogue()

    monkeypatch.setattr(rt, "cancel_dialogue", tracked_cancel_dialogue)

    runtime_harness.sse.mode_fn = lambda req, idx: (
        {"kind": "hang_after_first", "provider": "openai", "text": "Привет!"}
        if idx == 1
        else {"kind": "ok", "provider": "openai", "text": "Готово."}
    )

    old_thread = rt.services.thread_id
    gen_before = rt._listening_generation

    async def switch_during_active_sse() -> tuple[dict[str, Any], dict[str, Any], int]:
        async with ws_connect(rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "mic-sw-1", "mode": "chat", "text": "Долгий"}))

            # Wait until first cloud delta arrives so SSE HTTP stream is actively open
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                if ev.get("id") == "mic-sw-1" and ev.get("type") == "chat.delta":
                    break
            assert rt.services.cloud.active_turn_id == "mic-sw-1"
            assert runtime_harness.sse.active_connections == 1

            # Hot-switch microphone Fifine -> Steam Streaming from worker thread (like WebView UI)
            save_res = await asyncio.to_thread(
                api.save_profile,
                dict(rt.services.profile, microphone=mic_steam),
            )

            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                if ev.get("id") == "mic-sw-1" and ev.get("type") == "chat.done":
                    done_ev = ev
                    break

        remaining_loop_tasks = len(
            [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
        )
        return save_res, done_ev, remaining_loop_tasks

    save_res, done_ev, remaining_client_tasks = asyncio.run(switch_during_active_sse())

    assert save_res == {"ok": True}
    assert cancel_calls == 1
    assert done_ev["cancelled"] is True
    assert runtime_harness.sse.closed_events[-1].wait(timeout=1.0)
    assert runtime_harness.sse.active_connections == 0
    assert remaining_client_tasks == 0

    st = rt.services.cloud.stats("mic-sw-1")
    assert st["status"] == "cancelled"
    assert st["cancel_ms"] is not None
    assert rt.services.cloud.active_turn_id is None

    # Capture restarted cleanly on Steam Streaming; thread_id preserved while active turn was cancelled
    assert rt.services.thread_id == old_thread
    assert rt._listening_generation > gen_before
    assert rt.core.microphone == mic_steam
    assert rt.services.profile["microphone"] == mic_steam
    assert rt.core.capture_running() is True
    assert opened_inputs[0].closed is True
    assert len(opened_inputs) == 2
    assert opened_inputs[1].device_name == mic_steam
    assert opened_inputs[1].closed is False

    disk_prof = json.loads((runtime_harness.tmp_path / "desktop.json").read_text("utf-8"))["profile"]
    assert disk_prof["microphone"] == mic_steam

    # Subsequent cloud turn recovers cleanly on the switched microphone profile
    _events, rec_term = asyncio.run(runtime_harness.ws_submit_and_collect("Проверка после смены", turn_id="mic-sw-2"))
    assert rec_term["type"] == "chat.done"
    assert rec_term["cancelled"] is False
    assert rec_term["text"] == "Готово."
    assert runtime_harness.sse.active_connections == 0

    # Full close: 0 leaked sockets, 0 asyncio tasks, 0 AstraVosk threads, 0 child processes
    sse_port = int(runtime_harness.sse.base_url.rsplit(":", 1)[1])
    rt_port = int(urlsplit(rt.url).port or 0)
    rt_loop = rt.loop
    rt.close()
    gc.collect()

    assert not rt.thread.is_alive()
    assert rt_loop.is_closed()
    assert not rt.core.capture_running()
    assert opened_inputs[-1].closed is True
    assert len(rt.tasks) == 0
    assert rt.services.cloud.active_turn_id is None
    assert len(rt.services.cloud._closing_tasks) == 0
    assert runtime_harness.sse.active_connections == 0

    proc = psutil.Process()
    conns = proc.net_connections(kind="inet")
    rt_leaked_conns = [
        c for c in conns if (c.laddr and c.laddr.port == rt_port) or (c.raddr and c.raddr.port == rt_port)
    ]
    sse_leaked_conns = [
        c
        for c in conns
        if c.status != psutil.CONN_LISTEN
        and ((c.laddr and c.laddr.port == sse_port) or (c.raddr and c.raddr.port == sse_port))
    ]
    assert rt_leaked_conns == []
    assert sse_leaked_conns == []
    assert [t for t in threading.enumerate() if t.name.startswith("AstraVosk")] == []
    assert proc.children(recursive=True) == []


def test_audio_input_state_structure_live_stt_status_and_no_secret_leaks(
    runtime_harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="astra")
    brave_key = "sk-fixture-brave-secret-11111"
    mic_fifine = "Microphone (fifine Microphone)"
    mic_steam = "Микрофон (Steam Streaming Microphone)"
    mic_default = "Микрофон (2- Fuxi-H3 )"

    devices = [
        {"name": mic_fifine, "max_input_channels": 2},
        {"name": mic_steam, "max_input_channels": 1},
        {"name": mic_default, "max_input_channels": 2},
        {"name": mic_fifine, "max_input_channels": 2},  # duplicate entry must be deduplicated
        {"name": "Speakers (Realtek)", "max_input_channels": 0},  # output-only must be excluded
    ]
    fake_sd, sd_calls = _fake_sounddevice(devices, default_input=2)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    opened_inputs: list[_FakeWasapiInput] = []

    def fake_wasapi_duplex(direction: str, rate: int, device_name: str = "") -> Any:
        if direction == "input":
            stream = _FakeWasapiInput(rate, device_name)
            opened_inputs.append(stream)
            return stream
        return RecordingWasapi(direction, rate, device_name)

    monkeypatch.setattr(portable_core, "_wasapi", fake_wasapi_duplex)

    rt = runtime_harness.rt
    api = runtime_harness.api
    ws_token = rt.token
    assert ws_token and len(ws_token) >= 16

    # Populate multiple DPAPI secrets + active provider
    _configure_provider(runtime_harness, "openai", "gpt-4.1", key=TEST_KEY)
    assert api.set_ai_key("anthropic", TEST_KEY_ALT)["keys"]["anthropic"] is True
    assert api.set_ai_key("brave", brave_key)["keys"]["brave"] is True

    required_keys = {"devices", "default", "selected", "active", "running", "available", "native", "error"}

    # 1. Idle state (default microphone, refresh=False then refresh=True)
    state_idle = api.get_audio_input_state(refresh=False)
    assert required_keys.issubset(state_idle)
    assert state_idle["devices"] == [mic_fifine, mic_steam, mic_default]
    assert state_idle["default"] == mic_default
    assert state_idle["selected"] == ""
    assert state_idle["active"] == mic_default
    assert state_idle["running"] is False
    assert state_idle["available"] is True
    assert state_idle["native"] is False
    assert state_idle["error"] == ""
    assert sd_calls == {"terminate": 0, "initialize": 0}

    state_refreshed = api.get_audio_input_state(refresh=True)
    assert state_refreshed == state_idle
    assert sd_calls == {"terminate": 1, "initialize": 1}

    # 2. Explicit mic selection + running capture (refresh=True must NOT reinit PortAudio while active)
    assert api.save_profile(dict(rt.services.profile, microphone=mic_fifine)) == {"ok": True}
    assert rt.capture(True) is True
    state_running = api.get_audio_input_state(refresh=True)
    assert sd_calls == {"terminate": 1, "initialize": 1}
    assert state_running["devices"] == [mic_fifine, mic_steam, mic_default]
    assert state_running["default"] == mic_default
    assert state_running["selected"] == mic_fifine
    assert state_running["active"] == mic_fifine
    assert state_running["running"] is True
    assert state_running["available"] is True
    assert state_running["native"] is False
    assert state_running["error"] == ""
    assert rt.core.live_vosk is True

    # Note: if live_stt status is wired into get_audio_input_state() in a future patch, verify its schema too.
    if "live_stt" in state_running:
        assert {"state", "ready", "error"}.issubset(state_running["live_stt"])

    assert rt.capture(False) is True
    assert opened_inputs[-1].closed is True

    # 3. LiveVosk status contract (idle -> ready / error -> closed) with mocked vosk (no heavy model load)
    fake_vosk = types.ModuleType("vosk")
    fake_vosk.SetLogLevel = lambda _lvl: None  # type: ignore[attr-defined]

    class _FakeModel:
        def __init__(self, path: str) -> None:
            if "missing-vosk" in path:
                raise RuntimeError(f"cannot load {TEST_KEY} {ws_token}")
            self.path = path

    class _FakeRecognizer:
        def __init__(self, _model: Any, _rate: int) -> None:
            pass

        def AcceptWaveform(self, _data: bytes) -> bool:
            return False

        def Result(self) -> str:
            return json.dumps({"text": ""})

        def FinalResult(self) -> str:
            return json.dumps({"text": "привет астра"})

    fake_vosk.Model = _FakeModel  # type: ignore[attr-defined]
    fake_vosk.KaldiRecognizer = _FakeRecognizer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    lv_statuses: list[dict[str, Any]] = []
    # (3a) Ready path
    monkeypatch.setattr(live_stt, "resource_path", lambda _env, _rel: runtime_harness.tmp_path / "ok-vosk")
    lv_ok = live_stt.LiveVosk()
    try:
        lv_statuses.append(lv_ok.status())
        assert lv_statuses[-1] == {"state": "idle", "ready": False, "error": ""}
        fut_ok = lv_ok.feed(b"\x01\x02" * 2048, final=True)
        assert fut_ok is not None
        assert fut_ok.result(timeout=5.0) == "привет астра"
        lv_statuses.append(lv_ok.status())
        assert lv_statuses[-1] == {"state": "ready", "ready": True, "error": ""}
    finally:
        lv_ok.close()
    lv_statuses.append(lv_ok.status())
    assert lv_statuses[-1] == {"state": "closed", "ready": False, "error": ""}
    assert lv_ok.feed(b"\x01\x02" * 2048, final=True) is None

    # (3b) Missing-model error path (only exception type name recorded; raw message/secrets never leaked)
    monkeypatch.setattr(live_stt, "resource_path", lambda _env, _rel: runtime_harness.tmp_path / "missing-vosk")
    lv_err = live_stt.LiveVosk()
    try:
        fut_err = lv_err.feed(b"\x00\x00" * 2048, final=True)
        assert fut_err is not None
        with pytest.raises(FileNotFoundError):
            fut_err.result(timeout=5.0)
        lv_statuses.append(lv_err.status())
        assert lv_statuses[-1] == {"state": "error", "ready": False, "error": "FileNotFoundError"}
    finally:
        lv_err.close()

    # 4. WASAPI query error path must sanitize exception text and not leak secrets
    def broken_hostapis() -> list[dict[str, Any]]:
        raise RuntimeError(f"WASAPI boom key={TEST_KEY} token={ws_token}")

    monkeypatch.setattr(fake_sd, "query_hostapis", broken_hostapis)
    state_err = api.get_audio_input_state(refresh=False)
    assert required_keys.issubset(state_err)
    assert state_err["devices"] == []
    assert state_err["default"] == ""
    assert state_err["error"] == "Не удалось получить список микрофонов Windows WASAPI."

    # 5. Detached DesktopAPI (_runtime=None) returns safe empty structure
    detached_api = DesktopAPI()
    detached_api._runtime = None
    state_detached = detached_api.get_audio_input_state()
    assert required_keys.issubset(state_detached)
    assert state_detached["available"] is False
    assert state_detached["running"] is False
    assert state_detached["devices"] == []
    assert state_detached["error"]

    # 6. Strict secret non-leakage check across all audio/profile/STT payloads & logs
    payload_dump = json.dumps(
        [
            state_idle,
            state_refreshed,
            state_running,
            state_err,
            state_detached,
            api.get_profile(),
            lv_statuses,
        ],
        ensure_ascii=False,
    ) + "\n" + caplog.text
    for secret in (TEST_KEY, TEST_KEY_ALT, brave_key, ws_token):
        assert secret not in payload_dump
    # Audio input state must not expose WS endpoint URL either
    audio_only_dump = json.dumps([state_idle, state_refreshed, state_running, state_err, state_detached], ensure_ascii=False)
    assert rt.url not in audio_only_dump

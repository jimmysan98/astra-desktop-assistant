"""Sprint 1.3 QA suite for app/cloud_ai.py, DPAPI key protection, and cloud stream lifecycle.

Strict QA invariants:
- Loopback-only sys.addaudithook (127.0.0.1 / ::1 / localhost only).
- Real aiohttp.web loopback HTTP servers; zero external requests or real API keys.
- Isolated tmp_path for config, desktop.json, DPAPI keys, and SQLite memory.
- Mocked _wasapi audio output/input; zero Windows system modifications.
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing, asynccontextmanager
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import aiohttp
from aiohttp import web
import pytest
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import cloud_ai, desktop_api, portable_core, voice_access
from astra_assistant.app.assistant_services import AssistantServices, ModelKeys, PROVIDERS
from astra_assistant.app.cloud_ai import CloudAIError
from astra_assistant.app.runtime import Runtime

_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False

TEST_SECRET_PREFIX = "sk_test_s13_loopback_secret_"


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden in S1.3 QA: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden in S1.3 QA: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True


@pytest.fixture(autouse=True)
def _isolate_env_and_profile(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(_APP_CONFIG_MOD, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(voice_access, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    monkeypatch.delenv("ASTRA_ALLOW_CLOUD", raising=False)
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)


class _RecordingOutput:
    def __init__(self, direction: str, rate: int, device_name: str = ""):
        assert direction == "output", f"Unexpected audio direction: {direction}"
        self.samplerate = rate
        self.pcm = bytearray()

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        self.pcm.extend(pcm)

    def close(self) -> None:
        pass


@asynccontextmanager
async def _loopback_http(handler):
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


def _sse_chunk_bytes(provider: str, text: str, finish: bool = True) -> list[bytes]:
    if provider == "anthropic":
        lines = [
            "event: content_block_delta\n",
            f'data: {json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})}\n\n',
        ]
        if finish:
            lines.append('event: message_stop\ndata: {"type":"message_stop"}\n\n')
        return [item.encode("utf-8") for item in lines]
    if provider == "gemini":
        payload = {
            "candidates": [{
                "content": {"parts": [{"text": text}]},
                **({"finishReason": "STOP"} if finish else {}),
            }]
        }
        return [f"data: {json.dumps(payload)}\n\n".encode("utf-8")]
    # OpenAI / DeepSeek / OpenRouter / xAI / Qwen
    delta = {"content": text}
    if provider == "deepseek":
        delta["reasoning_content"] = "INTERNAL_REASONING_SHOULD_NOT_SPEAK"
    lines = [f'data: {json.dumps({"choices": [{"delta": delta}]})}\n\n']
    if finish:
        lines.append('data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n')
        lines.append("data: [DONE]\n\n")
    return [item.encode("utf-8") for item in lines]


def _model_name_for(provider: str) -> str:
    return {
        "openai": "gpt-4o-mini",
        "deepseek": "deepseek-chat",
        "openrouter": "openai/gpt-4o-mini",
        "xai": "grok-3-mini",
        "anthropic": "claude-sonnet-4-20250514",
        "gemini": "gemini-2.5-flash",
        "qwen": "qwen-plus",
    }[provider]


# ---------------------------------------------------------------------------
# 1. All 7 cloud adapters: real loopback SSE streaming + headers/payloads
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("provider", PROVIDERS)
def test_all_seven_cloud_adapters_happy_path_loopback(provider, monkeypatch):
    seen_requests: list[dict] = []
    secret = f"{TEST_SECRET_PREFIX}{provider}_ok"
    model = _model_name_for(provider)
    messages = [
        {"role": "system", "content": "Отвечай кратко."},
        {"role": "user", "content": "Привет, мир"},
    ]

    async def handler(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        seen_requests.append({
            "method": request.method,
            "path": request.path,
            "query": dict(request.query),
            "headers": dict(request.headers),
            "body": body,
        })
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"})
        await resp.prepare(request)
        part1 = _sse_chunk_bytes(provider, "Привет, ", finish=False)
        part2 = _sse_chunk_bytes(provider, "космос!", finish=True)
        raw = b"".join(part1 + part2)
        # Split mid-UTF-8 Cyrillic character to stress streaming decoder across real sockets
        split_at = len(raw) // 3
        await resp.write(raw[:split_at])
        await asyncio.sleep(0.01)
        await resp.write(raw[split_at:])
        await resp.write_eof()
        return resp

    async def _run():
        async with _loopback_http(handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, provider, base_url)
            tokens = [tok async for tok in cloud_ai.stream(provider, model, secret, messages)]
        assert "".join(tokens) == "Привет, космос!"
        assert len(seen_requests) == 1
        req = seen_requests[0]
        assert req["method"] == "POST"
        assert secret not in req["path"] and secret not in json.dumps(req["query"]) and secret not in json.dumps(req["body"])
        if provider == "anthropic":
            assert req["headers"].get("x-api-key") == secret
            assert req["headers"].get("anthropic-version") == "2023-06-01"
            assert req["body"]["system"] == "Отвечай кратко."
        elif provider == "gemini":
            assert req["headers"].get("x-goog-api-key") == secret
            assert req["path"].endswith(f"/models/{model}:streamGenerateContent")
            assert req["query"].get("alt") == "sse"
            assert "systemInstruction" in req["body"]
        else:
            assert req["headers"].get("Authorization") == f"Bearer {secret}"
            assert req["path"].endswith("/chat/completions")
            assert "INTERNAL_REASONING_SHOULD_NOT_SPEAK" not in "".join(tokens)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Failure & redirect-blocking matrix across all 7 adapters
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("status_code,expected_code", [
    (401, "auth"),
    (403, "auth"),
    (429, "rate_limit"),
    (500, "http"),
    (503, "http"),
])
def test_all_seven_adapters_http_status_failures_and_zero_secret_leak(provider, status_code, expected_code, monkeypatch):
    secret = f"{TEST_SECRET_PREFIX}{provider}_{status_code}"

    async def handler(request: web.Request) -> web.Response:
        return web.Response(
            status=status_code,
            text=json.dumps({"error": {"message": f"UPSTREAM_PRIVATE_ERR_{secret}"}}),
            content_type="application/json",
        )

    async def _run():
        async with _loopback_http(handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, provider, base_url)
            with pytest.raises(CloudAIError) as exc_info:
                async with aclosing(
                    cloud_ai.stream(provider, _model_name_for(provider), secret, [{"role": "user", "content": "hi"}])
                ) as st:
                    async for _ in st:
                        pass
        err = exc_info.value
        assert err.code == expected_code
        assert err.status == status_code
        assert secret not in str(err)
        assert "UPSTREAM_PRIVATE_ERR" not in str(err)

    asyncio.run(_run())


@pytest.mark.parametrize("scenario", [
    "redirect_302",
    "provider_error",
    "truncated",
    "blocked",
    "incomplete",
    "empty",
    "protocol",
    "mid_stream_tcp_drop",
])
def test_stream_protocol_and_transport_failure_modes(scenario, monkeypatch):
    trap_hits = 0
    secret = f"{TEST_SECRET_PREFIX}mode_{scenario}"

    async def trap_handler(request: web.Request) -> web.Response:
        nonlocal trap_hits
        trap_hits += 1
        return web.Response(status=200, text="redirect target must not be visited")

    async def run_for_provider(provider: str, trap_url: str):
        async def handler(request: web.Request) -> web.StreamResponse:
            if scenario == "redirect_302":
                raise web.HTTPFound(location=trap_url)
            resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            if scenario == "provider_error":
                await resp.write(b'data: {"error":{"message":"internal upstream detail"}}\n\n')
            elif scenario == "truncated":
                if provider == "anthropic":
                    await resp.write(b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"\xd0\x94\xd0\xb0"}}\n\n')
                    await resp.write(b'data: {"type":"message_delta","delta":{"stop_reason":"max_tokens"}}\n\n')
                elif provider == "gemini":
                    await resp.write(b'data: {"candidates":[{"content":{"parts":[{"text":"\xd0\x94\xd0\xb0"}]},"finishReason":"MAX_TOKENS"}]}\n\n')
                else:
                    await resp.write(b'data: {"choices":[{"delta":{"content":"\xd0\x94\xd0\xb0"},"finish_reason":"length"}]}\n\n')
            elif scenario == "blocked":
                if provider == "gemini":
                    await resp.write(b'data: {"candidates":[{"finishReason":"SAFETY"}]}\n\n')
                else:
                    await resp.write(b'data: {"choices":[{"delta":{},"finish_reason":"content_filter"}]}\n\n')
            elif scenario == "incomplete":
                await resp.write(b"".join(_sse_chunk_bytes(provider, "Часть", finish=False)))
            elif scenario == "empty":
                if provider == "anthropic":
                    await resp.write(b'data: {"type":"message_stop"}\n\n')
                elif provider == "gemini":
                    await resp.write(b'data: {"candidates":[{"content":{"parts":[]},"finishReason":"STOP"}]}\n\n')
                else:
                    await resp.write(b"data: [DONE]\n\n")
            elif scenario == "protocol":
                await resp.write(b"data: {not_valid_json\n\n")
            elif scenario == "mid_stream_tcp_drop":
                await resp.write(b"".join(_sse_chunk_bytes(provider, "Начало ответа", finish=False)))
                await asyncio.sleep(0.01)
                assert request.transport is not None
                request.transport.abort()
                return resp
            await resp.write_eof()
            return resp

        async with _loopback_http(handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, provider, base_url)
            expected = {
                "redirect_302": "http",
                "provider_error": "provider_error",
                "truncated": "truncated",
                "blocked": "blocked",
                "incomplete": "incomplete",
                "empty": "empty",
                "protocol": "protocol",
                "mid_stream_tcp_drop": "connection",
            }[scenario]
            with pytest.raises(CloudAIError) as exc_info:
                async with aclosing(
                    cloud_ai.stream(provider, _model_name_for(provider), secret, [{"role": "user", "content": "тест"}])
                ) as st:
                    async for _ in st:
                        pass
            assert exc_info.value.code == expected
            assert secret not in str(exc_info.value)

    async def _run():
        async with _loopback_http(trap_handler) as trap_url:
            if scenario == "blocked":
                providers = ("openai", "gemini")
            elif scenario in ("truncated", "empty"):
                providers = ("openai", "anthropic", "gemini")
            else:
                providers = ("openai",)
            for prov in providers:
                await run_for_provider(prov, trap_url)
        assert trap_hits == 0

    asyncio.run(_run())


def test_stream_timeout_raises_cloud_ai_error(monkeypatch):
    release = asyncio.Event()
    secret = f"{TEST_SECRET_PREFIX}timeout"

    async def handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        try:
            await asyncio.wait_for(release.wait(), timeout=2.0)
        except TimeoutError:
            pass
        return resp

    orig_timeout = aiohttp.ClientTimeout

    def fast_timeout(*_a, **_k):
        return orig_timeout(total=0.25, sock_connect=0.25, sock_read=0.15)

    async def _run():
        async with _loopback_http(handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, "openai", base_url)
            monkeypatch.setattr(aiohttp, "ClientTimeout", fast_timeout)
            with pytest.raises(CloudAIError) as exc_info:
                async with aclosing(
                    cloud_ai.stream("openai", "gpt-4o-mini", secret, [{"role": "user", "content": "ping"}])
                ) as st:
                    async for _ in st:
                        pass
            assert exc_info.value.code == "timeout"
            assert secret not in str(exc_info.value)
        release.set()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Catalog pagination (Anthropic/Gemini/Qwen/OpenRouter) & Search APIs
# ---------------------------------------------------------------------------

def test_models_pagination_and_search_loopback(monkeypatch):
    seen_paths: list[str] = []
    secret = f"{TEST_SECRET_PREFIX}catalog"

    async def handler(request: web.Request) -> web.Response:
        seen_paths.append(request.path_qs)
        if request.path.endswith("/models") and request.headers.get("x-api-key"):
            if "after_id=p1" not in request.query_string:
                return web.json_response({"data": [{"id": "claude-a"}], "has_more": True, "last_id": "p1"})
            return web.json_response({"data": [{"id": "claude-b"}], "has_more": False})
        if request.path.endswith("/models") and request.headers.get("x-goog-api-key"):
            if "pageToken=g2" not in request.query_string:
                return web.json_response({
                    "models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}],
                    "nextPageToken": "g2",
                })
            return web.json_response({
                "models": [
                    {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]},
                    {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                ]
            })
        if "/api/v1/models" in request.path:
            return web.json_response({"output": {"models": [{"model": "qwen-plus"}, {"model": "qwen-max"}]}})
        if "w/api.php" in request.path:
            return web.json_response({
                "query": {
                    "search": [
                        {"title": "Астра", "pageid": 42, "snippet": "<b>Голосовой</b> помощник &quot;Астра&quot;"},
                        {"title": "Астра", "pageid": 42, "snippet": "Дубликат"},
                    ]
                }
            })
        if "web/search" in request.path:
            assert request.headers.get("X-Subscription-Token") == secret
            return web.json_response({
                "web": {"results": [{"title": "OpenAI", "url": "https://127.0.0.1/docs", "description": "<b>API</b>"}]}
            })
        return web.json_response({"data": [{"id": "openrouter/text", "architecture": {"output_modalities": ["text"]}}, {"id": "img-only", "architecture": {"output_modalities": ["image"]}}]})

    async def _run():
        async with _loopback_http(handler) as base_url:
            for prov in PROVIDERS:
                monkeypatch.setitem(cloud_ai._BASE, prov, base_url)
            monkeypatch.setattr(cloud_ai, "_QWEN_MODELS", f"{base_url}/api/v1/models")
            monkeypatch.setattr(cloud_ai, "_WIKI", f"{base_url}/w/api.php")
            monkeypatch.setattr(cloud_ai, "_BRAVE", f"{base_url}/res/v1/web/search")

            assert await cloud_ai.models("anthropic", secret) == ["claude-a", "claude-b"]
            assert await cloud_ai.models("gemini", secret) == ["gemini-2.5-flash", "gemini-2.5-pro"]
            assert await cloud_ai.models("qwen", secret) == ["qwen-plus", "qwen-max"]
            assert await cloud_ai.models("openrouter", secret) == ["openrouter/text"]

            wiki = await cloud_ai.search("Астра")
            assert wiki == [{
                "title": "Астра",
                "url": "https://ru.wikipedia.org/wiki/%D0%90%D1%81%D1%82%D1%80%D0%B0",
                "snippet": 'Голосовой помощник "Астра"',
            }]
            brave = await cloud_ai.search_brave("Astra", secret)
            assert brave == [{"title": "OpenAI", "url": "https://127.0.0.1/docs", "snippet": "API"}]

            monkeypatch.setenv("ASTRA_OFFLINE", "1")
            with pytest.raises(CloudAIError) as off_err:
                await cloud_ai.search_brave("Astra", secret)
            assert off_err.value.code == "offline"
            with pytest.raises(CloudAIError) as m_err:
                await cloud_ai.models("openai", secret)
            assert m_err.value.code == "offline"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Network disconnect & ASTRA_OFFLINE=1 mid-stream inside Runtime + Pipeline
# ---------------------------------------------------------------------------

def test_runtime_mid_stream_disconnect_and_offline_toggle_no_secret_leak_and_recovers(tmp_path, monkeypatch):
    secret = f"{TEST_SECRET_PREFIX}runtime_mid_drop_9911"
    call_num = 0
    first_chunk_sent = asyncio.Event()

    async def handler(request: web.Request) -> web.StreamResponse:
        nonlocal call_num
        call_num += 1
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        if call_num == 1:
            # Drop TCP right after chunk 1
            await resp.write(b'data: {"choices":[{"delta":{"content":"\xd0\x9f\xd0\xb5\xd1\x80\xd0\xb2\xd1\x8b\xd0\xb9 \xd0\xb1\xd0\xbb\xd0\xbe\xd0\xba."}}]}\n\n')
            await asyncio.sleep(0.01)
            assert request.transport is not None
            request.transport.abort()
            return resp
        # Turn 2: stream chunk 1, wait briefly while ASTRA_OFFLINE=1 toggles, then send chunk 2
        await resp.write(b'data: {"choices":[{"delta":{"content":"\xd0\xa7\xd0\xb0\xd1\x81\xd1\x82\xd1\x8c \xd0\xb2\xd1\x82\xd0\xbe\xd1\x80\xd0\xbe\xd0\xb3\xd0\xbe \xd0\xbe\xd1\x82\xd0\xb2\xd0\xb5\xd1\x82\xd0\xb0."}}]}\n\n')
        first_chunk_sent.set()
        await asyncio.sleep(0.1)
        await resp.write(b'data: {"choices":[{"delta":{"content":"\xd0\x9f\xd1\x80\xd0\xbe\xd0\xb4\xd0\xbe\xd0\xbb\xd0\xb6\xd0\xb5\xd0\xbd\xd0\xb8\xd0\xb5."}}]}\n\n')
        await resp.write(b"data: [DONE]\n\n")
        await resp.write_eof()
        return resp

    async def _run():
        async with _loopback_http(handler) as base_url:
            monkeypatch.setitem(cloud_ai._BASE, "openai", base_url)
            with patch.object(portable_core, "_wasapi", _RecordingOutput):
                rt = Runtime(None, lambda *_: None)
                rt.services.keys.change("openai", True, secret, False)
                prof = dict(rt.services.profile, provider="openai", model="gpt-4o-mini")
                rt.services.save(profile=prof)
                rt.start()
                try:
                    async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                        await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                        assert json.loads(await ws.recv())["type"] == "ready"

                        async def _collect_until_terminal(tid: str) -> list[dict]:
                            msgs = []
                            while True:
                                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=20.0))
                                if m.get("type") == "telemetry" or m.get("id") != tid:
                                    continue
                                msgs.append(m)
                                if m["type"] in ("error", "chat.done"):
                                    return msgs

                        # 1) TCP drop mid-stream -> error event, no key leaked, nothing corrupted in recent
                        await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "drop1", "mode": "chat", "text": "обрыв"}))
                        ev1 = await _collect_until_terminal("drop1")
                        assert ev1[-1]["type"] == "error"
                        assert secret not in json.dumps(ev1, ensure_ascii=False)
                        assert rt.services.recent == {}

                        # 2) Toggle ASTRA_OFFLINE="1" mid-response -> stops safely on next chunk
                        await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "off2", "mode": "chat", "text": "офлайн"}))
                        await asyncio.wait_for(first_chunk_sent.wait(), timeout=10.0)
                        monkeypatch.setenv("ASTRA_OFFLINE", "1")
                        ev2 = await _collect_until_terminal("off2")
                        assert ev2[-1]["type"] == "error"
                        assert secret not in json.dumps(ev2, ensure_ascii=False)
                        assert rt.services.recent == {}

                        # 3) Local fast-path command still recovers and works while offline
                        await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "local3", "mode": "chat", "text": "Астра, который час?"}))
                        ev3 = await _collect_until_terminal("local3")
                        assert ev3[-1]["type"] == "chat.done"
                        assert ev3[-1]["cancelled"] is False
                        assert "Сейчас " in ev3[-1]["text"]
                finally:
                    rt.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. DPAPI ModelKeys storage encryption & secret protection
# ---------------------------------------------------------------------------

def test_dpapi_model_keys_encrypts_at_rest_and_isolates_secrets(tmp_path):
    keys = ModelKeys(tmp_path)
    assert keys.root == tmp_path
    secrets_map = {name: f"{TEST_SECRET_PREFIX}dpapi_{name}" for name in (*PROVIDERS, "brave")}

    status = {}
    for name, sec in secrets_map.items():
        status = keys.change(name, True, sec, False)
        assert status[name] is True
        dpapi_path = tmp_path / f"ai-{name}.dpapi"
        assert dpapi_path.is_file()
        raw_blob = dpapi_path.read_bytes()
        assert sec.encode("ascii") not in raw_blob
        assert sec.encode("utf-16le") not in raw_blob
        assert keys.require(name) == sec

    # Forget re-encrypts DPAPI slot with empty value (status becomes False, require raises, zero plaintext left)
    after_forget = keys.change("qwen", False, "", True)
    assert after_forget["qwen"] is False
    assert after_forget["openai"] is True
    erased_blob = (tmp_path / "ai-qwen.dpapi").read_bytes()
    assert secrets_map["qwen"].encode("ascii") not in erased_blob
    assert secrets_map["qwen"].encode("utf-16le") not in erased_blob
    with pytest.raises(Exception) as exc_info:
        keys.require("qwen")
    assert secrets_map["qwen"] not in str(exc_info.value)


# ---------------------------------------------------------------------------
# 6. Sprint 1.3 Defects (DEF-S13-02, DEF-S13-05)
# ---------------------------------------------------------------------------

def test_s13_defect_forgetting_active_ai_key_must_reset_provider_to_none_and_cancel_turn(tmp_path):
    """DEF-S13-02 [P1] (app/desktop_api.py:89-95): forgetting active provider key leaves profile['provider'] dangling."""
    svc = AssistantServices(root=tmp_path)
    secret = f"{TEST_SECRET_PREFIX}active_forget"
    svc.keys.change("openai", True, secret, False)
    svc.save(profile=dict(svc.profile, provider="openai", model="gpt-4o-mini"))

    class _StubRuntime:
        def __init__(self, services):
            self.services = services
            self.cancelled = False

        def revoke_voice(self, _p):
            pass

    api = desktop_api.DesktopAPI()
    api._runtime = _StubRuntime(svc)

    res = api.set_ai_key("openai", "", forget=True)
    assert res["keys"]["openai"] is False
    assert svc.profile["provider"] == "none", (
        f"DEF-S13-02: DesktopAPI.set_ai_key(forget=True) left active profile['provider']={svc.profile['provider']!r}!"
    )


def test_s13_defect_offline_env_parsing_must_be_consistent_across_modules(tmp_path, monkeypatch):
    """DEF-S13-05 [P2] (app/voice_access.py:39-40 vs app/cloud_ai.py:46-48): ASTRA_OFFLINE='true' bypasses offline()."""
    svc = AssistantServices(root=tmp_path)
    svc.keys.change("openai", True, f"{TEST_SECRET_PREFIX}off", False)
    svc.save(profile=dict(svc.profile, provider="openai", model="gpt-4o-mini", web=True))

    monkeypatch.setenv("ASTRA_OFFLINE", "true")
    with pytest.raises(CloudAIError) as ce:
        asyncio.run(cloud_ai.models("openai", "any"))
    assert ce.value.code == "offline"

    assert voice_access.offline() is True, (
        "DEF-S13-05: ASTRA_OFFLINE='true' blocks cloud_ai._online(), but voice_access.offline() returned False!"
    )

"""No real credentials or remote requests. Exercise the HTTP boundary and a loopback socket."""

import asyncio
from contextlib import aclosing
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import cloud_ai as ai


KEY = "fixture-only-never-a-real-key"
HISTORY = [{"role": "system", "content": "Отвечай кратко."},
           {"role": "user", "content": "Привет."},
           {"role": "assistant", "content": "Добрый день!"},
           {"role": "user", "content": "Что нового?"}]
COMPATIBLE = {
    "openai": ("https://api.openai.com/v1", "gpt-4.1"),
    "deepseek": ("https://api.deepseek.com", "deepseek-flash"),
    "openrouter": ("https://openrouter.ai/api/v1", "openai/gpt-4"),
    "xai": ("https://api.x.ai/v1", "grok-4.7"),
    "qwen": ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen3.8-max"),
}


async def collect(stream):
    return [token async for token in stream]


def sse(*events):
    return b"".join(b"data: " + (json.dumps(e, ensure_ascii=False).encode() if isinstance(e, dict)
                                  else e.encode()) + b"\r\n\r\n" for e in events)


def answer(content):
    return {"choices": [{"index": 0, "delta": {"content": content}}]}


class Response:
    def __init__(self, data, status=200, *, size=None, block=41):
        self.raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.status = status
        self.content = self
        self.content_length = size
        self.block = block
        self.closed = self.read = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def iter_chunked(self, size):
        self.read = True
        step = min(size, self.block)
        for i in range(0, len(self.raw), step):
            yield self.raw[i:i + step]


class FakeSession:
    def __init__(self):
        self.pending = []
        self.calls = []
        self.options = []
        self.closed = False

    def __call__(self, **options):
        self.options.append(options)
        return self

    async def __aenter__(self):
        self.closed = False
        return self

    async def __aexit__(self, *_):
        self.closed = True

    def get(self, url, **kwargs):
        return self.request("GET", url, kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, kwargs)

    def request(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        response = self.pending.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class CloudTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = FakeSession()
        self.enterContext(patch.object(aiohttp, "ClientSession", self.http))
        self.enterContext(patch.dict(os.environ, ASTRA_OFFLINE="0"))

    def tearDown(self):
        for _, url, kwargs in self.http.calls:
            self.assertTrue(url.startswith("https://"))
            self.assertNotIn(KEY, url)
            self.assertNotIn(KEY, str(kwargs.get("params")))
            self.assertNotIn(KEY, str(kwargs.get("json")))
            self.assertIs(kwargs["allow_redirects"], False)
        for options in self.http.options:
            self.assertFalse(options["trust_env"])
            self.assertFalse(options["auto_decompress"])
            self.assertGreater(options["timeout"].sock_read, 0)
            self.assertGreater(options["timeout"].total, 0)
        if self.http.calls:
            self.assertTrue(self.http.closed)

    async def test_offline_blocks_every_route_before_http(self):
        with patch.dict(os.environ, ASTRA_OFFLINE="1"):
            for call in (ai.models("openai", KEY), ai.search("статья"), ai.search_brave("тест", KEY),
                         collect(ai.stream("openai", "gpt-4.1", KEY, HISTORY))):
                with self.assertRaisesRegex(ai.CloudAIError, "offline"):
                    await call
        self.assertFalse(self.http.options)

    async def test_invalid_inputs_and_path_traversal(self):
        for args in (("custom", "x", KEY, HISTORY),
                     ("gemini", "models/../../anything?key=x", KEY, HISTORY),
                     ("gemini", "models/hello%2Fworld", KEY, HISTORY),
                     ("openai", "gpt-4.1", "", HISTORY),
                     ("openai", "gpt-4.1", KEY + "\r\nInjected: 1", HISTORY),
                     ("openai", "gpt-4.1", KEY, [{"role": "tool", "content": "a"}]),
                     ("openai", "gpt-4.1", KEY, [{"role": "user", "content": "я" * 100000}])):
            with self.assertRaises(ai.CloudAIError):
                await collect(ai.stream(*args))
        with self.assertRaisesRegex(ai.CloudAIError, "provider"):
            await ai.models("https://example.org", KEY)
        with self.assertRaisesRegex(ai.CloudAIError, "query"):
            await ai.search("x" * 401)
        self.assertFalse(self.http.calls)

    async def test_openai_compatible_hosts_and_split_utf8(self):
        for name, (base, model) in COMPATIBLE.items():
            with self.subTest(provider=name):
                chunks = (b": ping\r\n\r\n" + sse({"choices": [{"delta": {"reasoning_content": "hidden"}}]},
                                                  answer("Ответ"), answer(" готов"), {"choices": []}, "[DONE]"))
                reply = Response(chunks, block=1)
                self.http.pending.append(reply)
                tokens = await collect(ai.stream(name, model, KEY, HISTORY))
                self.assertEqual(tokens, ["Ответ", " готов"])
                self.assertTrue(reply.closed)
                method, url, request = self.http.calls[-1]
                self.assertEqual((method, url), ("POST", base + "/chat/completions"))
                self.assertEqual(request["headers"]["Authorization"], "Bearer " + KEY)
                self.assertEqual(request["json"], {"messages": HISTORY, "model": model, "stream": True})

    async def test_anthropic_system_text_only_and_eos(self):
        events = sse({"type": "message_start"}, {"type": "ping"},
                     {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hidden"}},
                     {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "да"}},
                     {"type": "message_stop"})
        self.http.pending.append(Response(b"event: message_start\n" + events))
        self.assertEqual(await collect(ai.stream("anthropic", "claude-opus-5-5", KEY, HISTORY)), ["да"])
        _, url, request = self.http.calls[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(request["headers"]["x-api-key"], KEY)
        self.assertIn("anthropic-version", request["headers"])
        self.assertEqual(request["json"]["system"], HISTORY[0]["content"])
        self.assertEqual(request["json"]["messages"], HISTORY[1:])
        self.assertGreater(request["json"]["max_tokens"], 0)

    async def test_gemini_system_and_multimodal_filter(self):
        events = sse({"candidates": [{"content": {"parts": [
            {"thought": True, "text": "hidden"}, {"text": "да"}, {"functionCall": {}}, {"text": "!"}]}}]},
            {"candidates": [{"finishReason": "STOP"}]})
        self.http.pending.append(Response(events))
        self.assertEqual(await collect(ai.stream("gemini", "models/gemini-2.5-flash", KEY, HISTORY)), ["да!"])
        _, url, request = self.http.calls[0]
        self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/"
                         "gemini-2.5-flash:streamGenerateContent?alt=sse")
        self.assertEqual(request["headers"]["x-goog-api-key"], KEY)
        self.assertEqual(request["json"]["systemInstruction"]["parts"][0]["text"], HISTORY[0]["content"])
        self.assertEqual([c["role"] for c in request["json"]["contents"]], ["user", "model", "user"])

    async def test_gemini_keeps_memory_and_question_in_separate_text_parts(self):
        self.http.pending.append(Response(sse({"candidates": [{"content": {"parts": [{"text": "да"}]},
                                                               "finishReason": "STOP"}]})))
        history = [HISTORY[0], HISTORY[1], HISTORY[3]]
        await collect(ai.stream("gemini", "gemini-2.5-flash", KEY, history))
        contents = self.http.calls[0][2]["json"]["contents"]
        self.assertEqual(contents, [{"role": "user", "parts": [{"text": HISTORY[1]["content"]},
                                                                {"text": HISTORY[3]["content"]}]}])

    async def test_sse_bom_and_all_line_endings_across_one_byte_reads(self):
        for ending in (b"\r\n", b"\r", b"\n"):
            reply = b"\xef\xbb\xbf" + sse(answer("Да"), "[DONE]").replace(b"\r\n", ending)
            self.http.pending.append(Response(reply, block=1))
            self.assertEqual(await collect(ai.stream("openai", "gpt-4.1", KEY, HISTORY)), ["Да"])

    async def test_multiline_sse_and_explicit_close(self):
        reply = Response(b'data: {"choices":\ndata: [{"delta":{"content":"ok"}}]}\n\n')
        self.http.pending.append(reply)
        async with aclosing(ai.stream("openai", "gpt-4.1", KEY, HISTORY)) as stream:
            self.assertEqual(await anext(stream), "ok")
        self.assertTrue(reply.closed)

    async def test_stream_error_no_retry_after_partial_reply(self):
        self.http.pending.append(Response(sse(answer("часть"), {"error": {"message": KEY}})))
        async with aclosing(ai.stream("openrouter", "openai/gpt-4", KEY, HISTORY)) as stream:
            self.assertEqual(await anext(stream), "часть")
            with self.assertRaisesRegex(ai.CloudAIError, "provider_error") as failure:
                await anext(stream)
        self.assertNotIn(KEY, str(failure.exception))
        self.assertEqual(len(self.http.calls), 1)

    async def test_broken_blocked_empty_and_truncated_events(self):
        for provider, payload, code in (
            ("gemini", sse({"promptFeedback": {"blockReason": "SAFETY"}}), "blocked"),
            ("openai", sse(answer("partial")), "incomplete"),
            ("openai", b"data: {bad-json}\n\n", "protocol"),
            ("openai", sse("[DONE]"), "empty"),
            ("openai", sse({"choices": [{"finish_reason": "length"}]}), "truncated"),
            ("anthropic", b"event: error\ndata: {}\n\n", "provider_error"),
            ("anthropic", sse({"type": "content_block_delta", "delta": 12}), "protocol"),
        ):
            with self.subTest(code=code):
                self.http.pending.append(Response(payload))
                with self.assertRaisesRegex(ai.CloudAIError, code):
                    await collect(ai.stream(provider, "fixture", KEY, HISTORY))

    async def test_status_timeout_and_response_limits_do_not_echo_server(self):
        for status, code in ((302, "http"), (401, "auth"), (403, "auth"), (429, "rate_limit"), (500, "http")):
            reply = Response({"error": KEY}, status=status)
            self.http.pending.append(reply)
            with self.assertRaises(ai.CloudAIError) as failure:
                await ai.models("deepseek", KEY)
            self.assertEqual((failure.exception.code, failure.exception.status), (code, status))
            self.assertNotIn(KEY, str(failure.exception))
            self.assertFalse(reply.read)
        for error, code in ((TimeoutError(KEY), "timeout"), (aiohttp.ClientConnectionError(KEY), "connection")):
            self.http.pending.append(error)
            with self.assertRaisesRegex(ai.CloudAIError, code) as failure:
                await ai.models("openai", KEY)
            self.assertNotIn(KEY, str(failure.exception))
        with patch.object(ai, "_MAX_EVENT", 80):
            self.http.pending.append(Response(b"data: " + b"x" * 100))
            with self.assertRaisesRegex(ai.CloudAIError, "too_large"):
                await collect(ai.stream("openai", "gpt-4.1", KEY, HISTORY))
        with patch.object(ai, "_MAX_CATALOG", 20):
            for size in (None, 100):
                self.http.pending.append(Response(b"x" * 21, size=size))
                with self.assertRaisesRegex(ai.CloudAIError, "too_large"):
                    await ai.models("openai", KEY)

    async def test_catalog_ids_dedup_and_openrouter_text_filter(self):
        for provider, (base, model) in COMPATIBLE.items():
            if provider == "qwen":
                continue
            rows = [{"id": model}, {"id": model}, {"id": " "}]
            if provider == "openrouter":
                rows.append({"id": "fixture", "architecture": {"output_modalities": ["image"]}})
            self.http.pending.append(Response({"models" if provider == "xai" else "data": rows}))
            self.assertEqual(await ai.models(provider, KEY), [model])
            self.assertEqual(self.http.calls[-1][1], base + ("/language-models" if provider == "xai" else "/models"))

    async def test_native_catalog_pagination(self):
        self.http.pending.extend([
            Response({"models": [{"name": "models/embedding", "supportedGenerationMethods": ["embedContent"]}],
                      "nextPageToken": "page2"}),
            Response({"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]}),
            Response({"data": [{"id": "claude-opus-5-5"}], "has_more": True, "last_id": "cursor"}),
            Response({"data": [], "has_more": False}),
            Response({"output": {"models": [{"model": "qwen3.8-max"}], "page_size": 1, "total": 2}}),
            Response({"output": {"models": [{"model": "qwen4-max"}], "page_size": 1, "total": 2}}),
        ])
        self.assertEqual(await ai.models("gemini", KEY), ["gemini-2.5-flash"])
        self.assertEqual(self.http.calls[-1][2]["params"]["pageToken"], "page2")
        self.assertEqual(await ai.models("anthropic", KEY), ["claude-opus-5-5"])
        self.assertEqual(self.http.calls[-1][2]["params"]["after_id"], "cursor")
        self.assertEqual(await ai.models("qwen", KEY), ["qwen3.8-max", "qwen4-max"])
        self.assertEqual(self.http.calls[-1][1], "https://dashscope-intl.aliyuncs.com/api/v1/models")
        self.assertEqual(self.http.calls[-1][2]["params"]["page_no"], "2")

    async def test_repeat_pagination_token_cannot_redirect(self):
        self.http.pending.extend([Response({"models": [{"name": "models/gemini-2.5-flash"}],
                                            "nextPageToken": "https://example.org/next"}) for _ in range(2)])
        with self.assertRaisesRegex(ai.CloudAIError, "protocol"):
            await ai.models("gemini", KEY)
        self.assertEqual(self.http.calls[0][1], self.http.calls[1][1])

    async def test_russian_article_search_and_untrusted_snippets(self):
        self.http.pending.append(Response({"query": {"search": [
            {"title": "Город А", "snippet": "Тест <span>поиска</span> &amp; результат."},
            {"title": "Город А"}, {"title": ""}]}}))
        result = await ai.search("  Город    А ")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["snippet"], "Тест поиска & результат.")
        self.assertTrue(result[0]["url"].startswith("https://ru.wikipedia.org/wiki/%D0"))
        _, url, request = self.http.calls[0]
        self.assertEqual(url, "https://ru.wikipedia.org/w/api.php")
        self.assertNotIn("Authorization", request["headers"])
        self.assertEqual(request["params"]["srsearch"], "Город А")

    async def test_brave_key_in_header_only_and_no_page_fetches(self):
        invalid = ["javascript:alert(1)", "https://a@evil.example", "file:///profile", "https://a\\evil"]
        rows = [{"title": "bad", "url": url} for url in invalid]
        rows += [{"title": f"Page {i}", "url": f"https://example.org/{i}", "description": "<b>yes</b>"}
                 for i in range(20)]
        self.http.pending.append(Response({"web": {"results": rows}}))
        result = await ai.search_brave("запрос", KEY)
        self.assertEqual(len(result), 5)
        self.assertEqual(result[0], {"title": "Page 0", "url": "https://example.org/0", "snippet": "yes"})
        self.assertEqual(len(self.http.calls), 1)
        self.assertEqual(self.http.calls[0][2]["headers"]["X-Subscription-Token"], KEY)

    async def test_offline_toggle_stops_even_buffered_deltas(self):
        self.http.pending.append(Response(sse(answer("a"), answer("b"), "[DONE]"), block=1024))
        async with aclosing(ai.stream("openai", "gpt-4.1", KEY, HISTORY)) as stream:
            self.assertEqual(await anext(stream), "a")
            with patch.dict(os.environ, ASTRA_OFFLINE="1"), self.assertRaisesRegex(ai.CloudAIError, "offline"):
                await anext(stream)

    async def test_stream_output_and_network_limits_are_independent(self):
        for name in ("_MAX_TEXT", "_MAX_STREAM"):
            with patch.object(ai, name, 2), self.assertRaisesRegex(ai.CloudAIError, "too_large"):
                self.http.pending.append(Response(sse(answer("яа"), "[DONE]")))
                await collect(ai.stream("openai", "gpt-4.1", KEY, HISTORY))


class LoopbackTests(unittest.IsolatedAsyncioTestCase):
    async def _exercise(self, redirect):
        # Replace the destination only in this test. A redirect, if followed by
        # mistake, points at this same local socket and cannot leave loopback.
        calls = []
        closed = asyncio.Event()

        async def connection(reader, writer):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("ascii").splitlines()
                calls.append(lines[0].split()[1])
                headers = dict(line.split(": ", 1) for line in lines[1:] if line)
                await reader.readexactly(int(headers["Content-Length"]))
                if redirect:
                    writer.write(b"HTTP/1.1 307 Temporary Redirect\r\nLocation: /capture\r\n"
                                 b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                    await writer.drain()
                else:
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                                 b"Connection: close\r\n\r\n")
                    data = sse(answer("Да"))
                    cut = data.index("Д".encode()) + 1
                    writer.write(data[:cut])
                    await writer.drain()
                    await asyncio.sleep(0.01)
                    writer.write(data[cut:])
                    await writer.drain()
                    await reader.read()  # server never sends EOS, cancellation must close the client
            finally:
                writer.close()
                closed.set()

        async with await asyncio.start_server(connection, "127.0.0.1", 0) as server:
            base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            with patch.dict(os.environ, ASTRA_OFFLINE="0"), patch.dict(ai._BASE, openai=base):
                async with aclosing(ai.stream("openai", "gpt-4.1", KEY, HISTORY)) as stream:
                    if redirect:
                        with self.assertRaises(ai.CloudAIError) as failure:
                            await asyncio.wait_for(anext(stream), 3)
                        self.assertEqual(failure.exception.status, 307)
                    else:
                        self.assertEqual(await asyncio.wait_for(anext(stream), 3), "Да")
                        task = asyncio.create_task(anext(stream))
                        await asyncio.sleep(0)
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(task, 1)
                await asyncio.wait_for(closed.wait(), 2)
            self.assertEqual(calls, ["/chat/completions"])

    async def test_redirect_never_replays_authorization(self):
        await self._exercise(redirect=True)

    async def test_cancellation_closes_stalled_socket(self):
        await self._exercise(redirect=False)

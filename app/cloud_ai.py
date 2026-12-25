"""Cloud adapters for text and locally prepared JPEGs. The desktop router owns consent and credentials."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from html import unescape
import json
import os
import re
from urllib.parse import quote, urlsplit


_BASE = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com",
    "openrouter": "https://openrouter.ai/api/v1",
    "xai": "https://api.x.ai/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
}
_QWEN_MODELS = "https://dashscope-intl.aliyuncs.com/api/v1/models"
_WIKI = "https://ru.wikipedia.org/w/api.php"
_BRAVE = "https://api.search.brave.com/res/v1/web/search"
_MAX_MESSAGE_BYTES = 192 * 1024
_MAX_STREAM = 8 * 1024 * 1024
_MAX_EVENT = 128 * 1024
_MAX_TEXT = 256 * 1024
_MAX_CATALOG = 4 * 1024 * 1024
_MAX_PAGES = 10
_MAX_RESULTS = 5
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,199}")
_GEMINI_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


class CloudAIError(RuntimeError):
    """Only stable codes and HTTP status may cross the UI/logging boundary."""

    def __init__(self, code: str, status: int | None = None) -> None:
        self.code, self.status = code, status
        super().__init__(code if status is None else f"{code} (HTTP {status})")


def _online() -> None:
    if os.getenv("ASTRA_OFFLINE", "").strip().lower() in {"1", "true", "on", "yes"}:
        raise CloudAIError("offline")


def _key(key: str) -> str:
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,2048}", key):
        raise CloudAIError("key")
    return key


def _headers(provider: str, key: str) -> dict[str, str]:
    _online()
    if not isinstance(provider, str) or provider not in _BASE:
        raise CloudAIError("provider")
    if provider == "gemini":
        return {"x-goog-api-key": _key(key)}
    if provider == "anthropic":
        return {"x-api-key": _key(key), "anthropic-version": "2023-06-01"}
    return {"Authorization": "Bearer " + _key(key)}


def _model_id(provider: str, value: str) -> str:
    if not isinstance(value, str):
        return ""
    if provider == "gemini":
        value = value.removeprefix("models/")
        return value if _GEMINI_MODEL.fullmatch(value) else ""
    return value if _MODEL.fullmatch(value) else ""


def _images(item):
    images = item.get("images", ())
    if (not isinstance(images, tuple) or len(images) > 4 or (images and item["role"] != "user")
            or any(not isinstance(raw, bytes) or len(raw) > 5_000_000 or not raw.startswith(b"\xff\xd8")
                   for raw in images)):
        raise CloudAIError("messages")
    return images


def text_only(provider: str, model: str) -> bool:
    # Only the explicitly selected Flash model may receive pictures on DeepSeek.
    return provider == "deepseek" and model != "deepseek-flash"


pc_uses_ocr = text_only


def _request(provider: str, model: str, messages: list[dict], *, pc_mode=False, chat_images=False) -> tuple[str, dict]:
    model = _model_id(provider, model)
    if not model:
        raise CloudAIError("model")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        raise CloudAIError("messages")
    images = ()
    history = []
    system = []
    size = 0
    for item in messages:
        if not isinstance(item, dict) or item.get("role") not in ("system", "user", "assistant"):
            raise CloudAIError("messages")
        if "images" in item:
            if (item is not messages[-1] or text_only(provider, model)
                    or (provider == "deepseek" and not (pc_mode or chat_images))):
                raise CloudAIError("messages")
            images = _images(item)
        role, text = item["role"], item.get("content")
        if not isinstance(text, str):
            raise CloudAIError("messages")
        if len(text) > _MAX_MESSAGE_BYTES - size:
            raise CloudAIError("too_large")
        if not text.strip():
            raise CloudAIError("messages")
        size += _utf8_size(text)
        if size > _MAX_MESSAGE_BYTES:
            raise CloudAIError("too_large")
        if role == "system" and provider in ("anthropic", "gemini"):
            system.append(text)
        else:
            history.append({"role": role, "content": text})
    if not any(message["role"] == "user" for message in history):
        raise CloudAIError("messages")

    encoded = [base64.b64encode(raw).decode("ascii") for raw in images]
    base = _BASE[provider]
    if provider == "gemini":
        contents = []
        for message in history:
            role = "model" if message["role"] == "assistant" else "user"
            if not contents or contents[-1]["role"] != role:
                contents.append({"role": role, "parts": []})
            contents[-1]["parts"].append({"text": message["content"]})
        for data in encoded:
            contents[-1]["parts"].append({"inlineData": {"mimeType": "image/jpeg", "data": data}})
        payload = {"contents": contents}
        if pc_mode:
            payload["generationConfig"] = {"responseMimeType": "application/json"}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
        return f"{base}/models/{model}:streamGenerateContent?alt=sse", payload

    if encoded:
        parts = [{"type": "text", "text": history[-1]["content"]}]
        for data in encoded:
            if provider == "anthropic":
                parts.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}})
            else:
                parts.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}})
        history[-1]["content"] = parts
    payload = {"model": model, "messages": history, "stream": True}
    if pc_mode and provider != "anthropic":
        payload["response_format"] = {"type": "json_object"}
    if provider == "deepseek" and pc_mode:
        payload["max_tokens"] = 1024
        if model == "deepseek-flash":
            # A single small action is latency sensitive. Leave ordinary dialogue unchanged.
            payload["thinking"] = {"type": "disabled"}
    if provider == "anthropic":
        payload["max_tokens"] = 4096
        if pc_mode:
            # The runtime still validates fields, coordinates, key chords,
            # mode and granted window numbers for the proposed action.
            fields = {key: {"type": "integer"} for key in ("x", "y", "to_x", "to_y", "amount", "window")}
            fields.update({key: {"type": "string"} for key in ("action", "text", "note")})
            fields["keys"] = {"type": "array", "items": {"type": "string"}}
            payload["output_config"] = {"format": {"type": "json_schema", "schema": {
                "type": "object", "properties": fields, "required": ["action"], "additionalProperties": False,
            }}}
        if system:
            payload["system"] = "\n\n".join(system)
        return base + "/messages", payload
    return base + "/chat/completions", payload


def _utf8_size(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeError:
        raise CloudAIError("encoding") from None


def _object(raw: bytes) -> dict:
    try:
        item = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise CloudAIError("protocol") from None
    if not isinstance(item, dict):
        raise CloudAIError("protocol")
    if item.get("error") is not None or item.get("success") is False or item.get("type") == "error":
        raise CloudAIError("provider_error")
    return item


def _aiohttp():
    import aiohttp
    return aiohttp


_pc_http = ContextVar("pc_http", default=None)


def _pc_json(data):
    # Keep Cyrillic OCR and instructions as UTF-8 on the wire.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


@asynccontextmanager
async def pc_connections():
    """One lazy keep-alive client shared by the sequential pumps of this PC task."""
    clients = {}
    token = _pc_http.set(clients)
    try:
        yield
    finally:
        _pc_http.reset(token)
        if clients:
            await clients["session"].close()


@asynccontextmanager
async def _session(*, streaming: bool = False, pc_mode=False):
    _online()
    shared = _pc_http.get() if pc_mode else None
    aiohttp = shared["module"] if shared else await asyncio.to_thread(_aiohttp)
    try:
        if shared:
            yield shared["session"]
            return
        timeout = aiohttp.ClientTimeout(total=180 if streaming else 15, connect=8,
                                        sock_connect=6, sock_read=60 if streaming else 10)
        session = aiohttp.ClientSession(
            timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
            headers={"Accept-Encoding": "identity"}, auto_decompress=False,
            json_serialize=_pc_json if pc_mode else json.dumps,
        )
        if shared is not None:
            shared.update(module=aiohttp, session=session)
            yield session
        else:
            async with session:
                yield session
    except TimeoutError:
        raise CloudAIError("timeout") from None
    except (aiohttp.ClientError, OSError):
        # Never expose a server-supplied error string, request URL or response body.
        raise CloudAIError("connection") from None


def _check(response, maximum: int) -> None:
    if response.status != 200:
        code = {401: "auth", 403: "auth", 429: "rate_limit"}.get(response.status, "http")
        raise CloudAIError(code, response.status)
    if response.content_length is not None and response.content_length > maximum:
        raise CloudAIError("too_large")


async def _chunks(response, maximum: int) -> AsyncIterator[bytes]:
    _check(response, maximum)
    async for chunk in response.content.iter_chunked(16384):
        _online()
        maximum -= len(chunk)
        if maximum < 0:
            raise CloudAIError("too_large")
        yield chunk


async def _get(session, url: str, headers: dict, params: dict, limit: int) -> tuple[dict, int]:
    _online()
    async with session.get(url, headers=headers, params=params, allow_redirects=False) as response:
        raw = bytearray()
        async for chunk in _chunks(response, limit):
            raw.extend(chunk)
    return await asyncio.to_thread(_object, bytes(raw)), len(raw)


async def _events(response) -> AsyncIterator[bytes]:
    """Incremental SSE framing keeps split UTF-8 and multiline data intact."""
    tail = bytearray()
    fields = []
    size = 0
    first, after_cr = True, False
    async for block in _chunks(response, _MAX_STREAM):
        # A CRLF can straddle reads. Treat a standalone CR as a full delimiter.
        if after_cr:
            block = block.removeprefix(b"\n")
        after_cr = block.endswith(b"\r")
        lines = block.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
        tail.extend(lines[0])
        if len(tail) > _MAX_EVENT:
            raise CloudAIError("too_large")
        if len(lines) == 1:
            continue
        lines[0] = bytes(tail)
        tail = bytearray(lines.pop())
        for line in lines:
            if first:
                line = line.removeprefix(b"\xef\xbb\xbf")
                first = False
            size += len(line) + 1
            if size > _MAX_EVENT:
                raise CloudAIError("too_large")
            if not line:
                if fields:
                    yield b"\n".join(fields)
                    fields.clear()
                size = 0
            elif line.startswith(b"data:"):
                fields.append(line[5:].removeprefix(b" "))
            elif line.startswith(b"event:") and line[6:].strip() == b"error":
                raise CloudAIError("provider_error")
    if tail or fields:
        raise CloudAIError("incomplete")


def _delta(provider: str, event: bytes) -> tuple[str, bool]:
    if event.strip() == b"[DONE]" and provider not in ("anthropic", "gemini"):
        return "", True
    data = _object(event)
    if provider == "anthropic":
        kind = data.get("type")
        delta = data.get("delta", {})
        if kind == "message_delta" and delta.get("stop_reason") in ("max_tokens", "model_context_window_exceeded"):
            raise CloudAIError("truncated")
        if kind == "content_block_delta" and delta.get("type") == "text_delta":
            return delta["text"], False
        return "", kind == "message_stop"
    if provider == "gemini":
        if data.get("promptFeedback", {}).get("blockReason"):
            raise CloudAIError("blocked")
        candidate = next((c for c in data.get("candidates", []) if c.get("index", 0) == 0), {})
        reason = candidate.get("finishReason")
        if reason == "MAX_TOKENS":
            raise CloudAIError("truncated")
        if reason not in (None, "STOP", "FINISH_REASON_UNSPECIFIED"):
            raise CloudAIError("blocked")
        parts = candidate.get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts if not p.get("thought")), reason == "STOP"

    choice = next((c for c in data.get("choices", []) if c.get("index", 0) == 0), {})
    reason = choice.get("finish_reason")
    if reason == "length":
        raise CloudAIError("truncated")
    if reason == "content_filter":
        raise CloudAIError("blocked")
    if reason not in (None, "stop"):
        raise CloudAIError("provider_error")
    delta = choice.get("delta") or {}
    return delta.get("content") or delta.get("refusal") or "", False


async def stream(provider: str, model: str, key: str, messages: list[dict], *,
                 pc_mode=False, chat_images=False) -> AsyncIterator[str]:
    """Yield answer text, omitting thinking, tools and metadata. No retries."""
    headers = _headers(provider, key)
    headers["Accept"] = "text/event-stream"
    url, payload = _request(provider, model, messages, pc_mode=pc_mode, chat_images=chat_images)
    total = 0
    async with _session(streaming=True, pc_mode=pc_mode) as session:
        _online()
        async with session.post(url, headers=headers, json=payload, allow_redirects=False) as response:
            async for event in _events(response):
                _online()
                try:
                    token, finished = _delta(provider, event)
                except (AttributeError, TypeError, KeyError):
                    raise CloudAIError("protocol") from None
                if not isinstance(token, str):
                    raise CloudAIError("protocol")
                if token:
                    total += _utf8_size(token)
                    if total > _MAX_TEXT:
                        raise CloudAIError("too_large")
                    yield token
                if finished:
                    if not total:
                        raise CloudAIError("empty")
                    if (pc_mode and response.headers.get("Transfer-Encoding", "").casefold() == "chunked"
                            and not response.content.at_eof()):
                        # [DONE] and the terminating HTTP chunk can arrive separately.
                        # Allow a short bounded drain so the next step can reuse TLS.
                        try:
                            async with asyncio.timeout(.025):
                                await response.content.read(1)
                        except (TimeoutError, OSError):
                            response.close()
                    return
    raise CloudAIError("incomplete")


def _rows(items) -> list[dict]:
    if isinstance(items, list) and len(items) > 4096:
        raise CloudAIError("too_large")
    if not isinstance(items, list) or not all(isinstance(row, dict) for row in items):
        raise CloudAIError("protocol")
    return items


def _catalog_page(provider: str, page: dict, number: int) -> tuple[list[dict], str | None]:
    cursor = None
    if provider == "gemini":
        rows = _rows(page.get("models"))
        cursor = page.get("nextPageToken")
    elif provider == "xai":
        rows = _rows(page.get("models"))
    elif provider == "qwen" and "output" in page:
        output = page["output"]
        if not isinstance(output, dict):
            raise CloudAIError("protocol")
        rows = _rows(output.get("models"))
        count = output.get("total", len(rows))
        page_size = output.get("page_size", 100)
        if not isinstance(count, int) or not isinstance(page_size, int) or page_size <= 0:
            raise CloudAIError("protocol")
        if number * page_size < count:
            cursor = str(number + 1)
    else:
        rows = _rows(page.get("data"))
        if provider == "anthropic" and page.get("has_more"):
            cursor = page.get("last_id")
            if not cursor:
                raise CloudAIError("protocol")
    if cursor and (not isinstance(cursor, str) or len(cursor) > 2048 or not rows):
        raise CloudAIError("protocol")
    return rows, cursor


def _catalog_id(provider: str, row: dict) -> str:
    if provider == "gemini":
        methods = row.get("supportedGenerationMethods")
        if methods is not None and (not isinstance(methods, list) or not any(
            m in ("generateContent", "streamGenerateContent") for m in methods
        )):
            return ""
        return _model_id(provider, row.get("name"))
    if provider == "openrouter":
        architecture = row.get("architecture")
        if isinstance(architecture, dict):
            outputs = architecture.get("output_modalities")
            if isinstance(outputs, list) and "text" not in outputs:
                return ""
    if provider == "qwen":
        return _model_id(provider, row.get("model") or row.get("id"))
    return _model_id(provider, row.get("id"))


async def models(provider: str, key: str) -> list[str]:
    """Fetch live IDs in catalog order. Never infer a default model or follow pagination URLs."""
    headers = _headers(provider, key)
    url = _BASE[provider] + "/models"
    params = {}
    if provider == "anthropic":
        params = {"limit": "100"}
    elif provider == "xai":
        url = _BASE[provider] + "/language-models"
    elif provider == "gemini":
        params = {"pageSize": "100"}
    elif provider == "qwen":
        url = _QWEN_MODELS
        params = {"providers": "qwen", "capabilities": "TG", "page_size": "100", "page_no": "1"}

    result = {}
    seen = set()
    remaining = _MAX_CATALOG
    async with _session() as session, asyncio.timeout(25):
        for number in range(1, _MAX_PAGES + 1):
            page, size = await _get(session, url, headers, params, remaining)
            remaining -= size
            rows, cursor = _catalog_page(provider, page, number)
            for row in rows:
                if model := _catalog_id(provider, row):
                    result[model] = None
                    if len(result) > 4096:
                        raise CloudAIError("too_large")
            if not cursor:
                return list(result)
            if cursor in seen:
                raise CloudAIError("protocol")
            seen.add(cursor)
            name = {"anthropic": "after_id", "gemini": "pageToken", "qwen": "page_no"}[provider]
            params = {**params, name: cursor}
    raise CloudAIError("too_large")


def _query(query: str) -> str:
    _online()
    if not isinstance(query, str) or not query.strip() or len(query) > 400:
        raise CloudAIError("query")
    _utf8_size(query)
    return " ".join(query.split())


def _plain(value: str, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    # Both APIs can include highlighted terms in snippets. Only return plain text.
    value = re.sub(r"<[^<>]*>", "", unescape(value[:8192]))
    value = "".join(c for c in value if c.isprintable() or c.isspace())
    return " ".join(value.split())[:limit]


def _web_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return ""


def _results(rows: list[dict], *, wiki: bool) -> list[dict]:
    found = {}
    for row in rows:
        title = _plain(row.get("title"), 200)
        if wiki:
            url = "https://ru.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="")
        else:
            url = _web_url(row.get("url"))
        if not title or not url or url in found:
            continue
        snippet = _plain(row.get("snippet" if wiki else "description"), 500)
        found[url] = {"title": title, "url": url, "snippet": snippet}
        if len(found) >= _MAX_RESULTS:
            break
    return list(found.values())


async def search(query: str) -> list[dict]:
    """Keyless Russian Wikipedia article search. Results are untrusted reference text."""
    params = {"action": "query", "format": "json", "formatversion": "2", "list": "search",
              "srnamespace": "0", "srprop": "snippet", "srsearch": _query(query), "srlimit": str(_MAX_RESULTS)}
    headers = {"User-Agent": "AstraAssistant/1.3 (desktop, user-initiated article lookup) aiohttp"}
    async with _session() as session:
        page, _ = await _get(session, _WIKI, headers, params, 512 * 1024)
    result = page.get("query")
    if not isinstance(result, dict):
        raise CloudAIError("protocol")
    return _results(_rows(result.get("search")), wiki=True)


async def search_brave(query: str, key: str) -> list[dict]:
    """Explicit Brave Web Search. No fallback to another service or page fetching."""
    params = {"q": _query(query), "count": str(_MAX_RESULTS), "search_lang": "ru",
              "result_filter": "web", "text_decorations": "false", "extra_snippets": "false"}
    headers = {"X-Subscription-Token": _key(key), "Accept": "application/json"}
    async with _session() as session:
        page, _ = await _get(session, _BRAVE, headers, params, 512 * 1024)
    web = page.get("web", {})
    if not isinstance(web, dict):
        raise CloudAIError("protocol")
    return _results(_rows(web.get("results", [])), wiki=False)

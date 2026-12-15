"""Fish Audio cloud. The UI never receives HTTP headers, raw models or server errors."""
from __future__ import annotations

import asyncio
import json
import logging
import re

from ..contracts import PcmChunk

MODEL_ID = re.compile(r"[0-9a-f]{32}")
CATALOG = "https://api.fish.audio/model"
LIVE = "wss://api.fish.audio/v1/tts/live"
RATE = 24000
PAGE_SIZE = 9
BLOCK = RATE // 50 * 2


class FishError(RuntimeError):
    pass


def _check_status(status):
    if status in (401, 403):
        raise FishError("Fish Audio отклонил ключ или доступ к голосу.")
    if status in (402, 429):
        raise FishError("Проверьте баланс и лимиты Fish Audio.")
    if status != 200:
        raise FishError("Каталог Fish Audio сейчас недоступен.")


def _label(value):
    return " ".join(value.split())[:80] if isinstance(value, str) else ""


async def catalog(key: str, title: str, page: int, mine: bool):
    import aiohttp

    if (type(page) is not int or not 1 <= page <= 1000 or type(mine) is not bool
            or not isinstance(title, str) or len(title) > 100):
        raise FishError("Проверьте строку поиска и номер страницы.")
    params = {"page_number": page, "page_size": PAGE_SIZE}
    if title.strip():
        params["title"] = title.strip()
    if mine:
        params["self"] = "true"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), trust_env=False) as session:
        async with session.get(CATALOG, headers={"Authorization": "Bearer " + key},
                               params=params, allow_redirects=False) as response:
            _check_status(response.status)
            raw = bytearray()
            async for data in response.content.iter_chunked(65536):
                raw.extend(data)
                if len(raw) > 2**20:
                    raise FishError("Слишком большой ответ Fish Audio.")
    result = json.loads(raw)
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        raise FishError("Не удалось прочитать каталог Fish Audio.")
    items = []
    for row in result["items"][:PAGE_SIZE]:
        if not isinstance(row, dict):
            continue
        ref = row.get("_id")
        if not isinstance(ref, str) or not MODEL_ID.fullmatch(ref):
            continue
        author = row.get("author")
        items.append({"id": ref, "title": _label(row.get("title")) or ref[:8],
                      "author": _label(author.get("nickname")) if isinstance(author, dict) else ""})
    more = result.get("has_more")
    total = result.get("total")
    if type(more) is not bool:
        more = type(total) is int and total > page * PAGE_SIZE
    return {"items": items, "page": page, "more": more and page < 1000}


def _connect(key):
    from websockets.asyncio.client import connect

    class FixedHost(connect):
        def process_redirect(self, exc):
            return exc

    # Never let a debug logger record the handshake.
    logger = logging.Logger("astra.fish.client", level=logging.CRITICAL + 1)
    return FixedHost(LIVE, additional_headers={"Authorization": "Bearer " + key, "model": "s3-pro"},
                     proxy=None, logger=logger, open_timeout=5, close_timeout=1, max_size=2**21)


class FishAudio:
    def __init__(self, key, reference):
        if not MODEL_ID.fullmatch(reference):
            raise ValueError("Некорректный ID Fish Audio")
        self._key = key
        self.reference = reference

    async def synthesize_stream(self, text, emotion="neutral", voice=""):
        import msgpack
        from websockets.exceptions import InvalidStatus

        if not text.strip() or len(text) > 4096:
            raise FishError("Проверьте длину текста.")
        request = {"text": "", "reference_id": self.reference, "format": "pcm",
                   "sample_rate": RATE, "latency": "balanced", "language": "ru"}
        total = 0
        tail = b""
        try:
            async with _connect(self._key) as ws:
                deadline = asyncio.get_running_loop().time() + 60
                for event in ({"event": "start", "request": request},
                              {"event": "text", "text": text}, {"event": "stop"}):
                    await asyncio.wait_for(ws.send(msgpack.packb(event, use_bin_type=True)), 5)
                for _ in range(4096):
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError
                    frame = await asyncio.wait_for(ws.recv(), min(remaining, 12))
                    if not isinstance(frame, bytes):
                        break
                    event = msgpack.unpackb(frame, raw=False)
                    if not isinstance(event, dict):
                        break
                    if event.get("event") == "finish":
                        if total and not tail and event.get("reason") in (None, "stop"):
                            return
                        break
                    if event.get("event") != "audio" or not isinstance(event.get("audio"), bytes):
                        break
                    total += len(event["audio"])
                    if total > 120 * RATE * 2:
                        break
                    data = tail + event["audio"]
                    end = len(data) & ~1
                    tail = data[end:]
                    for i in range(0, end, BLOCK):
                        yield PcmChunk(data[i:min(i + BLOCK, end)], RATE)
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 402, 403, 429):
                _check_status(exc.response.status_code)
            raise FishError("Синтез речи Fish Audio сейчас недоступен.") from None
        except Exception:
            raise FishError("Связь с Fish Audio прервана.") from None
        raise FishError("Fish Audio не вернул полную аудиозапись. Проверьте доступ к голосу.")

"""Test two spoken turns through the desktop runtime with in-memory WASAPI endpoints."""
import asyncio
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from websockets.asyncio.client import connect
from offline_smoke import Capture, local_only
from astra_assistant.app import portable_core, config, cloud_ai
from astra_assistant.app.providers.stt import _resample
from astra_assistant.app.runtime import Runtime


class Input:
    def __init__(self):
        self.buf = io.BytesIO()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, count):
        time.sleep(count / 16000)
        return self.buf.read(count * 2).ljust(count * 2, b'\0'), False


async def run():
    sys.addaudithook(local_only)
    source = Input()
    def device(direction, rate, *args):
        return source if direction == "input" else Capture(direction, rate)
    with TemporaryDirectory() as folder, patch.object(portable_core, "_wasapi", device):
        config.USER_CONFIG_FILE = Path(folder) / "config.json"
        os.environ["ASTRA_MEMORY_DB"] = str(Path(folder) / "test.sqlite")
        os.environ["ASTRA_IDLE_SECONDS"] = "60"
        rt = Runtime(None, lambda _: None)
        # A deterministic test double in place of a paid endpoint, never an assistant answer.
        os.environ["ASTRA_OFFLINE"] = "0"
        seen = []
        async def echo(provider, model, key, messages):
            seen.append(messages)
            yield "Распознано. "
            yield messages[-1]["content"]
        cloud_ai.stream = echo
        rt.services.keys.require = lambda _: "test-only"
        rt.services.save(profile=dict(rt.services.profile, provider="openai", model="test"))
        rt.pipeline.fast_path = lambda *_: None
        rt.start()
        try:
            async def generate(text):
                parts = [c async for c in rt.local.synthesize_stream(text, "neutral", "xenia")]
                return _resample(b"".join(c.pcm for c in parts), parts[0].sample_rate)
            questions = ["Кто был первым человеком в космосе?", "Как его звали?"]
            recordings = [await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(generate(q), rt.loop))
                          for q in questions]
            async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                await ws.send(json.dumps({"v":1, "type":"auth", "role":"dashboard", "token":rt.token}))
                assert json.loads(await ws.recv())["type"] == "ready"
                assert await asyncio.to_thread(rt.capture, True)
                for index, buf in enumerate(recordings):
                    await asyncio.sleep(.45)
                    source.buf = io.BytesIO(buf)
                    heard = meter = False
                    async with asyncio.timeout(95):
                        while True:
                            msg = json.loads(await ws.recv())
                            if msg["type"] == "mic.level":
                                meter |= msg["speech"] and msg["level"] > 0
                            if msg["type"] == "chat.user":
                                print("Vosk", msg["text"], flush=True)
                                heard = True
                            assert msg["type"] not in {"warning", "error"}, msg
                            if msg["type"] == "chat.done":
                                print("Mock cloud echo", msg["text"], flush=True)
                                assert msg["text"] == "Распознано. " + seen[-1][-1]["content"]
                                if index:
                                    assert any(m["role"] == "assistant" for m in seen[-1])
                                assert heard and meter and not msg["cancelled"] and msg["text"]
                                assert rt.core._out and rt.core._out.samples
                                break
                assert await asyncio.to_thread(rt.capture, False)
        finally:
            rt.close()
            assert not rt.thread.is_alive()


if __name__ == "__main__":
    asyncio.run(run())

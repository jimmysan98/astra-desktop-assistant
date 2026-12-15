"""Real local WS + models + memory + PCM. No speakers, microphone or external traffic."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

import psutil
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
from astra_assistant.app.runtime import Runtime
from astra_assistant.app import portable_core
from astra_assistant.app.config import config
config.voice_id = "xenia"

os.environ.update(ASTRA_OFFLINE="1", ASTRA_DEVICE="cpu", ASTRA_TTS="silero",
                  ASTRA_STT="vosk", ASTRA_ALLOW_CLOUD="0", ASTRA_IDLE_SECONDS="5",
                  ASTRA_TORCH_THREADS="2", ASTRA_PRELOAD_VOICE="0")
logging.basicConfig(level=logging.INFO)
process = psutil.Process()


def local_only(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        address = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if address not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("External connection attempted")


class Capture:
    def __init__(self, direction, rate):
        assert direction == "output"
        self.samplerate = rate
        self.samples = 0

    def start(self):
        pass

    def write(self, pcm):
        assert len(pcm) % 2 == 0
        self.samples += len(pcm) // 2

    def close(self):
        pass


def rss():
    return round(sum(p.memory_info().rss for p in [process, *process.children(recursive=True)]) / 2**20, 2)


async def main():
    sys.addaudithook(local_only)
    with TemporaryDirectory() as tmp, patch.object(portable_core, "_wasapi", Capture):
        os.environ["ASTRA_MEMORY_DB"] = str(Path(tmp) / "test.sqlite")
        from astra_assistant.app import config as settings
        settings.USER_CONFIG_FILE = Path(tmp) / "config.json"
        rt = Runtime(None, lambda _: None)
        rt.start()
        try:
            async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                await ws.send(json.dumps({"v":1, "type":"auth", "role":"dashboard", "token":rt.token}))
                assert json.loads(await ws.recv())["type"] == "ready"
                process.cpu_percent()
                await asyncio.sleep(10)
                print("Idle 10s. CPU % of one logical core", process.cpu_percent(), "RSS MiB", rss(), flush=True)
                assert "torch" not in sys.modules
                for i, text in enumerate(["Астра", "Который час?", "Сколько сейчас времени?",
                                          "Запомни мой любимый цвет синий"]):
                    started = time.perf_counter()
                    await ws.send(json.dumps({"v":1,"type":"chat.send","id":str(i),"mode":"chat","text":text}))
                    answer = ""
                    while True:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                        if msg["type"] == "telemetry":
                            continue
                        assert msg["type"] not in {"warning", "error"}, msg
                        if msg["type"] == "chat.delta":
                            answer += msg["text"]
                        if msg["type"] == "chat.done":
                            assert answer.strip() == msg["text"] and answer.strip()
                            if i == 0:
                                assert answer == "Слушаю." and rt.local.process is None
                            print(i, answer, round(time.perf_counter()-started, 3), "s. RSS MiB", rss(), flush=True)
                            break
                assert rt.core._out.samples > 0 and "torch" not in sys.modules
                print("PCM samples", rt.core._out.samples, flush=True)
                await asyncio.sleep(7)
                assert rt.core._out is None and rt.local.process is None and not process.children()
                print("After unload RSS MiB", rss())
        finally:
            rt.close()
            assert not rt.thread.is_alive()


if __name__ == "__main__":
    asyncio.run(main())

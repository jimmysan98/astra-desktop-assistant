"""Measure repeated local speech across idle unload. No user history, devices or cloud."""
import asyncio
import hashlib
import logging
import math
import os
from pathlib import Path
import statistics
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
from astra_assistant.app import portable_core
from astra_assistant.app.runtime import Runtime

os.environ.update(ASTRA_OFFLINE="1", ASTRA_DEVICE="cpu", ASTRA_TTS="silero", ASTRA_LLM="local",
                  ASTRA_ALLOW_CLOUD="0", ASTRA_IDLE_SECONDS="2", ASTRA_PRELOAD_VOICE="0",
                  ASTRA_PRELOAD_CHAT="0", ASTRA_TORCH_THREADS="2")
os.environ.pop("ASTRA_SILERO_MODEL", None)
TEXT = "Сейчас 12:05."


def local_only(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        address = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if address not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("Only loopback is allowed")


class SilentOutput:
    def __init__(self, direction, rate):
        assert direction == "output"
        self.samplerate = rate
        self.pcm = bytearray()

    def start(self):
        pass

    def write(self, pcm):
        self.pcm.extend(pcm)

    def close(self):
        pass


def rss():
    proc = psutil.Process()
    return round(sum(p.memory_info().rss for p in [proc, *proc.children(recursive=True)]) / 2**20, 2)


async def measure(rt):
    async def speak(text):
        if "--without-cache" in sys.argv:
            rt.pipeline.tts.cache.clear()
        if rt.core._out:
            rt.core._out.pcm.clear()
        rt.handle({"type": "speak", "text": text, "voice": "xenia"}, b"")
        timing = await rt.turn
        assert timing.status == "ok" and rt.core._out.pcm
        return timing.total_ms, hashlib.sha256(rt.core._out.pcm).digest()

    cold, checksum = await speak(TEXT)
    print("new_ms", cold, "rss_mib", rss(), flush=True)
    values = []
    matches = 0
    for _ in range(20):
        ms, digest = await speak(TEXT)
        matches += digest == checksum
        values.append(ms)
    print("repeat_n", len(values), "p50_ms", round(statistics.median(values), 3),
          "p95_ms", sorted(values)[math.ceil(len(values) * .95) - 1], "identical", matches, flush=True)
    # The bank is independent of model use. Playing it should not renew the worker lease.
    for _ in range(7):
        await asyncio.sleep(.6)
        await speak("Слушаю.")
    print("bank_only_rss_mib", rss(), "child_count", len(psutil.Process().children()), flush=True)
    await asyncio.sleep(4)
    assert rt.local.process is None and rt.core._out is None and not psutil.Process().children()
    print("idle_rss_mib", rss(), flush=True)
    repeated, digest = await speak(TEXT)
    print("after_idle_ms", repeated, "identical", digest == checksum, "child_count",
          len(psutil.Process().children()), "rss_mib", rss(), flush=True)
    if "--without-cache" not in sys.argv:
        assert matches == 20 and digest == checksum
        assert rt.local.process is None and not psutil.Process().children()


if __name__ == "__main__":
    sys.addaudithook(local_only)
    logging.basicConfig(level=logging.WARNING)
    with TemporaryDirectory() as folder, patch.object(portable_core, "_wasapi", SilentOutput):
        os.environ["ASTRA_MEMORY_DB"] = str(Path(folder) / "test.sqlite")
        rt = Runtime(None, lambda *_: None)
        rt.start()
        try:
            asyncio.run_coroutine_threadsafe(measure(rt), rt.loop).result(timeout=120)
        finally:
            rt.close()
            assert not rt.thread.is_alive()

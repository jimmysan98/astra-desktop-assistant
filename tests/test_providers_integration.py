"""Exercise real loopback HTTP, MP3 decoder pipes and bundled Vosk, never cloud APIs."""

import asyncio
from contextlib import aclosing
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
from astra_assistant.app.providers.llm import StreamingLLM
from astra_assistant.app.providers.stt import SpeechRecognizer, _resample
from astra_assistant.app.providers.tts import SpeechSynthesizer, _decode_mp3

SAMPLE = ROOT / "resources/voices/jarvis-remaster/ru/greet_day.mp3"
VOSK = ROOT / "resources/vosk/vosk-model-small-ru-0.22"
SILERO = ROOT / "resources/models/v5_6_ru.pt"


@unittest.skipUnless(find_spec("aiohttp"), "Install aiohttp to test loopback HTTP")
class TestLoopback(unittest.IsolatedAsyncioTestCase):
    async def _roundtrip(self, backend: str, mode: str, cancel: bool = False):
        request = {}
        accepted = asyncio.Event()
        complete = asyncio.Event()
        first = "Привет"
        last = "!"
        if backend == "openai":
            start = 'data: {"choices":[{"delta":{"content":"Привет"}}]}\r\n\r\n'
            end = 'data: {"choices":[{"delta":{"content":"!"}}]}\r\n\r\ndata: [DONE]\r\n\r\n'
        else:
            start = '{"message":{"content":"Привет"},"done":false}\n'
            end = '{"message":{"content":"!"},"done":true}\n'

        async def handle(reader, writer):
            try:
                header = await reader.readuntil(b"\r\n\r\n")
                lines = header.decode("ascii").splitlines()
                request["path"] = lines[0].split()[1]
                headers = dict(line.split(": ", 1) for line in lines[1:] if line)
                body = await reader.readexactly(int(headers["Content-Length"]))
                request.update(json.loads(body))
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
                # Cut the first Cyrillic character in half, then pause after token 1.
                data = start.encode()
                cut = data.index(first.encode()) + 1
                writer.write(data[:cut])
                await writer.drain()
                await asyncio.sleep(0.01)
                writer.write(data[cut:])
                await writer.drain()
                if cancel:
                    request["closed"] = await reader.read() == b""
                else:
                    await accepted.wait()
                    writer.write(end.encode())
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
                complete.set()

        async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            settings = {
                "ASTRA_LLM": backend, "ASTRA_LLM_API_KEY": "", "ASTRA_ALLOW_CLOUD": "0",
                "ASTRA_LLM_BASE_URL": f"http://127.0.0.1:{port}",
                "ASTRA_LLM_MODEL_" + mode.upper(): "test-" + mode,
            }
            with patch.dict(os.environ, settings):
                async with aclosing(StreamingLLM().stream("привет", mode, ["запись"])) as stream:
                    self.assertEqual(await asyncio.wait_for(anext(stream), 10), first)
                    self.assertEqual(request["path"], "/chat/completions" if backend == "openai" else "/api/chat")
                    self.assertEqual(request["model"], "test-" + mode)
                    self.assertTrue(request["stream"])
                    self.assertEqual(request["messages"][-1]["content"], "привет")
                    self.assertIn("запись", request["messages"][-2]["content"])
                    if cancel:
                        pending = asyncio.create_task(anext(stream))
                        await asyncio.sleep(0)
                        pending.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(pending, 1)
                    else:
                        accepted.set()
                        self.assertEqual([token async for token in stream], [last])
                await asyncio.wait_for(complete.wait(), 3)
                if cancel:
                    self.assertTrue(request["closed"])

    async def test_sse_split_utf8(self):
        await self._roundtrip("openai", "code")

    async def test_ndjson_split_utf8(self):
        await self._roundtrip("ollama", "chat")

    async def test_sse_cancel_closes_socket(self):
        await self._roundtrip("openai", "task", cancel=True)

    async def test_ndjson_cancel_closes_socket(self):
        await self._roundtrip("ollama", "game", cancel=True)


@unittest.skipUnless(find_spec("imageio_ffmpeg") and SAMPLE.is_file(), "Missing imageio-ffmpeg or fixture")
class TestLocalAudio(unittest.IsolatedAsyncioTestCase):
    async def test_decode_while_receiving_and_cancel(self):
        release = asyncio.Event()
        src = SAMPLE.read_bytes()
        closed = asyncio.Event()

        async def pieces():
            try:
                for i in range(0, len(src), 517):
                    if i >= len(src) // 2:
                        await release.wait()
                    yield src[i:i + 517]
            finally:
                closed.set()

        async with aclosing(_decode_mp3(pieces())) as stream:
            first = await asyncio.wait_for(anext(stream), 10)
            self.assertEqual(first.sample_rate, 24000)
            self.assertLessEqual(len(first.pcm), 1920)
            self.assertFalse(release.is_set())
        await asyncio.wait_for(closed.wait(), 2)

    @unittest.skipUnless(find_spec("vosk") and (VOSK / "am/final.mdl").is_file(), "Missing Vosk or model")
    async def test_real_vosk_from_local_stream(self):
        async def pieces():
            src = SAMPLE.read_bytes()
            for i in range(0, len(src), 397):
                yield src[i:i + 397]

        chunks = [chunk async for chunk in _decode_mp3(pieces())]
        self.assertGreater(len(chunks), 1)
        pcm = b"".join(chunk.pcm for chunk in chunks)
        with patch.dict(os.environ, ASTRA_STT="vosk", ASTRA_VOSK_MODEL=str(VOSK)):
            result = await SpeechRecognizer().transcribe(pcm, 24000)
        self.assertIn("добрый день", result)


@unittest.skipUnless(find_spec("torch") and SILERO.is_file(), "Missing torch or local Silero v5_6_ru")
class TestLocalSilero(unittest.IsolatedAsyncioTestCase):
    async def test_real_voices_and_warmup_in_memory(self):
        with patch.dict(os.environ, ASTRA_DEVICE="cpu", ASTRA_ALLOW_CLOUD="0",
                        ASTRA_TTS="auto", ASTRA_SILERO_MODEL=str(SILERO), ASTRA_SILERO_SPEAKER="xenia"):
            tts = SpeechSynthesizer()
            await tts.warmup()
            with patch.object(tts, "_synthesize", side_effect=AssertionError("Expected cached speech")):
                for phrase in ("Готово.", "Слушаю."):
                    chunks = [part async for part in tts.synthesize_stream(phrase, "neutral", "auto")]
                    self.assertTrue(all(part.sample_rate == 24000 for part in chunks))
                    self.assertTrue(any(b"".join(part.pcm for part in chunks)))

            async def speak(text, mood):
                chunks = [part.pcm async for part in tts.synthesize_stream(text, mood, "xenia")]
                self.assertTrue(any(b"".join(chunks)))
                return b"".join(chunks)

            await speak("YouTube, Discord и Wi-Fi!", "happy")
            pcm = await speak("Сейчас 12:05.", "neutral")
            if find_spec("vosk") and (VOSK / "am/final.mdl").is_file():
                with patch.dict(os.environ, ASTRA_STT="vosk", ASTRA_VOSK_MODEL=str(VOSK)):
                    audio = await asyncio.to_thread(_resample, pcm, 24000)
                    transcript = await SpeechRecognizer().transcribe(audio)
                    self.assertIn("двенадцать часов пять минут", transcript)

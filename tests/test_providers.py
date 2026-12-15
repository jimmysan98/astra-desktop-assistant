"""Offline provider tests. No keys, device access, model downloads or remote I/O."""

import asyncio
from contextlib import aclosing
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.providers import build_providers
from astra_assistant.app.providers import llm, stt, tts
from astra_assistant.app.providers.memory import SQLiteMemory
from astra_assistant.app.providers.russian import normalize_russian


async def _collect(iterator):
    return [item async for item in iterator]


async def _lines(*items):
    for line in items:
        yield line.encode()


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "private" / "memory.db"
        override = patch.dict(os.environ, {
            "ASTRA_TTS": "auto", "ASTRA_STT": "auto", "ASTRA_DEVICE": "cpu",
            "ASTRA_ALLOW_CLOUD": "0", "ASTRA_LLM_API_KEY": "",
            "ASTRA_SILERO_MODEL": str(self.root / "v5_ru.pt"),
            "ASTRA_WHISPER_MODEL": str(self.root / "whisper"),
            "ASTRA_MEMORY_DB": str(self.db),
        })
        override.start()
        self.addCleanup(override.stop)

    def test_factory_is_lazy(self):
        with patch.object(tts.SpeechSynthesizer, "_load") as load, \
                patch.object(stt.SpeechRecognizer, "_load_whisper") as whisper, \
                patch("sqlite3.connect") as sql:
            self.assertEqual(len(build_providers()), 4)
            load.assert_not_called()
            whisper.assert_not_called()
            sql.assert_not_called()
            self.assertFalse(self.db.parent.exists())

    async def test_scoped_fts_persists_and_treats_input_as_text(self):
        memory = build_providers()[3]
        await memory.add("Любимый цвет синий", "user")
        await memory.add("Любимый цвет красный", "game")
        await memory.add(" ", "game")
        reopened = SQLiteMemory(self.db)
        self.assertEqual(await reopened.search('цВЕТ" OR *)', "user"), ["Любимый цвет синий"])
        self.assertEqual(await reopened.search("цвет", "game"), ["Любимый цвет красный"])
        self.assertEqual(await reopened.search("красный", "user"), [])
        self.assertEqual(await reopened.search("?", "game"), [])
        self.assertEqual(await reopened.search("синий", "user", limit=0), [])
        with self.assertRaises(ValueError):
            await memory.add("x", "other")
        with self.assertRaises(ValueError):
            await memory.search("x", "other")

    async def test_concurrent_memory_add_and_limit(self):
        memory = SQLiteMemory(self.db)
        await asyncio.gather(*(memory.add(f"Отчёт {i}", "user") for i in range(10)))
        result = await memory.search("отчёт", "user", limit=2)
        self.assertEqual(len(set(result)), 2)

    async def test_stt_validation_and_fallback(self):
        recognizer = stt.SpeechRecognizer()
        self.assertEqual(await recognizer.transcribe(b""), "")
        with self.assertRaises(ValueError):
            await recognizer.transcribe(b"x")
        with self.assertRaises(ValueError):
            await recognizer.transcribe(b"xx", 0)
        with patch.object(recognizer, "_load_whisper", side_effect=ImportError) as whisper, \
                patch.object(recognizer, "_recognize_vosk", return_value="фраза") as fallback:
            self.assertEqual(await recognizer.transcribe(b"\0\0"), "фраза")
            self.assertEqual(await recognizer.transcribe(b"\0\0"), "фраза")
            self.assertEqual(whisper.call_count, 1)
            self.assertEqual(fallback.call_count, 2)

    async def test_stt_missing_local_files_and_dependency(self):
        with patch.dict(os.environ, ASTRA_STT="whisper"):
            with self.assertRaisesRegex(RuntimeError, "ASTRA_WHISPER_MODEL"):
                await stt.SpeechRecognizer().transcribe(b"\0\0")
        with patch.dict(sys.modules, {"vosk": None}):
            with self.assertRaises(ModuleNotFoundError):
                await stt.SpeechRecognizer().transcribe(b"\0\0")

    def test_whisper_local_only_and_cuda_admission(self):
        path = self.root / "whisper"
        path.mkdir()
        for name in ("model.bin", "config.json"):
            (path / name).touch()
        module = Mock()
        with patch.dict(sys.modules, faster_whisper=module), patch.dict(os.environ, ASTRA_DEVICE="auto"):
            with patch.object(stt, "cuda_has_room", return_value=False):
                with self.assertRaises(FileNotFoundError):
                    stt.SpeechRecognizer()._load_whisper()
                module.WhisperModel.assert_not_called()
                (path / "tokenizer.json").touch()
                stt.SpeechRecognizer()._load_whisper()
                module.WhisperModel.assert_called_with(str(path), device="cpu", compute_type="int8",
                                                       local_files_only=True)
            with patch.object(stt, "cuda_has_room", return_value=True):
                stt.SpeechRecognizer()._load_whisper()
                module.WhisperModel.assert_called_with(str(path), device="cuda", compute_type="float16",
                                                       local_files_only=True)

    def test_numbers_and_stress(self):
        self.assertEqual(normalize_russian("Астра, включи 21%."), "+астра, включ+и двадцать один процент.")
        self.assertEqual(normalize_russian("2002, 5%, -12,05"), "две тысячи два, пять процентов, минус двенадцать целых пять сотых")
        self.assertEqual(normalize_russian("за́мок зам+ок"), "з+амок зам+ок")
        self.assertEqual(normalize_russian("зам+ок", silero=False), "замо́к")
        self.assertEqual(normalize_russian("007"), "ноль ноль семь")

    def test_times_units_and_mixed_words(self):
        self.assertEqual(normalize_russian("08:02"), "восемь часов две минуты")
        self.assertEqual(normalize_russian("21:01:12"), "двадцать один час одна минута двенадцать секунд")
        self.assertEqual(normalize_russian("12:00"), "двенадцать часов ровно")
        self.assertEqual(normalize_russian("31°C, 2,5ГБ, 11%, 21 ms"),
                         "тридцать один градус, две целых пять десятых гигабайта, одиннадцать процентов, двадцать одна миллисекунда")
        self.assertEqual(normalize_russian("YouTube, Discord, Wi-Fi и Windows11"),
                         "ютуб, дискорд, вай фай и виндоус одиннадцать")
        self.assertEqual(normalize_russian("YouTube", silero=False), "YouTube")
        self.assertNotRegex(normalize_russian("CPU GPU, Python, C++, C# и QWERTY"), "[a-zA-Z]")

    async def test_absent_model_does_not_send_text_to_edge(self):
        with patch.object(tts, "_edge") as edge:
            with self.assertRaisesRegex(RuntimeError, "ASTRA_SILERO_MODEL"):
                await _collect(tts.SpeechSynthesizer().synthesize_stream("Привет", "happy", "xenia"))
            with patch.dict(os.environ, ASTRA_TTS="edge"):
                with self.assertRaisesRegex(RuntimeError, "ASTRA_ALLOW_CLOUD"):
                    await _collect(tts.SpeechSynthesizer().synthesize_stream("Привет", "happy", "xenia"))
            edge.assert_not_called()

    async def test_warmup_is_local_only_and_cache_is_reused(self):
        provider = tts.SpeechSynthesizer()
        with patch.dict(os.environ, ASTRA_ALLOW_CLOUD="1"), \
                patch.object(tts, "_edge") as edge, \
                patch.object(provider, "_synthesize", return_value=(b"\x01\0", 24000)) as synth:
            await provider.warmup()
            synth.assert_not_called()
            (self.root / "v5_ru.pt").touch()
            await provider.warmup()
            for phrase in ("Готово.", "Слушаю."):
                chunks = await _collect(provider.synthesize_stream(phrase, "neutral", "auto"))
                self.assertEqual(chunks, [PcmChunk(b"\x01\0", 24000)])
            self.assertEqual(synth.call_count, 2)
            synth.side_effect = ImportError("missing torch")
            with self.assertRaisesRegex(RuntimeError, "silero"):
                await provider.warmup("xenia")
            edge.assert_not_called()

    def test_silero_prefer_v56_then_v5_and_four_threads(self):
        models = self.root / "resources" / "models"
        models.mkdir(parents=True)
        (models / "v5_ru.pt").touch()
        torch = Mock()
        with patch.object(sys, "_MEIPASS", str(self.root), create=True), \
                patch.dict(os.environ, ASTRA_SILERO_MODEL="", ASTRA_TORCH_THREADS="4"), \
                patch.dict(sys.modules, torch=torch):
            self.assertEqual(tts._silero_path(), models / "v5_ru.pt")
            (models / "v5_6_ru.pt").touch()
            tts.SpeechSynthesizer()._load("silero")
            torch.package.PackageImporter.assert_called_once_with(str(models / "v5_6_ru.pt"))
            torch.set_num_threads.assert_called_once_with(min(4, os.cpu_count() or 1))

    async def test_local_synthesis_bounds_pcm_and_runs_off_loop(self):
        loop_thread = threading.get_ident()
        chunks = []

        def generate(backend, clause, emotion, voice):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            self.assertEqual((backend, emotion, voice), ("silero", "happy", "xenia"))
            self.assertLessEqual(len(clause), 140)
            chunks.append(clause)
            return b"\x01\x00" * 1500, 24000

        provider = tts.SpeechSynthesizer()
        with patch.object(provider, "_synthesize", side_effect=generate):
            out = await _collect(provider.synthesize_stream("фраза " * 55, "happy", "xenia"))
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b"".join(c.pcm for c in out), b"\x01\x00" * (1500 * len(chunks)))
        self.assertTrue(all(c.sample_rate == 24000 and len(c.pcm) <= 1920 for c in out))

    async def test_lru_does_not_cache_personal_or_partial_speech(self):
        provider = tts.SpeechSynthesizer()
        provider._cache_entries = 2
        with patch.object(provider, "_synthesize", return_value=(b"\0\0" * 1600, 24000)) as generate:
            for phrase in ("Да", "Нет", "Да", "Готово", "Нет", "мой ответ", "мой ответ"):
                await _collect(provider.synthesize_stream(phrase, "neutral", "xenia"))
            self.assertEqual(generate.call_count, 6)
            self.assertEqual(len(provider._cache), 2)
            async with aclosing(provider.synthesize_stream("Слушаю", "happy", "xenia")) as stream:
                await anext(stream)
            self.assertNotIn(("Слушаю", "happy", "xenia"), provider._cache)
            provider._cache_phrase_bytes = 2
            await _collect(provider.synthesize_stream("Слушаю", "happy", "xenia"))
            self.assertNotIn(("Слушаю", "happy", "xenia"), provider._cache)

    async def test_cancellation_does_not_wait_for_local_inference(self):
        started, finish = threading.Event(), threading.Event()

        def inference(*args):
            started.set()
            finish.wait(timeout=5)
            return b"\0\0", 24000

        provider = tts.SpeechSynthesizer()
        with patch.object(provider, "_synthesize", side_effect=inference):
            task = asyncio.create_task(_collect(provider.synthesize_stream("Да", "neutral", "baya")))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=0.5)
                self.assertFalse(provider._cache)
            finally:
                finish.set()

    async def test_no_replay_on_failure_after_first_pcm(self):
        calls = []

        async def faulty(backend, *args):
            calls.append(backend)
            yield PcmChunk(b"\0\0", 24000)
            raise RuntimeError("interrupted")

        provider = tts.SpeechSynthesizer()
        with patch.dict(os.environ, ASTRA_ALLOW_CLOUD="1"), patch.object(provider, "_stream", faulty):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                await _collect(provider.synthesize_stream("Да", "neutral", "xenia"))
        self.assertEqual(calls, ["silero"])
        self.assertFalse(provider._cache)

    async def test_multiline_sse_and_incomplete_stream(self):
        events = _lines(": ping\r\n", 'data: {"choices":\r\n', 'data: [{"delta":{"content":"да"}}]}\r\n',
                        "\r\n", "data: [DONE]\r\n", "\r\n")
        self.assertEqual(await _collect(llm._tokens(events, True)), ["да"])
        with self.assertRaisesRegex(RuntimeError, "unexpectedly"):
            await _collect(llm._tokens(_lines('{"message":{"content":"hi"}}\n'), False))
        with self.assertRaisesRegex(RuntimeError, "stream error"):
            await _collect(llm._tokens(_lines('{"error":"private text"}\n'), False))

    async def test_refuse_external_by_default_and_invalid_mode(self):
        with patch.dict(os.environ, ASTRA_LLM="ollama", ASTRA_LLM_BASE_URL="https://example.org"):
            with self.assertRaisesRegex(ValueError, "ASTRA_ALLOW_CLOUD"):
                await _collect(llm.StreamingLLM().stream("x", "game", []))
            with self.assertRaises(ValueError):
                await _collect(llm.StreamingLLM().stream("x", "other", []))

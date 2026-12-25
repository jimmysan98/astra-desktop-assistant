"""Clause-level local synthesis, with an explicitly enabled streaming Edge fallback."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing
from html import escape
import os
from pathlib import Path
import re
import subprocess
from threading import Lock

from ..contracts import PcmChunk
from ._settings import allow_cloud, cuda_has_room, resource_path
from .russian import normalize_russian


_SYSTEM_PHRASES = frozenset({
    "да", "нет", "готово", "готова", "выполнено", "слушаю", "поняла", "хорошо",
    "принято", "открываю", "запускаю", "включаю", "выключаю", "секунду",
    "я здесь", "я слушаю", "я на связи", "не расслышала", "повторите, пожалуйста",
})
_SPEAKERS = {"aidar", "baya", "kseniya", "xenia", "eugene"}
_EDGE_PROSODY = {
    "happy": ("+8%", "+12Hz"), "sad": ("-10%", "-8Hz"),
    "angry": ("+10%", "-4Hz"), "surprised": ("+5%", "+16Hz"),
}
_SILERO_PROSODY = {
    "happy": ("105%", "+5%"), "sad": ("92%", "-6%"),
    "angry": ("108%", "-3%"), "surprised": ("104%", "+9%"),
}
_HAS_CYRILLIC_RE = re.compile(r"[а-яё]", re.I)
_SILERO_EXTRA_WORDS = {
    "ctrl": "контрол", "alt": "альт", "shift": "шифт", "tab": "таб",
    "enter": "энтер", "esc": "эскейп", "escape": "эскейп", "backspace": "бэкспейс",
    "delete": "делит", "space": "пробел", "home": "хоум", "end": "энд",
    "pageup": "пейдж ап", "pagedown": "пейдж даун", "vscode": "ви эс код",
    "notepad": "блокнот", "whatsapp": "вотсап", "viber": "вайбер",
    "kujira": "куджира", "url": "адрес",
}
_SILERO_EXTRA_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])(" + "|".join(_SILERO_EXTRA_WORDS) + r")(?![A-Za-zА-Яа-яЁё])",
    re.I,
)
_SILERO_ALLOWED_RE = re.compile(r"[^А-Яа-яЁё\x00\s.,!?;:—–\-()]+")
_VALID_STRESS_RE = re.compile(r"(?<!\+)\+(?=[аеёиоуыэюяАЕЁИОУЫЭЮЯ])")


def sanitize_for_silero(text: str) -> str:
    """Turn arbitrary LLM markdown/math/shortcuts/emoji text into safe Russian for Silero v5."""
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    # Strip markdown fenced code blocks' fences while keeping short code readable.
    s = re.sub(r"```[a-zA-Z0-9_+-]*\n?", " ", s)
    s = s.replace("```", " ")
    # Markdown links [label](url) -> label; raw URLs -> "ссылка".
    s = re.sub(r"\[([^\]]+)\]\((?:https?://|www\.)[^)]+\)", r"\1", s, flags=re.I)
    s = re.sub(r"https?://\S+", "ссылка", s, flags=re.I)
    # Strip leading markdown headings, blockquotes, and list bullets per line.
    s = re.sub(r"(?m)^\s*(?:#{1,6}\s+|>\s*|[-*•●◦▪]+\s+)", "", s)
    # Protect C++ before replacing '+' operators.
    s = re.sub(r"(?<![A-Za-z0-9])c\+\+(?![A-Za-z0-9])", "си плюс плюс", s, flags=re.I)
    # Expand math operators & keyboard chord '+' before stripping markdown symbols.
    s = re.sub(r"(\d)\s*[*×·]\s*(\d)", r"\1 умножить на \2", s)
    s = re.sub(r"(\d)\s*[÷/]\s*(\d)", r"\1 разделить на \2", s)
    s = re.sub(r"(\d)\s*\^\s*(\d)", r"\1 в степени \2", s)
    s = re.sub(r"(\d)\s*=\s*(\d)", r"\1 равно \2", s)
    s = re.sub(r"(\d)\s*\+\s*(\d)", r"\1 плюс \2", s)
    s = re.sub(r"(?<=[A-Za-zА-Яа-яЁё0-9])\s*\+\s*(?=[A-Za-zА-Яа-яЁё0-9])", " плюс ", s)
    s = _SILERO_EXTRA_RE.sub(lambda m: _SILERO_EXTRA_WORDS[m.group(1).lower()], s)
    # Strip markdown emphasis/code/symbol syntax that crashes Silero's emphasis or '^' parser.
    s = re.sub(r"[*`#~_^]+", " ", s)
    s = normalize_russian(s, silero=True)
    # Preserve only valid Silero '+vowel' stress markers; remove stray '+' and non-Cyrillic symbols/emoji.
    s = _VALID_STRESS_RE.sub("\x00", s)
    s = _SILERO_ALLOWED_RE.sub(" ", s)
    s = s.replace("\x00", "+")
    s = re.sub(r"([.!?])\1+", r"\1", s)
    return " ".join(s.split())


def _has_speakable_silero(text: str) -> bool:
    return bool(_HAS_CYRILLIC_RE.search(sanitize_for_silero(text)))


def is_system_phrase(text: str) -> bool:
    return text.casefold().rstrip(".!?") in _SYSTEM_PHRASES


def _clauses(text: str) -> Iterator[str]:
    # Both local generators materialize a whole phrase. Bound latency on long input.
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        while len(sentence) > 140:
            cut = sentence.rfind(" ", 0, 141)
            cut = cut if cut > 0 else 140
            yield sentence[:cut]
            sentence = sentence[cut:].lstrip()
        if sentence:
            yield sentence


def _chunks(pcm: bytes, rate: int) -> Iterator[PcmChunk]:
    size = 2 * (rate // 25)  # 40 ms mono s16le
    for offset in range(0, len(pcm), size):
        yield PcmChunk(pcm[offset:offset + size], rate)


def _silero_path() -> Path:
    path = resource_path("ASTRA_SILERO_MODEL", "models/v5_6_ru.pt")
    if not os.getenv("ASTRA_SILERO_MODEL") and not path.is_file():
        return path.with_name("v5_ru.pt")
    return path


def _open_decoder() -> subprocess.Popen:
    # On Windows even asyncio's subprocess factory calls CreateProcess on
    # the event loop. Keep both startup and blocking pipe I/O in workers.
    from imageio_ffmpeg import get_ffmpeg_exe

    return subprocess.Popen([
        get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
        "-probesize", "1024", "-analyzeduration", "0", "-f", "mp3", "-i", "pipe:0",
        "-f", "s16le", "-ac", "1", "-ar", "24000", "-flush_packets", "1", "pipe:1",
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _close_decoder(process: subprocess.Popen) -> None:
    with process:
        if process.poll() is None:
            process.kill()


async def _decode_mp3(audio: AsyncIterator[bytes]) -> AsyncIterator[PcmChunk]:
    """One decoder per stream. Drain output concurrently so neither pipe stalls."""
    opening = asyncio.create_task(asyncio.to_thread(_open_decoder))
    try:
        process = await asyncio.shield(opening)
    except asyncio.CancelledError:
        # The OS may still be starting FFmpeg after the turn was cancelled.
        def close_late(task):
            if not task.cancelled() and not task.exception():
                asyncio.get_running_loop().run_in_executor(None, _close_decoder, task.result())

        opening.add_done_callback(close_late)
        raise

    def write(data: bytes) -> None:
        process.stdin.write(data)
        process.stdin.flush()

    async def feed() -> None:
        try:
            async for data in audio:
                await asyncio.to_thread(write, data)
        finally:
            await asyncio.to_thread(process.stdin.close)

    feeder = asyncio.create_task(feed())
    try:
        tail = b""
        while data := await asyncio.to_thread(process.stdout.read1, 1920):
            data = tail + data
            size = len(data) & ~1
            tail = data[size:]
            if size:
                yield PcmChunk(data[:size], 24000)
        await feeder
        if await asyncio.to_thread(process.wait) or tail:
            raise RuntimeError("Invalid MP3 stream from Edge TTS")
    finally:
        feeder.cancel()
        await asyncio.to_thread(_close_decoder, process)
        await asyncio.gather(feeder, return_exceptions=True)


async def _edge(text: str, emotion: str, voice: str) -> AsyncIterator[PcmChunk]:
    if not allow_cloud():
        raise RuntimeError("Edge TTS requires ASTRA_ALLOW_CLOUD=1")
    edge_tts = await asyncio.to_thread(__import__, "edge_tts")
    speaker = voice if voice.endswith("Neural") else "ru-RU-SvetlanaNeural"
    rate, pitch = _EDGE_PROSODY.get(emotion, ("+0%", "+0Hz"))
    client = edge_tts.Communicate(text, speaker, rate=rate, pitch=pitch,
                                  connect_timeout=5, receive_timeout=20)

    async def audio() -> AsyncIterator[bytes]:
        async with aclosing(client.stream()) as stream:
            async for item in stream:
                if item["type"] == "audio" and item["data"]:
                    yield item["data"]

    async with aclosing(audio()) as source, aclosing(_decode_mp3(source)) as stream:
        async for chunk in stream:
            yield chunk


class SpeechSynthesizer:
    _cache_entries = 16
    _cache_phrase_bytes = 384 * 1024

    def __init__(self) -> None:
        self._backend = os.getenv("ASTRA_TTS", "auto").lower()
        self._device = os.getenv("ASTRA_DEVICE", "auto").lower()
        self._models = {}
        self._lock = Lock()
        self._cache: OrderedDict[tuple[str, ...], tuple[PcmChunk, ...]] = OrderedDict()

    def release(self):
        # Keep the small phrase cache independently of the heavy model.
        with self._lock:
            self._models.clear()

    def _load(self, backend: str):
        if backend == "silero":
            path = _silero_path()
            if not path.is_file():
                raise FileNotFoundError("Set ASTRA_SILERO_MODEL to a local v5_6_ru.pt or v5_ru.pt")
            import torch

            threads = int(os.getenv("ASTRA_TORCH_THREADS", "2"))
            torch.set_num_threads(max(1, min(threads, os.cpu_count() or 1)))
            model = torch.package.PackageImporter(str(path)).load_pickle("tts_models", "model")
            model.to(torch.device("cpu"))
            return model

        path = resource_path("ASTRA_CHATTERBOX_MODEL", "models/chatterbox")
        if not (path / "conds.pt").is_file():
            raise FileNotFoundError("Set ASTRA_CHATTERBOX_MODEL to a local multilingual checkpoint with conds.pt")
        if self._device == "cpu" or not cuda_has_room(5):
            raise RuntimeError("Chatterbox requires CUDA with at least 6 GiB total and 5 GiB free")
        # Some multilingual tokenizers optionally fetch a Chinese dictionary even
        # when synthesizing Russian. Ensure Hugging Face is offline before import.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from huggingface_hub.constants import HF_HUB_OFFLINE

        if not HF_HUB_OFFLINE:
            raise RuntimeError("Restart with HF_HUB_OFFLINE=1 for local Chatterbox")
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS

        return ChatterboxMultilingualTTS.from_local(str(path), device="cuda")

    def _synthesize(self, backend: str, text: str, emotion: str, voice: str) -> tuple[bytes, int]:
        with self._lock:
            if backend not in self._models:
                self._models[backend] = self._load(backend)
            model = self._models[backend]
            import torch

            with torch.inference_mode():
                if backend == "silero":
                    speaker = voice if voice in _SPEAKERS else os.getenv("ASTRA_SILERO_SPEAKER", "xenia")
                    rate = 24000
                    if emotion in _SILERO_PROSODY:
                        speed, pitch = _SILERO_PROSODY[emotion]
                        ssml = (f'<speak><prosody rate="{speed}" pitch="{pitch}">'
                                f'{escape(text)}</prosody></speak>')
                        audio = model.apply_tts(ssml_text=ssml, speaker=speaker, sample_rate=rate)
                    else:
                        audio = model.apply_tts(text=text, speaker=speaker, sample_rate=rate)
                else:
                    intensity = {"happy": 0.65, "sad": 0.3, "angry": 0.75, "surprised": 0.8}
                    rate = model.sr
                    audio = model.generate(text=text, language_id="ru",
                                           exaggeration=intensity.get(emotion, 0.5))
                pcm = audio.detach().reshape(-1).float().clamp(-1, 1).mul(32767).round().short()
                return pcm.cpu().numpy().astype("<i2", copy=False).tobytes(), rate

    def _backends(self) -> list[str]:
        if self._backend not in {"auto", "silero", "chatterbox", "edge"}:
            raise ValueError("ASTRA_TTS must be auto, silero, chatterbox or edge")
        if self._backend != "auto":
            return [self._backend]
        choices = ["silero"] if self._device == "cpu" else ["chatterbox", "silero"]
        if allow_cloud():
            choices.append("edge")
        return choices

    def _local_files(self) -> list[str]:
        choices = []
        for backend in self._backends():
            if backend == "silero" and _silero_path().is_file():
                choices.append(backend)
            if backend == "chatterbox":
                path = resource_path("ASTRA_CHATTERBOX_MODEL", "models/chatterbox")
                if (path / "conds.pt").is_file():
                    choices.append(backend)
        return choices

    async def warmup(self, voice: str = "auto") -> None:
        """Prime only installed local models. No playback or remote fallback."""
        local = await asyncio.to_thread(self._local_files)
        if local:
            for phrase in ("Готово.", "Слушаю."):
                async for _ in self._render(phrase, "neutral", voice, local):
                    pass

    async def _stream(self, backend: str, text: str, emotion: str, voice: str) -> AsyncIterator[PcmChunk]:
        if backend == "silero":
            text = sanitize_for_silero(text)
        else:
            text = normalize_russian(text, silero=False)
        if backend == "edge":
            async with aclosing(_edge(text, emotion, voice)) as stream:
                async for chunk in stream:
                    yield chunk
            return
        for clause in _clauses(text):
            if backend == "silero" and not _HAS_CYRILLIC_RE.search(clause):
                continue
            try:
                pcm, rate = await asyncio.to_thread(self._synthesize, backend, clause, emotion, voice)
            except (ValueError, KeyError):
                if backend != "silero":
                    raise
                plain = " ".join(re.sub(r"[^А-Яа-яЁё ]+", " ", clause).split())
                if not _HAS_CYRILLIC_RE.search(plain):
                    continue
                try:
                    pcm, rate = await asyncio.to_thread(self._synthesize, backend, plain, "neutral", voice)
                except (ValueError, KeyError):
                    continue
            if not pcm:
                raise RuntimeError("Local TTS returned no audio")
            for chunk in _chunks(pcm, rate):
                yield chunk

    async def synthesize_stream(self, text: str, emotion: str, voice: str) -> AsyncIterator[PcmChunk]:
        text = text.strip()
        if not text:
            return
        if self._backend == "edge" and not allow_cloud():
            raise RuntimeError("Edge TTS requires ASTRA_ALLOW_CLOUD=1")
        async with aclosing(self._render(text, emotion, voice, self._backends())) as rendered:
            async for chunk in rendered:
                yield chunk

    async def _render(self, text: str, emotion: str, voice: str,
                      backends: list[str]) -> AsyncIterator[PcmChunk]:
        key = (text, emotion, voice)
        if key in self._cache:
            self._cache.move_to_end(key)
            for chunk in self._cache[key]:
                await asyncio.sleep(0)
                yield chunk
            return

        cacheable = is_system_phrase(text)
        pending, emitted = [], 0
        failures = []
        for backend in backends:
            if backend == "silero" and not _has_speakable_silero(text):
                return
            try:
                async with aclosing(self._stream(backend, text, emotion, voice)) as stream:
                    async for chunk in stream:
                        emitted += len(chunk.pcm)
                        if cacheable and emitted <= self._cache_phrase_bytes:
                            pending.append(chunk)
                        await asyncio.sleep(0)
                        yield chunk
                if not emitted:
                    if backend == "silero":
                        return
                    raise RuntimeError("No PCM received")
            except Exception as exc:
                if emitted:
                    # Switching after playback starts would repeat part of the reply.
                    raise
                if self._backend != "auto":
                    raise
                failures.append(f"{backend} ({type(exc).__name__})")
                continue
            if pending and emitted <= self._cache_phrase_bytes:
                self._cache[key] = tuple(pending)
                if len(self._cache) > self._cache_entries:
                    self._cache.popitem(last=False)
            return
        raise RuntimeError("TTS unavailable. Check ASTRA_SILERO_MODEL or ASTRA_CHATTERBOX_MODEL. "
                           + ", ".join(failures))

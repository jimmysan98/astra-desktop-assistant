"""Per-user, per-provider consent. Keys cross the WebView bridge in one direction only."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import aclosing
import asyncio
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import threading

from .action_targets import LAUNCH_REPLIES
from .config import USER_CONFIG_FILE, RESOURCES_DIR
from .contracts import PcmChunk
from .providers._settings import allow_cloud
from .providers.fish_audio import FishAudio, FishError, MODEL_ID, catalog
from .providers.tts import is_system_phrase

LOCAL = ("auto", "aidar", "baya", "kseniya", "xenia", "eugene")
PROMPTS = {"Готово.": "done", "Слушаю.": "ready", "Привет!": "hi", "Это Астра.": "astra",
           "Привет, я Астра.": "preview",
           **{text: "launch-" + action for action, text in LAUNCH_REPLIES.items()}}
SERVICES = {"fish": "ASTRA_FISH_KEY", "elevenlabs": "ASTRA_ELEVENLABS_KEY"}


def sync_wake_only(core, enabled):
    """Keep playback interruption policy in sync with the chosen speech mode."""
    setter = getattr(core, "set_wake_only", None)
    if callable(setter):
        setter(enabled)
    elif hasattr(core, "wake_only"):
        core.wake_only = enabled


def split_voice(voice):
    if voice in LOCAL:
        return "local", voice
    if isinstance(voice, str):
        provider, _, ref = voice.partition(":")
        if provider == "fish" and MODEL_ID.fullmatch(ref):
            return provider, ref
        if provider == "elevenlabs" and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", ref):
            if ref.lower() not in LOCAL and not ref.endswith("Neural"):
                return provider, ref
    raise ValueError("Неизвестный голос")


def offline():
    return os.getenv("ASTRA_OFFLINE", "").strip().lower() in {"1", "true", "yes", "on"}


class VoiceAccess:
    def __init__(self, root=None):
        self.root = Path(root or USER_CONFIG_FILE.parent)
        self.lock = threading.RLock()

    def _path(self, service):
        if service not in SERVICES:
            raise ValueError("Неизвестный сервис")
        return self.root / (service + ".dpapi")

    def _get(self, service):
        path = self._path(service)
        if not path.exists():
            key = os.getenv(SERVICES[service], "")
            return key, bool(key and allow_cloud())
        import win32crypt
        try:
            value = json.loads(win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1])
            return value["key"], value["enabled"] is True
        except Exception:
            return "", False

    def status(self):
        result = {"offline": offline()}
        with self.lock:
            for name in SERVICES:
                key, enabled = self._get(name)
                result[name] = {"saved": bool(key), "enabled": enabled and not offline()}
        return result

    def change(self, service, enabled, key="", forget=False):
        with self.lock:
            path = self._path(service)
            if type(enabled) is not bool or type(forget) is not bool or not isinstance(key, str):
                raise ValueError("Проверьте параметры подключения.")
            if forget:
                enabled, key = False, ""
            elif enabled and offline():
                raise ValueError("Облачные голоса отключены при автономном запуске.")
            else:
                key = key.strip() or self._get(service)[0]
                if enabled and not key:
                    raise ValueError("Введите API-ключ.")
                if key and not re.fullmatch(r"[!-~]{1,1024}", key):
                    raise ValueError("Ключ должен быть одной строкой без пробелов.")
            import win32crypt
            # Keep explicit opt-out even if a key is present in the environment.
            payload = json.dumps({"key": key, "enabled": enabled}).encode()
            blob = win32crypt.CryptProtectData(payload, "Astra " + service, None, None, None, 1)
            self.root.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.root, delete=False) as tmp:
                tmp.write(blob)
            try:
                Path(tmp.name).replace(path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
            return self.status()

    def require(self, service):
        with self.lock:
            if offline():
                raise ValueError("Автономный запуск. Выберите локальный голос.")
            key, enabled = self._get(service)
            if not key or not enabled:
                raise ValueError("Добавьте ключ и разрешите доступ к сервису.")
            return key

    def validate(self, voice):
        service, _ = split_voice(voice)
        if service != "local":
            self.require(service)
        return voice

    def effective(self, voice):
        try:
            return self.validate(voice)
        except ValueError:
            return "xenia"

    async def search(self, title, page, mine):
        try:
            key = self.require("fish")
        except ValueError as exc:
            return {"error": str(exc)}
        try:
            return await catalog(key, title, page, mine)
        except FishError as exc:
            return {"error": str(exc)}
        except Exception:
            pass
        return {"error": "Не удалось получить каталог Fish Audio. Проверьте подключение."}


class _LocalAudioCache:
    """Session-only LRU. Store only complete, short local syntheses."""
    max_bytes = 2 * 1024 * 1024
    max_phrase = 256 * 1024
    max_entries = 32

    def __init__(self):
        self.entries = OrderedDict()
        self.size = 0

    def lookup(self, key):
        if key not in self.entries:
            return None
        self.entries.move_to_end(key)
        return self.entries[key][0]

    def put(self, key, chunks, size):
        if not chunks or size > min(self.max_bytes, self.max_phrase):
            return
        if key in self.entries:
            self.size -= self.entries.pop(key)[1]
        self.entries[key] = (tuple(chunks), size)
        self.size += size
        while len(self.entries) > self.max_entries or self.size > self.max_bytes:
            self.size -= self.entries.popitem(last=False)[1][1]

    def clear(self):
        self.entries.clear()
        self.size = 0


class VoiceRouter:
    def __init__(self, local, access):
        self.local, self.access = local, access
        self.cache = _LocalAudioCache()

    async def warmup(self, voice):
        voice = self.access.effective(voice)
        if voice in LOCAL:
            await self.local.warmup(voice)

    async def synthesize_stream(self, text, emotion, voice):
        service, ref = split_voice(voice)
        key = None
        if service == "local":
            if len(text) <= 80 and (
                text in PROMPTS or is_system_phrase(text) or
                re.fullmatch(r"Сейчас (?:[01][0-9]|2[0-3]):[0-5][0-9]\.", text)
            ):
                key = (ref, emotion, text)
                cached = self.cache.lookup(key)
                if cached is not None:
                    for chunk in cached:
                        yield chunk
                    return
            if (ref != "auto" and text in PROMPTS and emotion == "neutral"
                    and os.getenv("ASTRA_TTS", "auto") in {"auto", "silero"}
                    and not os.getenv("ASTRA_SILERO_MODEL")):
                path = RESOURCES_DIR / "prompts" / f"{ref}-{PROMPTS[text]}.pcm"
                try:
                    pcm = await asyncio.to_thread(path.read_bytes)
                except OSError:
                    pcm = b""
                if pcm and len(pcm) % 2 == 0:
                    chunks = [PcmChunk(pcm[i:i+960], 24000) for i in range(0, len(pcm), 960)]
                    for chunk in chunks:
                        yield chunk
                    self.cache.put(key, chunks, len(pcm))
                    return
            provider = self.local
        else:
            api_key = self.access.require(service)
            if service == "fish":
                provider = FishAudio(api_key, ref)
            else:
                from .providers.elevenlabs_ws import ElevenLabsWSProvider
                # The provider-specific consent above is independent of LLM settings.
                provider = ElevenLabsWSProvider(api_key, ref, require_cloud_opt_in=False)
        pending = []
        size = 0
        async with aclosing(provider.synthesize_stream(text, emotion, ref)) as stream:
            async for chunk in stream:
                if key is not None:
                    size += len(chunk.pcm)
                    if size <= self.cache.max_phrase and len(pending) < 256:
                        pending.append(chunk)
                    else:
                        pending.clear()
                        key = None
                yield chunk
        if key is not None:
            self.cache.put(key, pending, size)

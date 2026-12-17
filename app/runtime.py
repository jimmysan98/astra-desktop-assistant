"""Own the streaming loop for the lifetime of the desktop bridge."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
import json
import logging
import os
from pathlib import Path
import secrets
import threading
from time import perf_counter
import uuid

from .config import RESOURCES_DIR, config
from .pipeline import Pipeline
from .providers.memory import SQLiteMemory

log = logging.getLogger("astra.runtime")


class Runtime:
    def __init__(self, native, on_system_event, *, mcp_servers=None):
        os.environ.setdefault("ASTRA_TORCH_THREADS", "2")
        for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
            os.environ.setdefault(key, os.getenv("ASTRA_TORCH_THREADS", "2"))
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        from .mcp_manager import MCPManager
        self.mcp = MCPManager(mcp_servers)
        self.native = native
        if native is None:
            from .portable_core import PortableCore
            log.warning("astra_core v1 unavailable, using exclusive Python WASAPI compatibility mode")
            from .live_stt import use_live_vosk
            self.core = PortableCore()
            self.core.live_vosk = use_live_vosk()
        else:
            self.core = native
        self.on_system_event = on_system_event
        from .inference import LocalInference
        idle_seconds = max(1, int(os.getenv("ASTRA_IDLE_SECONDS", "60")))
        self.local = LocalInference(idle_seconds=idle_seconds)
        from .voice_access import VoiceAccess, VoiceRouter
        self.access = VoiceAccess()
        memory = SQLiteMemory()
        stt, tts = self.local, VoiceRouter(self.local, self.access)
        from .assistant_services import AssistantServices
        self.services = AssistantServices()
        if hasattr(self.core, "set_speech_pause"):
            self.core.set_speech_pause(self.services.profile["pause_ms"])
        if not self.native:
            self.core.microphone = self.services.profile["microphone"]
            self.core.wake_only = self.services.profile["wake_only"]
        self.pipeline = Pipeline(self.core, stt, tts, self.services, memory,
                                 fast_path=self.services.action, services=self.services)
        self.token = secrets.token_urlsafe(32)
        self.started = Future()
        self.turn = self.turn_id = self.epoch = None
        self.active_voice = ""
        self.tasks = set()
        self.mic_warmup = None
        self._output_idle = None
        self._output_timeout = min(3, idle_seconds)
        self.capture_lock = threading.RLock()
        self.capture_error = ""
        self._closing = threading.Event()
        self._listening_generation = 0
        self._recognition = None
        self.thread = threading.Thread(name="Astra streaming", daemon=True, target=self._worker)

    def start(self):
        self.thread.start()
        self.url = self.started.result(timeout=10)

    def _worker(self):
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            if not self.started.done():
                self.started.set_exception(exc)
            else:
                log.exception("Streaming service stopped")

    async def _serve(self):
        self.loop = asyncio.get_running_loop()
        self.exit = asyncio.Event()
        if self.native:
            url = self.core.start_hub(self.token)
        else:
            url = await self.core.open(self.token, self.handle)
        self.started.set_result(url)
        warm = asyncio.create_task(self._warmup())
        try:
            if self.native:
                while not self.exit.is_set():
                    raw, pcm = await asyncio.to_thread(self.core.read_event)
                    event = json.loads(raw)
                    if event["type"] == "shutdown":
                        break
                    self.handle(event, pcm)
            else:
                await self.exit.wait()
        finally:
            if self._output_idle:
                self._output_idle.cancel()
            self._cancel_dialogue()
            warm.cancel()
            pending = [warm, *self.tasks]
            if self.mic_warmup is not None:
                self.mic_warmup.cancel()
                pending.append(self.mic_warmup)
            await asyncio.gather(*pending, return_exceptions=True)
            await self.services.aclose()
            self.pipeline.tts.cache.clear()
            await self.local.close(shutdown=True)
            await self.mcp.aclose()
            if not self.native:
                await self.core.close()

    async def _warmup(self, microphone=False):
        if (microphone or os.getenv("ASTRA_PRELOAD_VOICE") == "1") and hasattr(self.pipeline.tts, "warmup"):
            try:
                await self.pipeline.tts.warmup(config.voice_id)
                log.info("Offline voice ready")
            except Exception as exc:
                log.warning("Voice warmup failed (%s)", type(exc).__name__)

    def _turn_finished(self, task):
        self.tasks.discard(task)
        if self.tasks or self.exit.is_set() or self.native:
            return
        if self._output_idle:
            self._output_idle.cancel()
        self._output_idle = self.loop.call_later(self._output_timeout, self._release_output)

    def _release_output(self):
        self._output_idle = None
        if not self.tasks and not self.exit.is_set():
            self.loop.create_task(asyncio.to_thread(self.core.release_output, self.epoch))

    def _cancel(self):
        if self.epoch is not None:
            self.core.cancel_playback(self.epoch)
        if self.turn and not self.turn.done() and not self.turn.cancelling():
            self.turn.cancel()

    def revoke_voice(self, provider):
        def stop_if_active():
            if self.active_voice.startswith(provider + ":"):
                self._cancel()
        self.loop.call_soon_threadsafe(stop_if_active)

    def _accepting_turns(self):
        return (not self._closing.is_set() and self.started.done()
                and not self.started.cancelled() and self.started.exception() is None
                and not self.loop.is_closed())

    def _cancel_dialogue(self):
        if self._recognition and not self._recognition.done():
            self._recognition.cancel()
        self._cancel()

    def cancel_dialogue(self):
        # Resolve the current turn on the loop, behind any already queued submit().
        if self._accepting_turns():
            try:
                self.loop.call_soon_threadsafe(self._cancel_dialogue)
            except RuntimeError:
                if not self.loop.is_closed():
                    raise

    async def _recognize_address(self, msg, pcm, generation):
        thread_id = msg.get("thread_id", self.services.thread_id)
        started = perf_counter()
        self.pipeline.emit("mic.state", running=True, message="Распознаю речь…")
        try:
            transcript = msg.get("transcript")
            if transcript is None:
                text = await self.local.transcribe(pcm, 16000)
            else:
                try:
                    text = await asyncio.wrap_future(transcript)
                except Exception:
                    text = await self.local.transcribe(pcm, 16000)
            if (generation != self._listening_generation or not self.core.capture_running()
                    or thread_id != self.services.thread_id):
                return
            if not self.services.accepts_speech(text):
                self.pipeline.emit("mic.state", running=True, message="Жду обращения по имени")
                return
            self.pipeline.emit("mic.state", running=True, message="Слушаю")
            self.handle({"type": "speech", "text": text, "thread_id": thread_id, "vad_ms": msg.get("vad_ms"),
                         "stt_ms": round((perf_counter() - started)*1000, 3)}, b"")
        except Exception:
            if generation == self._listening_generation:
                self.pipeline.emit("mic.state", running=True, message="Не удалось распознать речь")

    def handle(self, msg, pcm):
        if self.exit.is_set() or self._closing.is_set():
            return
        kind = msg["type"]
        if kind in {"tray", "hotkey"}:
            self.loop.run_in_executor(None, self.on_system_event, kind)
        elif kind == "speech.start":
            self._prime_mic()
        elif kind == "mic.level":
            if not self.core.capture_running():
                return
            self.pipeline.emit("mic.level", level=msg["level"], speech=msg["speech"])
        elif kind == "audio.error":
            self.pipeline.emit("mic.state", message="Микрофон отключён", running=False)
            self.pipeline.emit("warning", message=msg["message"])
        elif kind == "turn.cancel":
            if self.turn_id == msg.get("id"):
                self._cancel()
        elif kind == "barge_in":
            if self.epoch == msg.get("epoch") and not self.services.profile["wake_only"]:
                self._cancel()
        elif kind in {"chat.send", "speech", "speak"}:
            if kind == "speech" and not self.core.capture_running():
                return
            thread_id = msg.get("thread_id", self.services.thread_id)
            turn_id = msg.get("id") or uuid.uuid4().hex
            speak_only = kind == "speak"

            def cancelled_before_start():
                self.pipeline.emit("voice.done" if speak_only else "chat.done",
                                   id=turn_id, text="", cancelled=True)

            if thread_id != self.services.thread_id:
                cancelled_before_start()
                return
            if self._recognition and not self._recognition.done() and self._recognition is not asyncio.current_task():
                self._recognition.cancel()
            if kind == "speech" and pcm and self.services.profile["wake_only"]:
                self._recognition = self.loop.create_task(self._recognize_address(
                    {**msg, "thread_id": thread_id}, pcm, self._listening_generation))
                self.tasks.add(self._recognition)
                self._recognition.add_done_callback(self._turn_finished)
                return
            if self._output_idle:
                self._output_idle.cancel()
                self._output_idle = None
            self._cancel()
            self.turn_id = turn_id
            self.epoch = epoch = self.core.begin_playback()
            self.active_voice = voice = msg.get("voice") or self.access.effective(config.voice_id)
            started = False

            async def run_turn():
                nonlocal started
                started = True
                return await self.pipeline.run(
                    turn_id, epoch, text=msg.get("text", ""), pcm=pcm, thread_id=thread_id,
                    transcript=msg.get("transcript") if kind == "speech" else None,
                    recognized_ms=msg.get("stt_ms", 0) if kind == "speech" and not pcm else None,
                    vad_ms=msg.get("vad_ms"), mode=msg.get("mode", config.mode),
                    voice=voice, speak_only=speak_only,
                    launch=msg.get("launch") if speak_only else None,
                )

            def finished(task):
                self._turn_finished(task)
                # A task cancelled before its first step cannot run Pipeline's
                # CancelledError handler. The UI still needs one terminal event.
                if task.cancelled() and not started:
                    cancelled_before_start()

            self.turn = asyncio.create_task(run_turn())
            self.tasks.add(self.turn)
            self.turn.add_done_callback(finished)

    def submit(self, text, voice=None, *, speak_only=False, launch=None):
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 8192:
            raise ValueError("Expected 1..8192 UTF-8 bytes")
        if not self._accepting_turns():
            raise RuntimeError("Ядро не запущено или остановлено.")
        turn_id = uuid.uuid4().hex
        msg = {"type": "speak" if speak_only else "chat.send", "text": text,
               "voice": voice, "id": turn_id, "thread_id": self.services.thread_id}
        if launch is not None:
            msg["launch"] = launch
        self.loop.call_soon_threadsafe(self.handle, msg, b"")
        return {"queued": True, "id": turn_id}

    def _prime_mic(self):
        if (self.exit.is_set() or self._closing.is_set() or not self.core.capture_running()
                or not self.services.profile["volume"] or self.local.process is not None):
            return
        if self.mic_warmup is None or self.mic_warmup.done():
            self.mic_warmup = self.loop.create_task(self._warmup(microphone=True))

    def capture(self, enabled):
        with self.capture_lock:
            self.capture_error = ""
            if enabled and (self._closing.is_set() or not self.thread.is_alive()
                            or not self.started.done() or self.loop.is_closed() or self.exit.is_set()):
                self.capture_error = "Ядро остановлено."
                return False
            try:
                if not enabled:
                    self._listening_generation += 1
                    self.core.stop_audio_capture()
                    stopped = not self.core.capture_running()
                    if stopped and self.thread.is_alive() and not self._closing.is_set():
                        self.pipeline.emit("mic.state", running=False, message="Микрофон выключен")
                    return stopped
                if self.core.capture_running():
                    return True
                if self.native and not os.getenv("ORT_DYLIB_PATH"):
                    import onnxruntime
                    dll = Path(onnxruntime.__file__).parent / "capi" / "onnxruntime.dll"
                    if not dll.is_file():
                        raise FileNotFoundError("Не найдена библиотека ONNX Runtime")
                    os.environ["ORT_DYLIB_PATH"] = str(dll.resolve())
                model = RESOURCES_DIR / "silero" / "silero_vad.onnx"
                self.core.configure_capture(str(model), os.getenv("ASTRA_WAKE_MODEL") or None)
                if self.core.start_audio_capture():
                    if self._closing.is_set():
                        self.core.stop_audio_capture()
                        return False
                    if self.native:
                        self.loop.call_soon_threadsafe(self._prime_mic)
                    self.pipeline.emit("mic.state", running=True, message="Слушаю")
                    return True
                self.capture_error = self.core.audio_error()
            except Exception as exc:
                self.capture_error = str(exc)
                if enabled and self.core.capture_running():
                    self.core.stop_audio_capture()
            return False

    def close(self):
        first = not self._closing.is_set()
        self._closing.set()
        with self.capture_lock:
            if not self.thread.is_alive():
                return
            if first and not self.loop.is_closed():
                self._listening_generation += 1
                self.loop.call_soon_threadsafe(self.exit.set)
                if self.native:
                    self.core.stop_audio_capture()
                    self.core.stop_hub()
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=5)

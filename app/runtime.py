"""Own the streaming loop for the lifetime of the desktop bridge."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from contextlib import nullcontext, suppress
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
_PC_STATE_INIT_LOCK = threading.Lock()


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
        from .voice_access import VoiceAccess, VoiceRouter, sync_wake_only
        self.access = VoiceAccess()
        memory = SQLiteMemory()
        stt, tts = self.local, VoiceRouter(self.local, self.access)
        from .assistant_services import AssistantServices
        self.services = AssistantServices()
        self.local.keep_warm = lambda: self.core.capture_running() and self.services.profile["volume"] > 0
        if hasattr(self.core, "set_speech_pause"):
            self.core.set_speech_pause(self.services.profile["pause_ms"])
        sync_wake_only(self.core, self.services.profile["wake_only"])
        if not self.native:
            self.core.microphone = self.services.profile["microphone"]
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
        self._native_speech = None
        self._speech_pc_seq = None
        self._recognition = None
        self._speech_turn = None
        self._pc_stop_state = self._new_pc_state()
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
            self._cancel_dialogue(shutdown=True)
            warm.cancel()
            pending = [warm, *self.tasks]
            if self.mic_warmup is not None:
                self.mic_warmup.cancel()
                pending.append(self.mic_warmup)
            await asyncio.gather(*pending, return_exceptions=True)
            if self._native_speech is not None:
                await asyncio.to_thread(self._native_speech.close)
                self._native_speech = None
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

    def _cancel(self, *, next_turn=False):
        self._interrupt_pc(next_turn)
        if self.epoch is not None:
            self.core.cancel_playback(self.epoch)
        if self.turn and not self.turn.done() and not self.turn.cancelling():
            # The next request can reach history lookup before the old task finishes closing.
            self.pipeline.remember_interrupted(self.epoch)
            self.turn.cancel()

    def revoke_voice(self, provider):
        def stop_if_active():
            if self.active_voice.startswith(provider + ":"):
                self._cancel()
        self.loop.call_soon_threadsafe(stop_if_active)

    @staticmethod
    def _new_pc_state():
        return {"lock": threading.Lock(), "seq": 0, "queued": {}, "pending": {}, "starting": {}}

    def _pc_state(self):
        state = getattr(self, "_pc_stop_state", None)
        if state is None:
            with _PC_STATE_INIT_LOCK:
                state = getattr(self, "_pc_stop_state", None)
                if state is None:
                    state = self._new_pc_state()
                    self._pc_stop_state = state
        return state

    def _is_pc_message(self, kind, text, files=()):
        if kind not in {"chat.send", "speech"} or files or not isinstance(text, str) or not text.strip():
            return False
        services = getattr(self, "services", None)
        if not services or not hasattr(services, "addressed") or not hasattr(services, "pc_query"):
            return False
        lock = getattr(services, "lock", None)
        with (lock if lock is not None else nullcontext()):
            _, line = services.addressed(text)
            return services.pc_query(line) is not None

    def _pc_stop_seq(self):
        state = self._pc_state()
        with state["lock"]:
            return state["seq"]

    def _pc_stop_cancelled(self, seq):
        state = self._pc_state()
        with state["lock"]:
            return seq < state["seq"]

    def _cancel_pc_tasks(self, tasks):
        loop = getattr(self, "loop", None)
        if not tasks or loop is None or loop.is_closed():
            return

        def cancel_all():
            for task in tasks:
                if not task.done():
                    task.cancel()

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            cancel_all()
        else:
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(cancel_all)

    def _interrupt_pc(self, next_turn):
        # A new utterance cancels a running action and its review, but the
        # utterance itself may contain the answer to a question we just asked.
        pc = self.services.pc
        if next_turn and hasattr(pc, "interrupt"):
            return pc.interrupt()
        return pc.stop()

    def stop_pc(self, *, next_turn=False):
        """Fence active and queued work. Explicit Stop also forgets dialogue state."""
        state = self._pc_state()
        with state["lock"]:
            state["seq"] += 1
            stop_seq = state["seq"]
            queued = [tid for tid, qseq in state["queued"].items() if qseq < stop_seq]
            for tid in queued:
                state["queued"].pop(tid, None)
            pending = [task for task, pseq in state["pending"].items() if pseq < stop_seq]
            for task in pending:
                state["pending"].pop(task, None)
            starting = [tid for tid, sseq in state["starting"].items() if sseq < stop_seq]
            for tid in starting:
                state["starting"].pop(tid, None)
        stopped = bool(self._interrupt_pc(next_turn))
        if pending:
            self._cancel_pc_tasks(pending)
        return bool(stopped or queued or pending or starting)

    def _accepting_turns(self):
        started = getattr(self, "started", None)
        loop = getattr(self, "loop", None)
        return (not self._closing.is_set()
                and (started is None or (started.done() and not started.cancelled() and started.exception() is None))
                and loop is not None and not loop.is_closed())

    def _cancel_dialogue(self, stop_seq=None, *, shutdown=False):
        # The callback runs on the event loop, potentially after the caller
        # has already submitted another command. Never cancel a newer turn.
        state = self._pc_state()
        with state["lock"]:
            fence = state["seq"] if stop_seq is None else stop_seq
            turn_seq = state["queued"].get(self.turn_id, getattr(self, "_turn_stop_seq", -1))
        if (self._recognition and not self._recognition.done()
                and (shutdown or getattr(self, "_recognition_seq", -1) < fence)):
            self._recognition.cancel()
        if shutdown or turn_seq < fence:
            self._cancel()

    def cancel_dialogue(self):
        # Revoke any active PC review and queued PC commands synchronously before loop teardown.
        self.stop_pc()
        # Resolve the current turn on the loop, behind any already queued submit().
        if self._accepting_turns():
            try:
                self.loop.call_soon_threadsafe(self._cancel_dialogue, self._pc_stop_seq())
            except RuntimeError:
                if not self.loop.is_closed():
                    raise

    def _has_pending_review(self, thread_id=None):
        pc = getattr(getattr(self, "services", None), "pc", None)
        check = getattr(pc, "has_pending_review", None)
        return callable(check) and bool(check(thread_id))

    def _clarification_token(self, thread_id):
        current = getattr(getattr(self.services, "pc", None), "clarification_token", None)
        return current(thread_id) if callable(current) else None

    def _renew_playback_epoch(self, turn_id):
        if self.turn_id != turn_id:
            return None
        self.epoch = self.core.begin_playback()
        return self.epoch

    async def _resolve_voice_review(self, msg, pcm, generation):
        thread_id = msg.get("thread_id", self.services.thread_id)
        token = msg.get("review_token")
        if (generation != self._listening_generation or not self.core.capture_running()
                or thread_id != self.services.thread_id or not token):
            return
        started = perf_counter()
        text = msg.get("text", "")
        if not text and pcm:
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
            except Exception:
                if generation == self._listening_generation and self.core.capture_running():
                    self.pipeline.emit("mic.state", running=True, message="Не удалось распознать речь")
                return
            finally:
                if generation == self._listening_generation and self.core.capture_running():
                    self.pipeline.emit("mic.state", running=True, message="Слушаю")
        if (generation != self._listening_generation or not self.core.capture_running()
                or thread_id != self.services.thread_id or not (text or "").strip()):
            return
        strict_called, line = self.services.review_address(text)
        if not strict_called and self.services._addressed_other_assistant(text):
            return
        if (token != self.services.pc.review_token(thread_id)
                or msg.get("pc_stop_seq") != self._pc_stop_seq()):
            # A click can consume the prompt while "stop" is being spoken.
            # Never approve a later prompt, but still stop the current action.
            if self.services.voice_stop(line):
                self.stop_pc()
            return
        wake_only = bool(self.services.profile.get("wake_only", False))
        outcome = self.services.pc.try_voice_resolve_review(
            thread_id, line, allow_approve=(not wake_only or strict_called) and msg["review_at_onset"],
            expected_token=token,
        )
        if outcome is not None:
            status_map = {
                "approved": "Подтверждено голосом.",
                "remembered": "Разрешено и запомнено голосом.",
                "started": "Автозадача подтверждена голосом.",
                "denied": "Отменено голосом.",
            }
            if self.turn_id:
                self.pipeline.emit("pc.status", id=self.turn_id, message=status_map.get(outcome, "Подтверждено голосом."))
            return
        if token != self.services.pc.review_token(thread_id):
            return
        if not self.services.accepts_speech(text):
            if wake_only and self.core.capture_running():
                self.pipeline.emit("mic.state", running=True, message="Жду обращения по имени",
                                   wake_name=self.services.profile["wake_name"])
            return
        if self.services.voice_stop(line):
            self.stop_pc()
            return
        if not self.services.replaces_review(line):
            self.pipeline.emit("mic.state", running=True, message="Ожидаю подтверждения или отмены.")
            return
        # Only a distinct new request is allowed to supersede the review.
        self.stop_pc(next_turn=True)
        stt_ms = msg.get("stt_ms")
        if stt_ms is None:
            stt_ms = round((perf_counter() - started) * 1000, 3)
        self.handle({
            "type": "speech",
            "text": text,
            "thread_id": thread_id,
            "vad_ms": msg.get("vad_ms"),
            "stt_ms": stt_ms,
            "pc_stop_seq": self._pc_stop_seq(),
        }, b"")

    async def _recognize_address(self, msg, pcm, generation):
        thread_id = msg.get("thread_id", self.services.thread_id)
        pc_revision = msg.get("pc_revision", getattr(self.services, "pc_revision", None))
        if (generation != self._listening_generation or not self.core.capture_running()
                or thread_id != self.services.thread_id):
            return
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
                self.pipeline.emit("mic.state", running=True, message="Жду обращения по имени",
                                   wake_name=self.services.profile["wake_name"])
                return
            self.pipeline.emit("mic.state", running=True, message="Слушаю")
            self.handle({"type": "speech", "text": text, "thread_id": thread_id, "vad_ms": msg.get("vad_ms"),
                         "stt_ms": round((perf_counter() - started)*1000, 3),
                         "onset_review": msg.get("onset_review"),
                         "onset_clarification": msg.get("onset_clarification"),
                         "pc_revision": pc_revision,
                         "pc_stop_seq": msg.get("pc_stop_seq", self._pc_stop_seq())}, b"")
        except Exception:
            if generation == self._listening_generation and self.core.capture_running():
                self.pipeline.emit("mic.state", running=True, message="Не удалось распознать речь")

    def _close_live_speech(self):
        live = getattr(self, "_native_speech", None)
        if live is not None:
            self._native_speech = None
            self.loop.run_in_executor(None, live.close)

    def _feed_live_speech(self, kind, msg, pcm):
        # Speculation is optional. A broken worker must not take down the
        # event loop or deprive the buffered recognizer of the final audio.
        try:
            if kind == "speech.start" and self._native_speech is not None:
                self._native_speech.reset()
            elif kind == "mic.level":
                if pcm and self._native_speech is None:
                    from .live_stt import NativeSpeech
                    self._native_speech = NativeSpeech()
                if self._native_speech is not None:
                    self._native_speech.feed(msg.get("offset"), pcm)
            elif kind == "speech" and self._native_speech is not None:
                return dict(msg, transcript=self._native_speech.finish(pcm))
        except Exception as exc:
            log.warning("Using buffered speech recognition (%s)", type(exc).__name__)
            self._close_live_speech()
        return msg

    def handle(self, msg, pcm):
        if self.exit.is_set() or self._closing.is_set():
            tid = msg.get("id")
            if tid:
                state = self._pc_state()
                with state["lock"]:
                    state["queued"].pop(tid, None)
            return
        kind = msg["type"]
        if kind in {"speech.start", "mic.level", "speech", "barge_in"} and "stream_id" in msg:
            if (msg["stream_id"] != self._listening_generation
                    or not self.core.capture_running()):
                return
            # Native read_event() attaches a PCM delta to a meter tick. Never
            # forward these bytes, speculative words or stream IDs to a WebView.
            if self.native and getattr(self, "_streaming_stt", True):
                msg = self._feed_live_speech(kind, msg, pcm)
        if kind in {"tray", "hotkey"}:
            self.loop.run_in_executor(None, self.on_system_event, kind)
        elif kind == "speech.start":
            # A stop during dictation also revokes the as-yet unrecognized
            # PC command. Account only for our own interruption below.
            seq = self._pc_stop_seq()
            review_id = getattr(self.services, "thread_id", None)
            self._speech_clarification_token = self._clarification_token(review_id)
            self._speech_pc_revision = getattr(self.services, "pc_revision", None)
            self._speech_review_token = (self.services.pc.review_token(review_id)
                                         if self._has_pending_review(review_id) else None)
            # Keep an active _review() alive so the user can approve, select a
            # window, or cancel by voice; in wake-only mode wait for address check.
            if (not self.services.profile.get("wake_only", False)
                    and not self._has_pending_review(getattr(self.services, "thread_id", None))):
                self.stop_pc(next_turn=True)
                # A cold synthesizer may not have submitted its first block yet.
                # Revoke its output now so it cannot talk over the new utterance.
                if getattr(self, "epoch", None) is not None and self.turn and not self.turn.done():
                    self.core.cancel_playback(self.epoch)
                seq = self._pc_stop_seq()
            self._speech_pc_seq = seq
            self._prime_mic()
        elif kind == "mic.level":
            if not self.core.capture_running():
                return
            self.pipeline.emit("mic.level", level=msg["level"], speech=msg["speech"])
        elif kind == "audio.error":
            if msg.get("source") == "playback":
                self.pipeline.emit("warning", message=msg["message"])
                return
            if "stream_id" in msg and msg["stream_id"] != self._listening_generation:
                return
            self._listening_generation += 1
            if getattr(getattr(self.services, "pc", None), "live", None) is not None:
                self.services.pc.live.hands_free = False
            self._stop_listening(self._speech_turn)
            self.pipeline.emit("mic.state", message="Микрофон отключён", running=False)
            self.pipeline.emit("warning", message=msg["message"])
        elif kind == "turn.cancel":
            if self.turn_id == msg.get("id"):
                self._cancel()
        elif kind == "barge_in":
            if self.epoch == msg.get("epoch") and not self.services.profile["wake_only"]:
                if self._has_pending_review(getattr(self.services, "thread_id", None)):
                    # Even if the last prompt block has already been queued, its
                    # epoch was cancelled in the audio engine. Renew for the reply.
                    self._interrupted_review_epoch = self.epoch
                else:
                    self._cancel(next_turn=True)
        elif kind in {"chat.send", "speech", "speak"}:
            turn_id = msg.get("id") or uuid.uuid4().hex
            state = self._pc_state()
            with state["lock"]:
                current_pc_seq = state["seq"]
            if kind == "speech" and not self.core.capture_running():
                with state["lock"]:
                    state["queued"].pop(turn_id, None)
                return
            thread_id = msg.get("thread_id", self.services.thread_id)
            speak_only = kind == "speak"
            files = msg.get("files") if kind == "chat.send" and msg.get("files") else ()
            text = msg.get("text", "")
            is_pc = self._is_pc_message(kind, text, files)
            pc_stop_seq = msg.get("pc_stop_seq", current_pc_seq)
            onset_review = msg.get("onset_review")
            onset_clarification = msg.get("onset_clarification")
            pc_revision = msg.get("pc_revision", getattr(self.services, "pc_revision", None))
            start_seq = None
            if kind == "speech" and "pc_stop_seq" not in msg:
                start_seq = getattr(self, "_speech_pc_seq", None)
                self._speech_pc_seq = None
                if start_seq is not None:
                    pc_revision = getattr(self, "_speech_pc_revision", pc_revision)
                    onset_review = getattr(self, "_speech_review_token", None)
                    onset_clarification = getattr(self, "_speech_clarification_token", None)
                    self._speech_review_token = None
                    self._speech_clarification_token = None
                    pc_stop_seq = min(start_seq, current_pc_seq)
            done_emitted = False

            def cancelled_before_start():
                nonlocal done_emitted
                if done_emitted:
                    return
                done_emitted = True
                self.pipeline.emit("voice.done" if speak_only else "chat.done",
                                   id=turn_id, text="", cancelled=True)

            if thread_id != self.services.thread_id:
                with state["lock"]:
                    state["queued"].pop(turn_id, None)
                cancelled_before_start()
                return
            if is_pc and pc_stop_seq < current_pc_seq:
                with state["lock"]:
                    state["queued"].pop(turn_id, None)
                cancelled_before_start()
                return
            if self._recognition and not self._recognition.done() and self._recognition is not asyncio.current_task():
                self._recognition.cancel()
            if kind == "speech" and (onset_review or self._has_pending_review(thread_id)):
                token = onset_review or self.services.pc.review_token(thread_id)
                # A new unrelated utterance may replace a manual review. Its
                # contents cannot approve a review that opened during speech.
                review_at_onset = onset_review is not None and onset_review == token
                self._recognition_seq = pc_stop_seq
                self._recognition = self.loop.create_task(self._resolve_voice_review(
                    {**msg, "thread_id": thread_id, "pc_stop_seq": pc_stop_seq, "review_token": token,
                     "review_at_onset": review_at_onset},
                    pcm, self._listening_generation))
                self.tasks.add(self._recognition)
                self._recognition.add_done_callback(self._turn_finished)
                return
            if kind == "speech" and pcm and self.services.profile["wake_only"]:
                self._recognition_seq = pc_stop_seq
                self._recognition = self.loop.create_task(self._recognize_address(
                    {**msg, "thread_id": thread_id, "pc_stop_seq": pc_stop_seq,
                     "onset_review": onset_review, "onset_clarification": onset_clarification,
                     "pc_revision": pc_revision},
                    pcm, self._listening_generation))
                self.tasks.add(self._recognition)
                self._recognition.add_done_callback(self._turn_finished)
                return
            if self._output_idle:
                self._output_idle.cancel()
                self._output_idle = None
            self._cancel(next_turn=not speak_only and not files)
            current = asyncio.current_task()
            previous = tuple(
                task for task in self.tasks
                if task is not self._recognition and task is not current and not task.done()
            )
            self.turn_id = turn_id
            self._turn_stop_seq = pc_stop_seq
            self.epoch = epoch = self.core.begin_playback()
            self.active_voice = voice = msg.get("voice") or self.access.effective(config.voice_id)
            started = False
            speech_gen = self._listening_generation if kind == "speech" else None

            async def run_turn():
                nonlocal started
                me = asyncio.current_task()
                try:
                    for prev in previous:
                        if not prev.done():
                            try:
                                await asyncio.shield(prev)
                            except BaseException:
                                if me.cancelling():
                                    raise
                    if thread_id != self.services.thread_id:
                        cancelled_before_start()
                        return None
                    if speech_gen is not None and (
                            speech_gen != self._listening_generation or not self.core.capture_running()):
                        return None
                    with state["lock"]:
                        state["pending"].pop(me, None)
                        if is_pc and pc_stop_seq < state["seq"]:
                            pc_revoked = True
                        else:
                            pc_revoked = False
                            if is_pc:
                                state["starting"][turn_id] = pc_stop_seq
                    if pc_revoked:
                        cancelled_before_start()
                        return None
                    started = True
                    return await self.pipeline.run(
                        turn_id, epoch, text=text, pcm=pcm, thread_id=thread_id,
                        transcript=msg.get("transcript") if kind == "speech" else None,
                        recognized_ms=msg.get("stt_ms", 0) if kind == "speech" and not pcm else None,
                        vad_ms=msg.get("vad_ms"), mode=msg.get("mode", config.mode),
                        voice=voice, speak_only=speak_only,
                        launch=msg.get("launch") if speak_only else None,
                        pc_cancelled=lambda: (self._pc_stop_cancelled(pc_stop_seq)
                                              or pc_revision != getattr(self.services, "pc_revision", None)),
                        renew_epoch=lambda: self._renew_playback_epoch(turn_id),
                        **({"onset_clarification": onset_clarification,
                            "review_interrupted": lambda e: getattr(self, "_interrupted_review_epoch", None) == e}
                           if kind == "speech" else {}),
                        **({"files": files} if files else {}),
                    )
                finally:
                    with state["lock"]:
                        state["pending"].pop(me, None)
                        state["starting"].pop(turn_id, None)

            def finished(task):
                with state["lock"]:
                    state["pending"].pop(task, None)
                    state["starting"].pop(turn_id, None)
                self._turn_finished(task)
                # A task cancelled before its first step cannot run Pipeline's
                # CancelledError handler. The UI still needs one terminal event.
                if task.cancelled() and not started:
                    cancelled_before_start()

            task = asyncio.create_task(run_turn())
            with state["lock"]:
                state["queued"].pop(turn_id, None)
                if is_pc:
                    if pc_stop_seq < state["seq"]:
                        task.cancel()
                    else:
                        state["pending"][task] = pc_stop_seq
            self.turn = task
            self._speech_turn = task if kind == "speech" else None
            self.tasks.add(task)
            task.add_done_callback(finished)

    def submit(self, text, voice=None, *, speak_only=False, launch=None, files=(), turn_id=None, mode=None):
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > 8192:
            raise ValueError("Expected 1..8192 UTF-8 bytes")
        if not self._accepting_turns():
            raise RuntimeError("Ядро не запущено или остановлено.")
        turn_id = turn_id or uuid.uuid4().hex
        kind = "speak" if speak_only else "chat.send"
        msg = {"type": kind, "text": text,
               "voice": voice, "id": turn_id, "thread_id": self.services.thread_id}
        if files:
            msg.update(files=files, mode=mode)
        if launch is not None:
            msg["launch"] = launch
        is_pc = self._is_pc_message(kind, text, files)
        state = self._pc_state()
        with state["lock"]:
            seq = state["seq"]
            msg["pc_stop_seq"] = seq
            if is_pc:
                state["queued"][turn_id] = seq
        try:
            self.loop.call_soon_threadsafe(self.handle, msg, b"")
        except Exception:
            if is_pc:
                with state["lock"]:
                    state["queued"].pop(turn_id, None)
            raise
        return {"queued": True, "id": turn_id}

    def _prime_mic(self):
        if (self.exit.is_set() or self._closing.is_set() or not self.core.capture_running()
                or not self.services.profile["volume"] or self.local.process is not None):
            return
        if self.mic_warmup is None or self.mic_warmup.done():
            self.mic_warmup = self.loop.create_task(self._warmup(microphone=True))

    def _stop_listening(self, turn):
        self._speech_pc_seq = None
        self._speech_review_token = None
        self._speech_clarification_token = None
        # A new capture session must not approve a previous speaker's request.
        leave = getattr(getattr(self.services, "pc", None), "leave_edit_dialogue", None)
        if callable(leave):
            leave(self.services.thread_id, voice_only=True)
        self._close_live_speech()
        if self._recognition and not self._recognition.done():
            self._recognition.cancel()
        if turn and self.turn is turn and not turn.done():
            self._cancel()

    def capture(self, enabled, *, microphone=None):
        with self.capture_lock:
            self.capture_error = ""
            if enabled and (self._closing.is_set() or not self.thread.is_alive()
                            or not self.started.done() or self.loop.is_closed() or self.exit.is_set()):
                self.capture_error = "Ядро остановлено."
                return False
            try:
                if not enabled:
                    self._listening_generation += 1
                    if getattr(getattr(self.services, "pc", None), "live", None) is not None:
                        self.services.pc.live.hands_free = False
                    turn = self._speech_turn
                    if self._accepting_turns():
                        self.loop.call_soon_threadsafe(self._stop_listening, turn)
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
                wake = os.getenv("ASTRA_WAKE_MODEL") or None
                if self.native and callable(getattr(self.core, "audio_inputs", None)):
                    # A live switch is tested before committing the new profile.
                    name = self.services.profile["microphone"] if microphone is None else microphone
                    from .live_stt import use_live_vosk
                    self._streaming_stt = getattr(self.core, "LIVE_STT", False) is True and use_live_vosk()
                    if getattr(self.core, "LIVE_STT", False) is True:
                        self.core.configure_capture(str(model), wake, name, self._listening_generation)
                    else:
                        self.core.configure_capture(str(model), wake, name)
                elif getattr(self.core, "CAPTURE_GENERATIONS", False) is True:
                    self.core.configure_capture(str(model), wake, stream_id=self._listening_generation)
                else:
                    self.core.configure_capture(str(model), wake)
                if self.core.start_audio_capture():
                    if self._closing.is_set():
                        self.core.stop_audio_capture()
                        return False
                    live_desktop = getattr(getattr(self.services, "pc", None), "live", None)
                    if live_desktop is not None:
                        live_desktop.hands_free = not self.services.profile.get("wake_only", False)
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
        self.services.pc.stop()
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

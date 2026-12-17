"""One cancellable response. No browser audio, model credentials or microphone I/O."""
from __future__ import annotations

import asyncio
from contextlib import aclosing
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import logging
import re
import threading
from time import perf_counter
from typing import Any, Callable

from .action_targets import CommandLaunch
from .contracts import LLMRouter, MemoryStore, STTProvider, TTSProvider
from .providers.ru_commands import parse_volume
from .providers.fish_audio import FishError

log = logging.getLogger("astra.pipeline")
MODES = ("chat", "task", "code", "game")
EMOTIONS = {"neutral", "happy", "angry", "sad", "surprised"}
GESTURES = {"none", "wave"}


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


@dataclass
class Timings:
    id: str
    status: str = "error"
    vad_ms: float | None = None
    stt_ms: float | None = None
    fast_path_ms: float | None = None
    llm_ttft_ms: float | None = None
    tts_ttfa_ms: float | None = None
    total_ms: float | None = None
    elapsed_ms: float | None = None


class CueParser:
    """Preserve normal brackets. Hold only prefixes of supported control tags."""
    pending = ""

    def feed(self, delta: str, final: bool = False):
        text, self.pending = self.pending + delta, ""
        while text:
            before, bracket, tail = text.partition("[")
            if before:
                yield "text", before
            if not bracket:
                break
            key, close, rest = tail.partition("]")
            if not close and len(key) < 48 and any(
                marker.startswith(key) or key.startswith(marker)
                for marker in ("emotion:", "gesture:")
            ):
                if not final:
                    self.pending = "[" + tail
                elif ":" not in key:
                    yield "text", "[" + tail
                break
            kind, sep, value = key.partition(":")
            if close and sep and kind in ("emotion", "gesture"):
                if value in (EMOTIONS if kind == "emotion" else GESTURES):
                    yield kind, value
                text = rest
            else:
                yield "text", "["
                text = tail


class Clauses:
    def __init__(self):
        self.buffer = ""
        self.first = True

    def feed(self, delta: str, final: bool = False):
        self.buffer += delta
        while self.buffer:
            limit = 72 if self.first else 145
            end = None
            for m in re.finditer(r"[.!?…;:\n,]+", self.buffer):
                i = m.end()
                if self.buffer[m.start()-1:m.start()].isdigit():
                    if i == len(self.buffer) and not final:
                        continue
                    if self.buffer[i:i+1].isdigit():
                        continue
                if m.group() in (",", ":") and i < (16 if self.first else 45):
                    continue
                end = i
                break
            if (end or len(self.buffer)) > limit:
                end = self.buffer.rfind(" ", 0, limit + 1)
                if end <= 0:
                    end = limit
            if not end:
                if not final:
                    return
                end = len(self.buffer)
            clause = self.buffer[:end].strip()
            self.buffer = self.buffer[end:].lstrip()
            if clause and any(c.isalnum() for c in clause):
                self.first = False
                yield clause


def local_action(text: str, core: Any, *, allow_default_wake: bool = True) -> str | None:
    """Whole-utterance grammar. Never pass model output to this function."""
    s = text.strip().casefold()
    if allow_default_wake:
        s = re.sub(r"^(астра|джарвис|astra|jarvis)[,\s]+", "", s)
    s = s.strip(" .!?")
    if s in {"который час", "сколько времени", "сколько сейчас времени"}:
        return datetime.now().strftime("Сейчас %H:%M.")
    if allow_default_wake and s in {"астра", "джарвис"}:
        return "Слушаю."
    pct = parse_volume(text, allow_default_wake=allow_default_wake)
    if pct is not None:
        core.set_volume(pct)
    elif s in {"громче", "погромче", "тише", "потише", "сделай громче", "сделай тише"}:
        core.set_volume(min(100, max(0, core.get_volume() + (5 if "громче" in s else -5))))
    elif s in {"выключи звук", "включи звук", "отключи звук", "верни звук"}:
        core.set_mute(s in {"выключи звук", "отключи звук"})
    elif s in {"сверни окна", "сверни все окна", "покажи рабочий стол"}:
        core.minimize_all()
    elif s in {"пауза", "продолжи музыку", "следующий трек", "предыдущий трек"}:
        action = {"пауза":"pause", "продолжи музыку":"play", "следующий трек":"next",
                  "предыдущий трек":"previous"}[s]
        if not core.media_control(action):
            return "Плеер не принял команду."
    else:
        return None
    return "Готово."


def _gain(pcm, volume):
    if volume == 100:
        return pcm
    from array import array
    samples = array("h", pcm)
    return array("h", (int(s * volume / 100) for s in samples)).tobytes()


class Pipeline:
    def __init__(self, core: Any, stt: STTProvider, tts: TTSProvider, llm: LLMRouter,
                 memory: MemoryStore, fast_path: Callable = local_action, *, services=None):
        self.services = services
        self.core, self.stt, self.tts = core, stt, tts
        self.llm, self.memory, self.fast_path = llm, memory, fast_path

    def emit(self, event_type: str, **payload):
        self.core.publish(json.dumps({"v": 1, "type": event_type, **payload}, ensure_ascii=False))

    async def run(self, turn_id: str, epoch: int, *, text: str = "", pcm: bytes = b"",
                  vad_ms: float | None = None, mode: str = "chat", voice: str = "auto",
                  speak_only: bool = False, transcript=None, recognized_ms=None,
                  thread_id: str | None = None, launch: CommandLaunch | None = None) -> Timings:
        t = Timings(turn_id, vad_ms=vad_ms)
        started = perf_counter() - ((vad_ms or 0) + (recognized_ms or 0)) / 1000
        phrases = asyncio.Queue(maxsize=4)
        answer = []
        emotion = "neutral"
        gesture = "none"
        scope = "game" if mode == "game" else "user"
        chunks, cues = Clauses(), CueParser()
        if thread_id is None and self.services:
            thread_id = self.services.thread_id
        memory_on = self.services is None or self.services.profile["memory"]
        microphone = bool(pcm) or recognized_ms is not None
        offered_query = None
        search_items = []
        last_rate = 0
        cancelled = threading.Event()

        def check_thread():
            if self.services and thread_id != self.services.thread_id:
                raise asyncio.CancelledError

        def emit(kind, **data):
            if kind == "chat.sources":
                check_thread()
                search_items[:] = data["items"][:5]
            self.emit(kind, id=turn_id, **data)

        async def ingest(delta, final=False):
            nonlocal emotion, gesture
            check_thread()
            for kind, value in cues.feed(delta, final):
                if kind == "text":
                    answer.append(value)
                    if not speak_only:
                        emit("chat.delta", text=value)
                    for part in chunks.feed(value):
                        await phrases.put((part, emotion))
                else:
                    if kind == "emotion":
                        emotion = value
                    else:
                        gesture = value
                    emit("avatar.cue", emotion=emotion, gesture=gesture)
                    gesture = "none"
            if final:
                for part in chunks.feed("", True):
                    await phrases.put((part, emotion))

        async def synthesize():
            nonlocal last_rate
            disabled = False
            selected = voice
            while (item := await phrases.get()) is not None:
                if disabled or (self.services and not self.services.profile["volume"]):
                    continue
                clause, mood = item
                sent = perf_counter()
                async def audio():
                    nonlocal selected
                    try:
                        async with aclosing(self.tts.synthesize_stream(clause, mood, selected)) as stream:
                            async for chunk in stream:
                                yield chunk
                    except Exception:
                        # Never retry a partially played utterance or misrepresent a preview.
                        if (speak_only and not launch) or t.tts_ttfa_ms is not None or not selected.startswith(("fish:", "elevenlabs:")):
                            raise
                        selected = "xenia"
                        emit("warning", message="Облачный голос недоступен. Этот ответ озвучит Ксения на компьютере.")
                        async with aclosing(self.tts.synthesize_stream(clause, mood, selected)) as stream:
                            async for chunk in stream:
                                yield chunk
                try:
                    async with aclosing(audio()) as stream:
                        async for chunk in stream:
                            if t.tts_ttfa_ms is None:
                                t.tts_ttfa_ms = elapsed(sent)
                            step = (chunk.sample_rate // 50) * 2
                            for offset in range(0, len(chunk.pcm), step):
                                block = chunk.pcm[offset:offset+step]
                                if self.services:
                                    block = _gain(block, self.services.profile["volume"])
                                ok = await asyncio.to_thread(
                                    self.core.write_pcm, epoch, block, chunk.sample_rate
                                )
                                if not ok:
                                    raise asyncio.CancelledError
                                last_rate = chunk.sample_rate
                                if t.total_ms is None:
                                    t.total_ms = elapsed(started)
                except Exception as exc:
                    disabled = True
                    self.core.cancel_playback(epoch)
                    log.warning("TTS failure id=%s kind=%s", turn_id, type(exc).__name__)
                    emit("warning", message=str(exc) if isinstance(exc, FishError) else
                         "Озвучка недоступна. Проверьте голос и устройство вывода.")
            return disabled

        async def produce():
            nonlocal text, launch, offered_query
            check_thread()
            if mode not in MODES:
                raise ValueError("Unknown mode")
            if recognized_ms is not None:
                t.stt_ms = recognized_ms
            if pcm:
                if self.services:
                    emit("mic.state", running=True, message="Распознаю речь…")
                stt_start = perf_counter()
                try:
                    if transcript is not None:
                        try:
                            text = await asyncio.wrap_future(transcript)
                        except Exception:
                            log.warning("Streaming STT failed, retrying buffered speech")
                            text = await self.stt.transcribe(pcm, 16000)
                    else:
                        text = await self.stt.transcribe(pcm, 16000)
                finally:
                    t.stt_ms = elapsed(stt_start)
                    if self.services:
                        active = self.core.capture_running()
                        emit("mic.state", running=active, message="Слушаю" if active else "Выключен")
                check_thread()
            if not text.strip():
                raise ValueError("Empty transcript")
            if microphone:
                if self.services and not self.services.accepts_speech(text):
                    emit("mic.state", running=True, message="Жду обращения по имени")
                    raise asyncio.CancelledError
                emit("chat.user", text=text)
            if speak_only:
                reply = text
            else:
                local_start = perf_counter()
                if self.services and self.fast_path in (local_action, self.services.action):
                    reply = await asyncio.to_thread(self.services.plan_action, text, self.core, microphone=microphone)
                else:
                    reply = await asyncio.to_thread(self.fast_path, text, self.core)
                t.fast_path_ms = elapsed(local_start)
                check_thread()
                if isinstance(reply, CommandLaunch):
                    launch = reply
                    reply = launch.reply
            if launch and reply:
                emit("avatar.cue", emotion="happy", gesture="none")
            suffix = ""
            if reply is None and self.services:
                from .assistant_services import SearchOffer
                try:
                    tool = await self.services.tools(text, emit, self.memory, scope)
                    if tool:
                        reply, suffix = tool
                except SearchOffer as offer:
                    offered_query, reply = offer.query, str(offer)
            summarize = (search_items and self.services is self.llm
                         and self.services.profile["provider"] != "none")
            if reply is not None and not summarize:
                await ingest(reply)
            else:
                try:
                    lookup = self.memory.search
                    if self.services and hasattr(type(self.memory), "facts"):
                        lookup = self.memory.facts
                    context = await lookup(text, scope, limit=5) if memory_on else []
                except Exception:
                    context = []
                    emit("warning", message="Память недоступна.")
                check_thread()
                llm_start = perf_counter()
                ids = dict(turn_id=turn_id, thread_id=thread_id) if self.services is self.llm else {}
                if summarize:
                    ids["sources"] = search_items
                from .assistant_services import AssistantError
                try:
                    async with aclosing(self.llm.stream(text, mode, context, **ids)) as stream:
                        async for delta in stream:
                            if not delta:
                                continue
                            if t.llm_ttft_ms is None:
                                t.llm_ttft_ms = elapsed(llm_start)
                            await ingest(delta)
                except AssistantError:
                    if not summarize or t.llm_ttft_ms is not None:
                        raise
                    emit("warning", message="Модель недоступна. Показываю фрагмент из первого источника.")
                    await ingest(reply)
            await ingest("", True)
            if suffix:
                answer.append(suffix)
                emit("chat.delta", text=suffix)
            if not "".join(answer).strip() and not launch:
                raise ValueError("Empty response")
            await phrases.put(None)
            return reply is None

        producer = asyncio.create_task(produce())
        consumer = asyncio.create_task(synthesize())
        try:
            conversational, audio_failed = await asyncio.gather(producer, consumer)
            check_thread()
            result = "".join(answer).strip()
            successful_launch = False
            if launch:
                # A successful write can still leave PCM in the device buffer.
                if last_rate and not audio_failed:
                    drain = getattr(self.core, "drain_playback", None)
                    if drain is not None:
                        if not await asyncio.to_thread(drain, epoch):
                            raise asyncio.CancelledError
                    elif getattr(self.core, "API_VERSION", None) == 1:
                        # Native v1 queues eight 10 ms blocks. Push a silent tail
                        # through the same epoch so cancellation still wins.
                        silence = bytes((last_rate * 12 // 100) * 2)
                        if not await asyncio.to_thread(self.core.write_pcm, epoch, silence, last_rate):
                            raise asyncio.CancelledError
                check_thread()
                message = await asyncio.to_thread(self.services.finish_launch, launch, cancelled)
                successful_launch = message == "Готово." and not speak_only
                if not result or message != "Готово.":
                    extra = (" " if result else "") + message
                    result += extra
                    if not speak_only:
                        emit("chat.delta", text=extra)
                    if message != "Готово.":
                        emit("warning", message=message)
            remembered = False
            # Never remember a preview, a cancelled/failed launch, file paths, or an echo
            # of a previous answer. A recall must not replace the turn it is about.
            if memory_on and (conversational or search_items or successful_launch):
                remembered = not self.services or self.services.remember_turn(mode, text, result, thread_id)
            if conversational and remembered:
                try:
                    await self.memory.add(f"Пользователь: {text}\nАстра: {result}", scope)
                except Exception:
                    emit("warning", message="Не удалось сохранить диалог.")
            t.status = "text_only" if t.total_ms is None else "partial_audio" if audio_failed else "ok"
            extra = {}
            if remembered and self.services:
                extra["memory_scope"] = scope
            if offered_query:
                extra["search_offer"] = self.services.offer_search(offered_query, thread_id)
            emit("voice.done" if speak_only else "chat.done", text=result, cancelled=False, **extra)
        except asyncio.CancelledError:
            cancelled.set()
            t.status = "cancelled"
            self.core.cancel_playback(epoch)
            raise
        except Exception as exc:
            self.core.cancel_playback(epoch)
            log.warning("Pipeline failure id=%s kind=%s", turn_id, type(exc).__name__)
            message = ("Недостаточно памяти для обработки речи."
                       if isinstance(exc, MemoryError) else
                       "Речь не распознана." if pcm and not text.strip() else
                       "Не удалось получить ответ. Проверьте выбранную модель или устройство.")
            if self.services:
                from .assistant_services import AssistantError
                if isinstance(exc, AssistantError):
                    message = str(exc)
            emit("error", message=message)
        finally:
            for task in (producer, consumer):
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(producer, consumer, return_exceptions=True)
            # The consumer can stop before the producer has closed its HTTP stream.
            # Publish the terminal event only when both have settled.
            if t.status == "cancelled":
                emit("voice.done" if speak_only else "chat.done", text="".join(answer).strip(), cancelled=True)
            t.elapsed_ms = elapsed(started)
            log.info("turn %s", json.dumps(asdict(t), separators=(",", ":")))
        return t

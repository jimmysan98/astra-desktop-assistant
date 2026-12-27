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
from .desktop_intents import LaunchUnavailable, pc_status
from .pc_commands import look_request
from .dialogue_memory import LocalReply
from .providers.ru_commands import parse_volume
from .providers.fish_audio import FishError
from .voice_access import LOCAL, offline
from . import attachments

log = logging.getLogger("astra.pipeline")
MODES = ("chat", "task", "code", "game")
EMOTIONS = {"neutral", "happy", "angry", "sad", "surprised"}
GESTURES = {"none", "wave"}


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def _safe_tts_error(exc: Exception) -> str:
    """Return a short diagnostic tag without leaking user text or credentials."""
    msg = str(exc)
    if re.fullmatch(r"Local (?:voice|stt) failed \([A-Za-z0-9_]+\)", msg):
        return msg
    if isinstance(exc, OSError) and getattr(exc, "errno", None) is not None:
        return f"errno={exc.errno}"
    return type(exc).__name__


def _is_unpronounceable_local_error(exc: Exception) -> bool:
    if isinstance(exc, (ValueError, KeyError)):
        return True
    msg = str(exc)
    return msg in ("Local voice failed (ValueError)", "Local voice failed (KeyError)")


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


_CLOCK_REQUESTS = {"который час", "сколько времени", "сколько сейчас времени"}
_HELP_REQUESTS = {"команды пк", "покажи команды пк", "как управлять компьютером", "что ты умеешь на пк"}


def local_information_request(text):
    line = text.strip().casefold().strip(" .!?")
    return line in _CLOCK_REQUESTS or line in _HELP_REQUESTS


def local_action(text: str, core: Any, *, allow_default_wake: bool = True) -> str | None:
    """Whole-utterance grammar. Never pass model output to this function."""
    s = text.strip().casefold()
    if allow_default_wake:
        s = re.sub(r"^(астра|джарвис|astra|jarvis)[,\s]+", "", s)
    s = s.strip(" .!?")
    if s in _CLOCK_REQUESTS:
        return LocalReply(datetime.now().strftime("Сейчас %H:%M."))
    if allow_default_wake and s in {"астра", "джарвис"}:
        return "Слушаю."
    if s in _HELP_REQUESTS:
        from .pc_control import HELP
        return ("Попробуйте «открой диспетчер задач», «открой настройки звука», «открой изображения» "
                "или «сделай скриншот». Снимок появится в чате. "
                "Ещё можно спросить «Какая загрузка процессора?» или «Сколько места на диске C?» " + HELP)
    status = pc_status(s, core)
    if status is not None:
        return status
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
    return LocalReply("Готово.")


def _gain(pcm, volume):
    if volume == 100:
        return pcm
    from array import array
    samples = array("h", pcm)
    return array("h", (int(s * volume / 100) for s in samples)).tobytes()


async def _queued(queue):
    while True:
        try:
            item = await queue.get()
        except asyncio.QueueShutDown:
            return
        yield item


async def _prefetch_pcm(blocks):
    # Up to 1.2 s of 20 ms blocks across clause boundaries, with no startup wait.
    ready = asyncio.Queue(maxsize=60)

    async def fill():
        try:
            async with aclosing(blocks):
                async for block in blocks:
                    await ready.put(block)
        finally:
            ready.shutdown()

    task = asyncio.create_task(fill())
    try:
        async for block in _queued(ready):
            yield block
        # Surface synthesis errors only after already generated speech has played.
        await task
    finally:
        if not task.done() and not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


_NO_ONSET = object()


class Pipeline:
    def __init__(self, core: Any, stt: STTProvider, tts: TTSProvider, llm: LLMRouter,
                 memory: MemoryStore, fast_path: Callable = local_action, *, services=None):
        self.services = services
        self.core, self.stt, self.tts = core, stt, tts
        self.llm, self.memory, self.fast_path = llm, memory, fast_path
        self._streaming = {}
        self.avatar_controls = False
        self.avatar_caption = None
        self.dashboard_window = None
        self.command_bar = None
        self._pc_runs = 0

    def remember_interrupted(self, epoch):
        """Snapshot visible output before a new turn starts, even during audio drain."""
        pending = self._streaming.pop(epoch, None)
        if pending:
            mode, text, parts, thread_id, files = pending
            partial = "".join(parts).strip()
            if partial:
                self.services.remember_turn(mode, text, partial + " [Ответ прерван пользователем]",
                                            thread_id, files=files)

    def emit(self, event_type: str, **payload):
        # Speech belongs to the local WebView only. Other authenticated
        # avatar sockets carry animation and control telemetry, never text.
        if event_type == "avatar.overlay" and "caption" in payload:
            if self.avatar_caption is not None:
                self.avatar_caption(payload["caption"])
            return
        self.core.publish(json.dumps({"v": 1, "type": event_type, **payload}, ensure_ascii=False))
        if self.command_bar:
            self.command_bar(event_type, payload)
        if self.avatar_controls and event_type == "pc.status" and type(payload.get("completed")) is int:
            # Only the counter belongs on the overlay. Keep the task, desktop
            # and window names confined to the dashboard and the approved model.
            self.emit("avatar.overlay", controls={"active": True, "completed": payload["completed"]})
        if self.avatar_controls and event_type in {"mic.state", "mic.level"}:
            # The avatar connection is read-only. Mirror only the volume and on/off state.
            if event_type == "mic.level":
                self.emit("avatar.overlay", controls={"level": payload.get("level", 0)})
            elif "running" in payload:
                self.emit("avatar.overlay", controls={"mic": bool(payload["running"])})

    async def run(self, turn_id: str, epoch: int, *, text: str = "", pcm: bytes = b"",
                  vad_ms: float | None = None, mode: str = "chat", voice: str = "auto",
                  speak_only: bool = False, transcript=None, recognized_ms=None,
                  thread_id: str | None = None, launch: CommandLaunch | None = None,
                  files: tuple[attachments.Attachment, ...] = (),
                  pc_cancelled: Callable[[], bool] | None = None,
                  renew_epoch: Callable[[], int | None] | None = None,
                  review_interrupted: Callable[[int], bool] | None = None,
                  onset_clarification=_NO_ONSET) -> Timings:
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
        chat_id = self.services.chat_id if self.services else None
        memory_on = self.services is None or self.services.profile["memory"]
        microphone = bool(pcm) or recognized_ms is not None
        pc_reply_ready = False
        offered_query = None
        search_items = []
        last_rate = 0
        cancelled = threading.Event()
        caption_visible = False

        def caption(text="", *, interrupted=False):
            nonlocal caption_visible
            if text:
                if not self.avatar_controls or speak_only:
                    return
            elif not caption_visible:
                return
            caption_visible = bool(text)
            # A separate avatar event, never chat deltas, review data or an STT transcript.
            self.emit("avatar.overlay", caption=dict(epoch=str(epoch), text=text, interrupted=interrupted))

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

        async def render_blocks():
            selected = voice
            async for clause, mood in _queued(phrases):
                if self.services and not self.services.profile["volume"]:
                    continue
                if not any(ch.isalnum() for ch in clause):
                    continue
                first_block = True
                sent = perf_counter()
                async def audio():
                    nonlocal selected
                    try:
                        async with aclosing(self.tts.synthesize_stream(clause, mood, selected)) as stream:
                            async for chunk in stream:
                                yield chunk
                    except Exception as exc:
                        if selected in LOCAL and _is_unpronounceable_local_error(exc):
                            log.warning("Skipping unpronounceable TTS clause id=%s detail=%s",
                                        turn_id, _safe_tts_error(exc))
                            return
                        # Never retry a partially played utterance or misrepresent a preview.
                        if (speak_only and not launch) or t.tts_ttfa_ms is not None or not selected.startswith(("fish:", "elevenlabs:")):
                            raise
                        selected = "xenia"
                        emit("warning", message="Облачный голос недоступен. Этот ответ озвучит Ксения на компьютере.")
                        async with aclosing(self.tts.synthesize_stream(clause, mood, selected)) as stream:
                            async for chunk in stream:
                                yield chunk
                async with aclosing(audio()) as stream:
                    async for chunk in stream:
                        if t.tts_ttfa_ms is None:
                            t.tts_ttfa_ms = elapsed(sent)
                        step = (chunk.sample_rate // 50) * 2
                        for offset in range(0, len(chunk.pcm), step):
                            yield chunk.pcm[offset:offset+step], chunk.sample_rate, clause if first_block else None
                            first_block = False

        async def synthesize():
            nonlocal last_rate, epoch
            blocks = render_blocks()
            if voice in LOCAL:
                blocks = _prefetch_pcm(blocks)
            skip_prompt = False
            epoch_stale = False
            try:
                async with aclosing(blocks):
                    async for block, rate, phrase in blocks:
                        if skip_prompt:
                            if phrase is None:
                                continue
                            skip_prompt = False
                        if phrase is not None and review_interrupted and review_interrupted(epoch):
                            epoch_stale = True
                        if epoch_stale:
                            new_epoch = renew_epoch() if callable(renew_epoch) else self.core.begin_playback()
                            if new_epoch is None:
                                raise asyncio.CancelledError
                            epoch = new_epoch
                            epoch_stale = False
                        volume = self.services.profile["volume"] if self.services else 100
                        if self.services:
                            block = _gain(block, volume)
                        if not await asyncio.to_thread(self.core.write_pcm, epoch, block, rate):
                            pc = getattr(self.services, "pc", None)
                            has_review = getattr(pc, "has_pending_review", None)
                            if ((callable(has_review) and has_review(thread_id))
                                    or (review_interrupted and review_interrupted(epoch))):
                                # Barge-in interrupted a spoken review prompt; keep _review()
                                # alive for the user's spoken confirmation and renew playback
                                # epoch on the next phrase.
                                caption(interrupted=True)
                                skip_prompt = True
                                epoch_stale = True
                                continue
                            raise asyncio.CancelledError
                        # Synthesis may be 1.2 seconds ahead of playback. Publish
                        # only once the audio device accepts the first PCM block.
                        if phrase and volume:
                            caption(phrase)
                        elif not volume:
                            caption(interrupted=True)
                        last_rate = rate
                        if t.total_ms is None:
                            t.total_ms = elapsed(started)
            except Exception as exc:
                caption(interrupted=True)
                self.core.cancel_playback(epoch)
                log.warning("TTS failure id=%s kind=%s detail=%s", turn_id, type(exc).__name__, _safe_tts_error(exc))
                emit("warning", message=str(exc) if isinstance(exc, FishError) else
                     "Озвучка недоступна. Проверьте голос и устройство вывода.")
                # Let text generation finish even if the audio device failed.
                async for _ in _queued(phrases):
                    pass
                return True
            return False

        async def preview_files(screen, reason=""):
            """Keep local observations out of history, command/cue parsing and cloud speech."""
            nonlocal memory_on
            memory_on = False
            described = await asyncio.to_thread(attachments.describe_files, files)
            check_thread()
            speech = "Результат в чате."
            if screen is not None:
                if not self.services.screen_current(screen):
                    raise asyncio.CancelledError
                reply = attachments.screen_summary(described[0])
                if voice in LOCAL:
                    speech = reply
                if not offline() and not screen.cloud and self.services.profile["provider"] != "none":
                    reply += " Для подробного анализа включите отправку снимков в меню «Плюс»."
            else:
                reply = attachments.local_summary(described)
            if reason:
                reply = reason + " Показываю результат распознавания на компьютере.\n" + reply
            answer.append(reply)
            emit("chat.delta", text=reply, local_preview=True)
            for part in chunks.feed(speech, True):
                await phrases.put((part, "neutral"))
            phrases.shutdown()
            return False

        async def produce():
            nonlocal text, launch, offered_query, files, memory_on, pc_reply_ready
            check_thread()
            if mode not in MODES:
                raise ValueError("Unknown mode")
            if recognized_ms is not None:
                t.stt_ms = recognized_ms
            if pcm:
                if self.services and self.core.capture_running():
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
                if microphone:
                    # VAD may also fire on a brief noise or residual playback.
                    # Keep the last PC result and any outstanding question intact.
                    if self.core.capture_running():
                        emit("mic.state", running=True, message="Не расслышала. Повторите фразу.")
                    raise asyncio.CancelledError
                raise ValueError("Empty transcript")
            pc_query = None
            if self.services and not speak_only and not files:
                _, line = self.services.addressed(text, strict=True) if microphone else self.services.addressed(text)
                if microphone and onset_clarification is not _NO_ONSET:
                    current = getattr(self.services.pc, "clarification_token", None)
                    if (callable(current) and current(thread_id) != onset_clarification
                            and not self.services.voice_stop(line)):
                        raise asyncio.CancelledError
                pc_query = self.services.pc_query(line)
                if isinstance(pc_query, str) and look_request(pc_query) and hasattr(self.services, "inspection_goal"):
                    pc_query = self.services.inspection_goal(pc_query, mode)
            if pc_query is not None and pc_cancelled is not None and pc_cancelled():
                raise asyncio.CancelledError
            if microphone:
                # A buffered utterance may finish recognition after the user pressed Stop.
                if pc_query is not None and not self.core.capture_running():
                    raise asyncio.CancelledError
                if self.services and not self.services.accepts_speech(text):
                    if self.core.capture_running():
                        emit("mic.state", running=True, message="Жду обращения по имени",
                             wake_name=self.services.profile["wake_name"])
                    raise asyncio.CancelledError
                emit("chat.user", text=text, **({"local_preview": True} if pc_query is not None else {}))
            if pc_query is not None:
                # This branch has no chat history, search, command parsing of replies or cloud TTS.
                memory_on = False
                if isinstance(pc_query, LocalReply):
                    reply = str(pc_query)
                else:
                    if pc_cancelled is not None and pc_cancelled():
                        raise asyncio.CancelledError
                    self._pc_runs += 1
                    if self.avatar_controls:
                        self.emit("avatar.overlay", controls={"active": True})
                    def speak_review_prompt(prompt_text: str):
                        if not (microphone and voice in LOCAL and prompt_text and prompt_text.strip()):
                            return
                        try:
                            phrases.put_nowait((prompt_text.strip(), "neutral"))
                        except asyncio.QueueFull:
                            pass
                    try:
                        reply = await self.services.pc.run(pc_query, self.services, thread_id, emit,
                                                           microphone=microphone, pc_cancelled=pc_cancelled,
                                                           speak_prompt=speak_review_prompt,
                                                           **({"expected_clarification": onset_clarification}
                                                              if onset_clarification is not _NO_ONSET else {}))
                    finally:
                        self._pc_runs -= 1
                        if self.avatar_controls:
                            self.emit("avatar.overlay", controls={"active": self.services.pc.active or self._pc_runs > 0})
                check_thread()
                answer.append(reply)
                pending = getattr(getattr(self.services, "pc", None), "has_pending_clarification", None)
                follow_up = callable(pending) and pending(thread_id) is True
                emit("chat.delta", text=reply, local_preview=True,
                     **({"pc_clarification": True} if follow_up else {}))
                # Only after PCControl has returned AND the result has been
                # delivered. Cancelling later audio cannot undo that action.
                pc_reply_ready = (microphone and bool(reply) and not follow_up
                                  and not isinstance(pc_query, LocalReply))
                if microphone:
                    spoken = reply if voice in LOCAL and len(reply) < 220 and "\n" not in reply else "Результат в чате."
                    # Never play an example of the exact approval into the microphone.
                    spoken = spoken.removesuffix(" Скажите «Да, разрешаю» или «Отмена».")
                    await phrases.put((spoken, "neutral"))
                phrases.shutdown()
                return False
            if self.services and not speak_only:
                leave = getattr(getattr(self.services, "pc", None), "leave_edit_dialogue", None)
                if callable(leave):
                    leave(thread_id)
            screen = None
            explicit = False
            reply = text if speak_only else None
            if self.services and not speak_only and not files:
                if line.casefold().strip(" .!?") in {"выключи режим экрана", "отключи режим экрана",
                                                     "останови просмотр экрана", "перестань смотреть на экран",
                                                     "не смотри на экран", "прекрати просмотр экрана"}:
                    self.services.stop_screen_mode()
                    reply = "Режим экрана выключен."
                else:
                    explicit = attachments.screen_request(line)
                    screen = self.services.screen_for(explicit=explicit)
            # Exact local commands keep their normal path even in screen mode.
            if not files and reply is None and not explicit:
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
                elif isinstance(reply, LaunchUnavailable):
                    emit("warning", message=str(reply))
            if screen is not None and reply is None and not launch:
                from .assistant_services import AssistantError
                if (not self.services.screen_current(screen)
                        or (microphone and not self.core.capture_running())):
                    raise asyncio.CancelledError
                try:
                    shot = await asyncio.to_thread(attachments.screenshot, self.dashboard_window,
                                                   display_id=screen.display_id, automatic=True)
                except attachments.FileError as exc:
                    raise AssistantError(str(exc)) from None
                except Exception:
                    raise AssistantError("Не удалось сделать снимок экрана.") from None
                check_thread()
                if not self.services.screen_current(screen):
                    raise asyncio.CancelledError
                files = (shot,)
                token = self.services.attachments.put(thread_id, shot)
                emit("chat.screen", token=token)
            if files and (offline() or self.services.profile["provider"] == "none"
                          or (screen is not None and not screen.cloud)):
                return await preview_files(screen)
            if launch and reply:
                emit("avatar.cue", emotion="happy", gesture="none")
            suffix = ""
            if reply is None and self.services and not files:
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
                if files:
                    ids["files"] = files
                    if screen is not None:
                        ids["screen"] = screen
                if summarize:
                    ids["sources"] = search_items
                from .assistant_services import AssistantError, ImageRejected
                try:
                    async with aclosing(self.llm.stream(text, mode, context, **ids)) as stream:
                        async for delta in stream:
                            if not delta:
                                continue
                            if t.llm_ttft_ms is None:
                                t.llm_ttft_ms = elapsed(llm_start)
                                if memory_on and self.services:
                                    self._streaming[epoch] = (mode, text, answer, thread_id, files)
                            await ingest(delta)
                except ImageRejected as exc:
                    if not files or t.llm_ttft_ms is not None:
                        raise
                    return await preview_files(screen, str(exc))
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
            phrases.shutdown()
            return reply is None or (isinstance(reply, LocalReply) and self.services is not None)

        producer = asyncio.create_task(produce())
        consumer = asyncio.create_task(synthesize())
        try:
            completed_request, audio_failed = await asyncio.gather(producer, consumer)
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
            self._streaming.pop(epoch, None)
            remembered = False
            # Never remember a preview, a cancelled/failed launch, file paths, or an echo
            # of a previous answer. A recall must not replace the turn it is about.
            if memory_on and not speak_only and (completed_request or search_items or successful_launch):
                remembered = not self.services or self.services.remember_turn(mode, text, result, thread_id, files=files)
            if remembered:
                try:
                    if self.services and hasattr(type(self.memory), "add_turn"):
                        await self.memory.add_turn(chat_id, scope, text, result)
                    elif completed_request:
                        await self.memory.add(f"Пользователь: {text}\nАстра: {result}", scope)
                except Exception:
                    emit("warning", message="Не удалось сохранить диалог.")
                check_thread()
            t.status = "text_only" if t.total_ms is None else "partial_audio" if audio_failed else "ok"
            extra = {}
            if successful_launch:
                extra["launch_sent"] = True
            if remembered and self.services:
                extra["memory_scope"] = scope
            if offered_query:
                extra["search_offer"] = self.services.offer_search(offered_query, thread_id)
            caption()
            emit("voice.done" if speak_only else "chat.done", text=result, cancelled=False, **extra)
        except asyncio.CancelledError:
            caption(interrupted=True)
            cancelled.set()
            self.remember_interrupted(epoch)
            t.status = "cancelled"
            self.core.cancel_playback(epoch)
            raise
        except Exception as exc:
            caption(interrupted=True)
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
            self._streaming.pop(epoch, None)
            for task in (producer, consumer):
                if not task.done() and not task.cancelling():
                    task.cancel()
            re_raise_cancel = False
            for task in (producer, consumer):
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            re_raise_cancel = True
                        else:
                            break
                    except BaseException:
                        break
            # The consumer can stop before the producer has closed its HTTP stream.
            # Publish the terminal event only when both have settled.
            if t.status == "cancelled":
                if pc_reply_ready and self.services.thread_id == thread_id:
                    t.status = "partial_audio"
                    emit("chat.done", text="".join(answer).strip(), cancelled=False,
                         audio_interrupted=True, local_preview=True)
                else:
                    emit("voice.done" if speak_only else "chat.done", text="".join(answer).strip(), cancelled=True)
            t.elapsed_ms = elapsed(started)
            log.info("turn %s", json.dumps(asdict(t), separators=(",", ":")))
            if re_raise_cancel:
                raise asyncio.CancelledError
        return t

"""Sprint 1.3 voice pipeline profiler (1, 2, and 4 PyTorch threads in isolated processes).

Uses real local models only:
- Silero TTS (v5_6_ru.pt) via LocalInference + VoiceRouter
- Vosk STT (vosk-model-small-ru-0.22)
- Silero VAD (silero_vad.onnx) via PortableCore._capture
- Local Qwen3-0.6B via LocalInference on recorded speech

Mocks ONLY audio hardware I/O (portable_core._wasapi) and OS actions
(volume/mute/window/media calls on PortableCore + os.startfile). Never touches
real user configuration (~/.astra_assistant), network endpoints outside loopback,
microphone/speaker devices, or Windows system settings.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from unittest.mock import patch
import wave

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[1]
FIVE_VOICES = ("aidar", "baya", "kseniya", "xenia", "eugene")
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}

# 30 distinct phrases intentionally outside PROMPTS / "Сейчас HH:MM." cache patterns
# so each measures real Silero TTS inference across all 5 voices (6 per voice).
DISTINCT_PHRASES_30 = [
    "Доброе утро, система готова к локальной работе.",
    "Проверяю состояние процессорных ядер и доступной памяти.",
    "Голосовой конвейер работает без выхода во внешнюю сеть.",
    "Температура в норме, фоновые задачи не перегружают систему.",
    "Локальное распознавание речи завершило калибровку микрофона.",
    "Запускаю последовательную проверку каждого модуля вывода.",
    "Запись аудиофрагмента успешно обработана модулем выделения речи.",
    "Канал воспроизведения выровнен на частоту двадцать четыре килогерца.",
    "Задержка первого пакета звука измеряется в миллисекундах.",
    "Все локальные правила безопасности активны и проверены.",
    "Контекст короткого диалога сохранён во временной базе.",
    "Буфер вывода очищен перед началом следующей реплики.",
    "Отмена активного ответа сработала без утечки старого звука.",
    "Пакеты аудиопотока поступают строго по текущему номеру эпохи.",
    "Потоковый синтез разбивает длинный текст на короткие клаузы.",
    "Каждая реплика проходит нормализацию русских числительных и единиц.",
    "Кэш системных фраз изолирован от пользовательских сообщений.",
    "Облачные ключи не требуются для автономного режима работы.",
    "Рабочий процесс инференса выгружается после периода простоя.",
    "Потребление оперативной памяти возвращается к базовому уровню.",
    "Демонстрирую чистую артикуляцию мужского и женского тембров.",
    "Речевая пауза определена корректно по завершении фразы.",
    "Запас по буферу позволяет избегать щелчков при воспроизведении.",
    "Телеметрия публикуется только при подключённой панели управления.",
    "Состояние микрофона синхронизировано с мостом интерфейса.",
    "Автономный профиль хранится во временной тестовой директории.",
    "Проверка устойчивости потоковой очереди выполнена без сбоев.",
    "Обработка коротких команд выполняется без запуска языковой модели.",
    "Переключение голоса сохраняет корректное распределение памяти.",
    "Финальная фраза серии подтверждает завершение тридцати прогонов.",
]


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden: {event} -> {host!r}")


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * pct) - 1))
    return round(ordered[idx], 2)


def _stats(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "min_ms": round(min(values), 2),
        "p50_ms": round(statistics.median(values), 2),
        "p95_ms": _percentile(values, 0.95),
        "max_ms": round(max(values), 2),
    }


def _pcm_rms(pcm: bytes) -> float:
    count = len(pcm) // 2
    if count <= 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm)
    return math.sqrt(sum(s * s for s in samples) / count) / 32768.0


def _decode_wav_to_16k_mono(path: Path, resample_fn) -> bytes:
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"Expected 16-bit WAV, got width={width} in {path}")
    arr = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1).astype(np.int16)
    pcm = arr.tobytes()
    return resample_fn(pcm, rate) if rate != 16000 else pcm


async def _decode_mp3_to_16k_mono(path: Path, decode_mp3_fn, resample_fn) -> bytes:
    src = path.read_bytes()

    async def _pieces():
        for i in range(0, len(src), 4096):
            yield src[i:i + 4096]

    chunks = [chunk.pcm async for chunk in decode_mp3_fn(_pieces())]
    pcm_24k = b"".join(chunks)
    return resample_fn(pcm_24k, 24000)


def _generate_command_wav_inprocess(out_vol_path: Path, out_time_path: Path) -> None:
    if str(ROOT.parent) not in sys.path:
        sys.path.insert(0, str(ROOT.parent))
    from astra_assistant.app.providers.stt import _resample
    from astra_assistant.app.providers.tts import SpeechSynthesizer

    async def _synth() -> None:
        tts = SpeechSynthesizer()
        pairs = [
            (out_vol_path, "Астра, поставь громкость на сорок два."),
            (out_time_path, "Астра, сколько сейчас времени."),
        ]
        for target, phrase in pairs:
            pcm24 = b"".join([c.pcm async for c in tts.synthesize_stream(phrase, "neutral", "xenia")])
            pcm16 = _resample(pcm24, 24000)
            with wave.open(str(target), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm16)

    asyncio.run(_synth())


def _generate_command_wavs(out_vol_path: Path, out_time_path: Path) -> None:
    """Synthesize clean 16 kHz mono WAV fixtures BEFORE workers launch so workers remain 100% cold."""
    env = os.environ.copy()
    env.update(
        ASTRA_OFFLINE="1",
        ASTRA_ALLOW_CLOUD="0",
        ASTRA_LLM="local",
        ASTRA_TTS="silero",
        ASTRA_DEVICE="cpu",
        ASTRA_TORCH_THREADS="2",
    )
    env.pop("ASTRA_SILERO_MODEL", None)
    res = subprocess.run(
        [
            sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
            "--prepare-cmd-wav", str(out_vol_path), str(out_time_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if res.returncode != 0 or not out_vol_path.is_file() or not out_time_path.is_file():
        raise RuntimeError(f"Failed preparing command WAVs: {res.stderr}\n{res.stdout}")


class _ResourceSampler:
    """Polls process-tree RSS and CPU% smoothly with cached psutil handles."""

    def __init__(self, interval: float = 0.15):
        self.interval = interval
        self.root = psutil.Process()
        self.handles: dict[int, psutil.Process] = {self.root.pid: self.root}
        try:
            self.root.cpu_percent(None)
        except psutil.Error:
            pass
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.samples: list[tuple[float, float, float, int]] = []
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def current_tree_rss_mib(self) -> float:
        total = 0
        for p in [self.root, *self.root.children(recursive=True)]:
            try:
                total += p.memory_info().rss
            except psutil.Error:
                pass
        return round(total / (1024 * 1024), 2)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                procs = [self.root, *self.root.children(recursive=True)]
            except psutil.Error:
                continue
            live_pids = {p.pid for p in procs}
            for stale in list(self.handles):
                if stale not in live_pids:
                    self.handles.pop(stale, None)
            rss_bytes = 0
            cpu_pct = 0.0
            child_count = max(0, len(procs) - 1)
            for proc in procs:
                cached = self.handles.get(proc.pid)
                if cached is None:
                    cached = proc
                    self.handles[proc.pid] = cached
                    try:
                        cached.cpu_percent(None)
                    except psutil.Error:
                        continue
                try:
                    rss_bytes += cached.memory_info().rss
                    cpu_pct += cached.cpu_percent(None)
                except psutil.Error:
                    self.handles.pop(proc.pid, None)
            with self._lock:
                self.samples.append((
                    time.perf_counter(),
                    round(rss_bytes / (1024 * 1024), 2),
                    round(cpu_pct, 2),
                    child_count,
                ))

    def mark(self) -> int:
        with self._lock:
            return len(self.samples)

    def summary_since(self, idx: int = 0) -> dict[str, float]:
        with self._lock:
            window = self.samples[idx:]
        if not window:
            rss_now = self.current_tree_rss_mib()
            return {"peak_rss_mib": rss_now, "avg_rss_mib": rss_now, "peak_cpu_pct": 0.0, "avg_cpu_pct": 0.0}
        return {
            "peak_rss_mib": round(max(item[1] for item in window), 2),
            "avg_rss_mib": round(statistics.mean(item[1] for item in window), 2),
            "peak_cpu_pct": round(max(item[2] for item in window), 2),
            "avg_cpu_pct": round(statistics.mean(item[2] for item in window), 2),
        }


class _DualMockWasapi:
    """Shared mock replacing WASAPI output and input without touching host audio hardware."""

    input_queue: list[bytes] = []
    input_lock = threading.Lock()
    output_instances: list["_DualMockWasapi"] = []
    on_first_write: callable | None = None

    def __init__(self, direction: str, rate: int, device_name: str = ""):
        self.direction = direction
        self.samplerate = rate
        self.device_name = device_name
        self.pcm = bytearray()
        self.chunks: list[bytes] = []
        self.write_times: list[float] = []
        self.turn_first_write_ms: float | None = None
        self.turn_start_ts: float | None = None
        self.closed = False
        self._active_utterance = b""
        self._pos = 0
        self._utterance_started_ts: float | None = None
        if direction == "output":
            assert rate == 24000, f"Unexpected output rate: {rate}"
            self.output_instances.append(self)
        elif direction == "input":
            assert rate == 16000, f"Unexpected input rate: {rate}"
        else:
            raise AssertionError(f"Unexpected audio direction: {direction}")

    @classmethod
    def enqueue_utterance(cls, pcm_16k: bytes, lead_ms: int = 200, tail_ms: int = 1300) -> None:
        lead = b"\x00" * (16 * lead_ms * 2)
        tail = b"\x00" * (16 * tail_ms * 2)
        with cls.input_lock:
            cls.input_queue.append(lead + pcm_16k + tail)

    def reset_turn(self, start_ts: float) -> None:
        self.pcm.clear()
        self.chunks.clear()
        self.write_times.clear()
        self.turn_first_write_ms = None
        self.turn_start_ts = start_ts

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        assert len(pcm) % 2 == 0
        now = time.perf_counter()
        self.pcm.extend(pcm)
        self.chunks.append(bytes(pcm))
        self.write_times.append(now)
        if self.turn_first_write_ms is None and self.turn_start_ts is not None:
            self.turn_first_write_ms = round((now - self.turn_start_ts) * 1000.0, 2)
        cb = _DualMockWasapi.on_first_write
        if cb is not None:
            cb(now)

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        self.closed = True

    def read(self, frames: int) -> tuple[bytes, bool]:
        need = frames * 2
        if not self._active_utterance:
            with _DualMockWasapi.input_lock:
                if _DualMockWasapi.input_queue:
                    self._active_utterance = _DualMockWasapi.input_queue.pop(0)
                    self._pos = 0
                    self._utterance_started_ts = time.perf_counter()
        if self._active_utterance and self._pos < len(self._active_utterance):
            part = self._active_utterance[self._pos:self._pos + need]
            self._pos += need
            if len(part) < need:
                part += b"\x00" * (need - len(part))
            if self._pos >= len(self._active_utterance):
                self._active_utterance = b""
                self._pos = 0
            # Pace fast enough to cover VAD window deterministically without sleeping real-time seconds
            time.sleep(max(0.002, (frames / 16000.0) * 0.15))
            return part, False
        time.sleep(0.015)
        return b"\x00" * need, False


async def _measure_worker(threads: int, cmd_wav_path: Path, cmd_time_wav_path: Path) -> dict:
    if str(ROOT.parent) not in sys.path:
        sys.path.insert(0, str(ROOT.parent))

    from astra_assistant.app import portable_core, voice_access
    from astra_assistant.app.providers.stt import SpeechRecognizer, _resample
    from astra_assistant.app.providers.tts import _decode_mp3
    from astra_assistant.app.runtime import Runtime

    app_config_mod = sys.modules["astra_assistant.app.config"]

    sampler = _ResourceSampler(interval=0.15)
    sampler.start()
    os_actions: list[tuple] = []

    with TemporaryDirectory() as tmp_dir, ExitStack() as stack:
        tmp = Path(tmp_dir)
        cfg_file = tmp / "config.json"
        os.environ["ASTRA_MEMORY_DB"] = str(tmp / "memory.sqlite")

        stack.enter_context(patch.object(app_config_mod, "USER_CONFIG_FILE", cfg_file))
        stack.enter_context(patch.object(voice_access, "USER_CONFIG_FILE", cfg_file))
        stack.enter_context(patch.object(portable_core, "_wasapi", _DualMockWasapi))
        stack.enter_context(patch.object(os, "startfile", lambda target, *_a, **_k: os_actions.append(("startfile", str(target))), create=True))

        # Decode real recordings BEFORE touching speech pipeline timing
        greet_pcm_16k = await _decode_mp3_to_16k_mono(
            ROOT / "resources/voices/jarvis-remaster/ru/greet_day.mp3", _decode_mp3, _resample
        )
        ready_pcm_16k = _decode_wav_to_16k_mono(
            ROOT / "resources/voices/jarvis-howdy/ru/ready.wav", _resample
        )
        game_pcm_16k = _decode_wav_to_16k_mono(
            ROOT / "resources/voices/jarvis-howdy/ru/game_mode.wav", _resample
        )
        cmd_pcm_16k = _decode_wav_to_16k_mono(cmd_wav_path, _resample)
        time_pcm_16k = _decode_wav_to_16k_mono(cmd_time_wav_path, _resample)

        def sink(_role, _payload):
            pass

        rt = Runtime(None, sink)
        # Mock OS controls on PortableCore (keep real core buffers, VAD, WS, epoch checks)
        rt.core.get_volume = lambda: 50
        rt.core.set_volume = lambda v: os_actions.append(("set_volume", v))
        rt.core.set_mute = lambda m: os_actions.append(("set_mute", m))
        rt.core.minimize_all = lambda: os_actions.append(("minimize_all",))
        rt.core.media_control = lambda a: os_actions.append(("media_control", a)) or True

        rt.start()
        try:
            async def run_on_rt(coro):
                fut = asyncio.run_coroutine_threadsafe(coro, rt.loop)
                return await asyncio.wrap_future(fut)

            async def speak_once(text: str, voice: str = "xenia", clear_cache: bool = False) -> dict:
                async def _exec():
                    if clear_cache:
                        rt.pipeline.tts.cache.clear()
                    t0 = time.perf_counter()
                    if _DualMockWasapi.output_instances:
                        _DualMockWasapi.output_instances[-1].reset_turn(t0)
                    rt.handle({"type": "speak", "text": text, "voice": voice}, b"")
                    timing = await rt.turn
                    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    assert timing.status == "ok", f"Unexpected speak status: {timing}"
                    out = _DualMockWasapi.output_instances[-1]
                    pcm = bytes(out.pcm)
                    first_write = out.turn_first_write_ms
                    return {
                        "total_ms": total_ms,
                        "pipeline_total_ms": round(timing.total_ms, 2),
                        "tts_ttfa_ms": round(timing.tts_ttfa_ms, 2),
                        "wasapi_first_pcm_ms": first_write if first_write is not None else total_ms,
                        "sha256": hashlib.sha256(pcm).hexdigest(),
                        "bytes": len(pcm),
                        "rms": round(_pcm_rms(pcm), 4),
                    }

                return await asyncio.wait_for(run_on_rt(_exec()), timeout=60.0)

            # 1. Idle 3s baseline (no models, no child processes, torch not imported)
            m0 = sampler.mark()
            await asyncio.sleep(3.0)
            torch_before = "torch" in sys.modules
            children_idle = len(psutil.Process().children(recursive=True))
            assert not torch_before, "torch imported while idle"
            assert children_idle == 0, f"Child processes spawned while idle: {children_idle}"
            assert rt.local.process is None and rt.core._out is None
            idle_stats = sampler.summary_since(m0)

            # 2. Cold Silero TTS start (non-cacheable phrase, no Qwen chat loaded)
            m_tts = sampler.mark()
            cold_tts = await speak_once("Сейчас двенадцать часов пять минут.", voice="xenia")
            tts_only_rss = sampler.current_tree_rss_mib()
            assert len(psutil.Process().children(recursive=True)) == 1

            # 3. 30 distinct non-cacheable phrases across all 5 voices
            distinct_runs = []
            for idx, phrase in enumerate(DISTINCT_PHRASES_30):
                voice = FIVE_VOICES[idx % len(FIVE_VOICES)]
                res = await speak_once(phrase, voice=voice)
                assert res["rms"] > 0.005, f"Near-silent synthesis for {voice}/{phrase}"
                distinct_runs.append(res)
            distinct_digests = {item["sha256"] for item in distinct_runs}
            assert len(distinct_digests) == 30, f"Expected 30 unique digests, got {len(distinct_digests)}"

            # 4a. 30 repeat phrases via VoiceRouter RAM cache ("Сейчас 12:05.")
            repeat_ram_runs = []
            ram_digests = set()
            for _ in range(30):
                res = await speak_once("Сейчас 12:05.", voice="xenia")
                repeat_ram_runs.append(res)
                ram_digests.add(res["sha256"])
            assert len(ram_digests) == 1, "RAM cache repeats were not byte-identical"

            # 4b. 10 repeat phrases bypassing VoiceRouter cache (warm LocalInference Silero)
            repeat_warm_runs = []
            warm_digests = set()
            for _ in range(10):
                res = await speak_once("Проверка стабильности синтеза голоса.", voice="xenia", clear_cache=True)
                repeat_warm_runs.append(res)
                warm_digests.add(res["sha256"])
            assert len(warm_digests) == 1, "Warm repeats were not byte-identical"
            tts_peak_stats = sampler.summary_since(m_tts)

            # 5. Cancellation (turn.cancel right after first chunk) + clean recovery
            async def _cancel_test() -> dict:
                first_chunk_evt = asyncio.Event()
                loop_ref = rt.loop

                def _notify_write(_now):
                    loop_ref.call_soon_threadsafe(first_chunk_evt.set)

                out = _DualMockWasapi.output_instances[-1]
                out.reset_turn(time.perf_counter())
                _DualMockWasapi.on_first_write = _notify_write
                try:
                    rt.handle(
                        {
                            "type": "speak",
                            "id": "bench_cancel",
                            "text": (
                                "Первое длинное предложение проверки немедленной отмены. "
                                "Второе длинное предложение старого хвоста не должно звучать."
                            ),
                            "voice": "xenia",
                        },
                        b"",
                    )
                    await asyncio.wait_for(first_chunk_evt.wait(), timeout=5.0)
                finally:
                    _DualMockWasapi.on_first_write = None

                chunks_before_cancel = len(out.chunks)
                epoch_before = rt.core._epoch
                cancel_task = rt.turn
                assert cancel_task is not None
                t_cancel = time.perf_counter()
                rt.handle({"type": "turn.cancel", "id": "bench_cancel"}, b"")
                try:
                    timing = await asyncio.wait_for(cancel_task, timeout=5.0)
                    cancel_status = timing.status
                except asyncio.CancelledError:
                    cancel_status = "cancelled"
                cancel_ms = round((time.perf_counter() - t_cancel) * 1000.0, 2)
                epoch_after_cancel = rt.core._epoch
                chunks_at_cancel = len(out.chunks)
                await asyncio.sleep(0.1)
                stale_leaked = len(out.chunks) - chunks_at_cancel
                assert cancel_status == "cancelled", f"Expected cancelled status, got {cancel_status}"
                assert epoch_after_cancel > epoch_before
                assert stale_leaked == 0, f"Stale chunks arrived after cancel: {stale_leaked}"

                out.reset_turn(time.perf_counter())
                rt.handle({"type": "speak", "id": "bench_after_cancel", "text": "Система готова.", "voice": "xenia"}, b"")
                timing_ok = await asyncio.wait_for(rt.turn, timeout=10.0)
                assert timing_ok.status == "ok" and len(out.pcm) > 0
                assert rt.core._epoch > epoch_after_cancel
                return {
                    "chunks_before_cancel": chunks_before_cancel,
                    "cancel_ms": cancel_ms,
                    "stale_chunks_after_cancel": stale_leaked,
                    "recovery_ok": True,
                }

            cancel_metrics = await asyncio.wait_for(run_on_rt(_cancel_test()), timeout=20.0)

            # 6. Real Silero VAD + Vosk STT with recordings (cold + 10 warm + live OS-mocked Runtime voice turn + 1 full Qwen voice turn)
            # 6a. Real Silero VAD + Vosk on repo MP3/WAV recordings through an isolated PortableCore capture pipeline
            vad_core = portable_core.PortableCore()
            utterance_fut_box: list[asyncio.Future] = []

            def _on_vad_msg(msg, raw):
                if msg.get("type") == "speech" and utterance_fut_box:
                    fut = utterance_fut_box[0]
                    if not fut.done():
                        vad_core_loop.call_soon_threadsafe(fut.set_result, (time.perf_counter(), bytes(raw)))

            vad_core_loop = asyncio.get_running_loop()
            await vad_core.open("bench_tok", _on_vad_msg)
            stt_direct = SpeechRecognizer()
            vad_stt_latencies: list[float] = []
            cold_vad_stt_ms = 0.0
            transcripts: list[str] = []
            try:
                vad_core.configure_capture(str(ROOT / "resources/silero/silero_vad.onnx"), None)
                assert vad_core.start_audio_capture(), vad_core.audio_error()
                # Cold utterance (greet_day.mp3)
                fut = vad_core_loop.create_future()
                utterance_fut_box[:] = [fut]
                t_feed = time.perf_counter()
                _DualMockWasapi.enqueue_utterance(greet_pcm_16k)
                t_vad, seg = await asyncio.wait_for(fut, timeout=15.0)
                text_cold = await stt_direct.transcribe(seg, 16000)
                cold_vad_stt_ms = round((time.perf_counter() - t_feed) * 1000.0, 2)
                transcripts.append(text_cold)
                assert "добрый день" in text_cold.lower(), f"Unexpected greet_day transcript: {text_cold!r}"

                # 10 warm repeats alternating real repo WAVs (ready.wav & game_mode.wav)
                for idx in range(10):
                    clip = ready_pcm_16k if idx % 2 == 0 else game_pcm_16k
                    fut = vad_core_loop.create_future()
                    utterance_fut_box[:] = [fut]
                    t0 = time.perf_counter()
                    _DualMockWasapi.enqueue_utterance(clip)
                    _tvad, seg = await asyncio.wait_for(fut, timeout=15.0)
                    tr = await stt_direct.transcribe(seg, 16000)
                    vad_stt_latencies.append(round((time.perf_counter() - t0) * 1000.0, 2))
                    if idx < 2:
                        transcripts.append(tr)
            finally:
                vad_core.stop_audio_capture()
                await vad_core.close()

            # 6b. Live Runtime.capture(True) -> Silero VAD -> Vosk -> OS-action volume command -> Silero TTS
            async def _live_voice_command() -> dict:
                assert rt.capture(True), f"capture failed: {rt.capture_error}"
                try:
                    prev_turn = rt.turn
                    t_start = time.perf_counter()
                    if _DualMockWasapi.output_instances:
                        _DualMockWasapi.output_instances[-1].reset_turn(t_start)
                    os_actions.clear()
                    _DualMockWasapi.enqueue_utterance(cmd_pcm_16k)
                    deadline = time.perf_counter() + 25.0
                    while time.perf_counter() < deadline:
                        if rt.turn is not None and rt.turn is not prev_turn:
                            timing = await rt.turn
                            if timing.status == "ok":
                                break
                        await asyncio.sleep(0.05)
                    else:
                        raise TimeoutError("Timed out waiting for live Runtime voice command turn")
                    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                    assert ("set_volume", 42) in os_actions, f"Expected mocked set_volume(42), got {os_actions}"
                    return {
                        "total_ms": total_ms,
                        "stt_ms": round(timing.stt_ms or 0.0, 2),
                        "fast_path_ms": round(timing.fast_path_ms or 0.0, 2),
                        "tts_ttfa_ms": round(timing.tts_ttfa_ms or 0.0, 2),
                        "os_actions": list(os_actions),
                    }
                finally:
                    rt.capture(False)

            live_cmd_metrics = await asyncio.wait_for(run_on_rt(_live_voice_command()), timeout=35.0)

            # 6c. Live Runtime.capture(True) -> Silero VAD -> live_stt Vosk -> fast_path clock -> Silero TTS
            m_full = sampler.mark()

            async def _live_time_command_turn() -> dict:
                assert rt.capture(True), f"capture failed: {rt.capture_error}"
                try:
                    prev_turn = rt.turn
                    t_start = time.perf_counter()
                    _DualMockWasapi.output_instances[-1].reset_turn(t_start)
                    _DualMockWasapi.enqueue_utterance(time_pcm_16k)
                    deadline = time.perf_counter() + 30.0
                    while time.perf_counter() < deadline:
                        if rt.turn is not None and rt.turn is not prev_turn:
                            timing = await rt.turn
                            if timing.status == "ok":
                                break
                        await asyncio.sleep(0.05)
                    else:
                        raise TimeoutError("Timed out waiting for live Runtime clock voice turn")
                    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
                    return {
                        "total_ms": total_ms,
                        "stt_ms": round(timing.stt_ms or 0.0, 2),
                        "fast_path_ms": round(timing.fast_path_ms or 0.0, 2),
                        "tts_ttfa_ms": round(timing.tts_ttfa_ms or 0.0, 2),
                        "full_stack_rss_mib": sampler.current_tree_rss_mib(),
                    }
                finally:
                    rt.capture(False)

            live_time_metrics = await asyncio.wait_for(run_on_rt(_live_time_command_turn()), timeout=40.0)
            full_peak_stats = sampler.summary_since(m_full)

            # 7. Idle Unload (ASTRA_IDLE_SECONDS=2) -> child_count == 0, process is None
            t_unload = time.perf_counter()
            unload_deadline = t_unload + 12.0
            proc = psutil.Process()
            while time.perf_counter() < unload_deadline:
                if rt.local.process is None and rt.core._out is None and not proc.children(recursive=True):
                    break
                await asyncio.sleep(0.15)
            unload_elapsed_s = round(time.perf_counter() - t_unload, 2)
            assert rt.local.process is None, "LocalInference did not unload after idle timeout"
            assert rt.core._out is None, "Output stream did not close after idle timeout"
            assert proc.children(recursive=True) == [], f"Orphan children remain: {proc.children(recursive=True)}"
            after_idle_rss = sampler.current_tree_rss_mib()
        finally:
            rt.close()
            sampler.stop()

    return {
        "threads": threads,
        "idle": {
            "torch_imported": torch_before,
            "children": children_idle,
            **idle_stats,
        },
        "cold_tts": cold_tts,
        "tts_only_rss_mib": tts_only_rss,
        "tts_distinct_30": {
            "unique_digests": len(distinct_digests),
            "min_rms": round(min(r["rms"] for r in distinct_runs), 4),
            "wasapi_ttfa": _stats([r["wasapi_first_pcm_ms"] for r in distinct_runs]),
            "pipeline_ttfa": _stats([r["tts_ttfa_ms"] for r in distinct_runs]),
            "total": _stats([r["total_ms"] for r in distinct_runs]),
        },
        "tts_repeat_30_ram_cache": {
            "identical": len(ram_digests) == 1,
            "wasapi_ttfa": _stats([r["wasapi_first_pcm_ms"] for r in repeat_ram_runs]),
            "total": _stats([r["total_ms"] for r in repeat_ram_runs]),
        },
        "tts_repeat_10_warm_silero": {
            "identical": len(warm_digests) == 1,
            "wasapi_ttfa": _stats([r["wasapi_first_pcm_ms"] for r in repeat_warm_runs]),
            "total": _stats([r["total_ms"] for r in repeat_warm_runs]),
        },
        "tts_tree_resources": tts_peak_stats,
        "cancellation": cancel_metrics,
        "vad_stt_recordings": {
            "cold_ms": cold_vad_stt_ms,
            "warm_10": _stats(vad_stt_latencies),
            "sample_transcripts": transcripts,
        },
        "live_voice_command": live_cmd_metrics,
        "live_time_voice_turn": live_time_metrics,
        "full_stack_tree_resources": full_peak_stats,
        "idle_unload": {
            "elapsed_s": unload_elapsed_s,
            "after_idle_rss_mib": after_idle_rss,
            "children_after": 0,
        },
    }


def _run_parent(thread_counts: list[int]) -> int:
    results = []
    with TemporaryDirectory() as shared_tmp:
        cmd_wav = Path(shared_tmp) / "cmd_vol42.wav"
        cmd_time_wav = Path(shared_tmp) / "cmd_time.wav"
        _generate_command_wavs(cmd_wav, cmd_time_wav)
        for th in thread_counts:
            env = os.environ.copy()
            env.update(
                ASTRA_OFFLINE="1",
                ASTRA_ALLOW_CLOUD="0",
                ASTRA_LLM="local",
                ASTRA_TTS="silero",
                ASTRA_STT="vosk",
                ASTRA_DEVICE="cpu",
                ASTRA_PRELOAD_CHAT="0",
                ASTRA_PRELOAD_VOICE="0",
                ASTRA_IDLE_SECONDS="2",
                ASTRA_TORCH_THREADS=str(th),
                OMP_NUM_THREADS=str(th),
                MKL_NUM_THREADS=str(th),
                OPENBLAS_NUM_THREADS=str(th),
                NUMEXPR_NUM_THREADS=str(th),
                HF_HUB_OFFLINE="1",
                TRANSFORMERS_OFFLINE="1",
                HF_HUB_DISABLE_TELEMETRY="1",
            )
            env.pop("ASTRA_SILERO_MODEL", None)
            proc = subprocess.run(
                [
                    sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                    "--worker", "--threads", str(th),
                    "--cmd-wav", str(cmd_wav), "--cmd-time-wav", str(cmd_time_wav),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
            if proc.returncode != 0:
                print(f"[FAIL threads={th}] exit={proc.returncode}", file=sys.stderr)
                print(proc.stdout, file=sys.stderr)
                print(proc.stderr, file=sys.stderr)
                return proc.returncode or 1
            parsed = None
            for line in proc.stdout.splitlines():
                if line.startswith("BENCH_JSON:"):
                    parsed = json.loads(line[len("BENCH_JSON:"):])
            if parsed is None:
                print(f"[FAIL threads={th}] missing BENCH_JSON output", file=sys.stderr)
                return 2
            results.append(parsed)

    print("\n=== NEON SPRINT 1.3 VOICE PIPELINE BENCHMARK ===")
    header = (
        f"{'Threads':>7} | {'Idle RSS':>8} | {'Cold TTS':>9} | {'30x TTFA p50/p95':>16} | "
        f"{'30x Tot p50/p95':>15} | {'30x RAM p50/p95':>15} | {'Warm10 p50/p95':>14} | "
        f"{'VAD+STT p50/p95':>15} | {'Cancel ms':>9} | {'TTS Peak RSS':>12} | {'Full Peak RSS':>13} | {'Peak CPU':>8}"
    )
    print(header)
    print("-" * len(header))
    for r in results:
        d30 = r["tts_distinct_30"]
        ram30 = r["tts_repeat_30_ram_cache"]
        w10 = r["tts_repeat_10_warm_silero"]
        vad = r["vad_stt_recordings"]["warm_10"]
        print(
            f"{r['threads']:>7} | "
            f"{r['idle']['avg_rss_mib']:>7.1f}M | "
            f"{r['cold_tts']['wasapi_first_pcm_ms']:>8.1f}ms | "
            f"{d30['wasapi_ttfa']['p50_ms']:>7.1f}/{d30['wasapi_ttfa']['p95_ms']:<7.1f} | "
            f"{d30['total']['p50_ms']:>7.1f}/{d30['total']['p95_ms']:<7.1f} | "
            f"{ram30['total']['p50_ms']:>7.1f}/{ram30['total']['p95_ms']:<7.1f} | "
            f"{w10['total']['p50_ms']:>6.1f}/{w10['total']['p95_ms']:<6.1f} | "
            f"{vad['p50_ms']:>7.1f}/{vad['p95_ms']:<7.1f} | "
            f"{r['cancellation']['cancel_ms']:>8.1f} | "
            f"{r['tts_tree_resources']['peak_rss_mib']:>10.1f}M | "
            f"{r['full_stack_tree_resources']['peak_rss_mib']:>11.1f}M | "
            f"{r['full_stack_tree_resources']['peak_cpu_pct']:>7.1f}%"
        )
    print("\nFULL_BENCH_JSON:" + json.dumps(results, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sprint 1.3 voice pipeline benchmark")
    parser.add_argument("--threads", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--cmd-wav", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--cmd-time-wav", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--prepare-cmd-wav", type=Path, nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()

    sys.addaudithook(_loopback_only_audit)
    logging.basicConfig(level=logging.WARNING)

    if args.prepare_cmd_wav is not None:
        _generate_command_wav_inprocess(args.prepare_cmd_wav[0], args.prepare_cmd_wav[1])
        return 0
    if args.worker:
        th = args.threads[0]
        res = asyncio.run(_measure_worker(th, args.cmd_wav, args.cmd_time_wav))
        print("BENCH_JSON:" + json.dumps(res, ensure_ascii=False), flush=True)
        return 0
    return _run_parent(args.threads)


if __name__ == "__main__":
    raise SystemExit(main())

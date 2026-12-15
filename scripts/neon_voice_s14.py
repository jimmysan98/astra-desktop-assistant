"""Sprint 1.4 reproducible voice QA & EchoGate benchmark runner.

Generates multi-speaker Silero speech in an isolated child process (zero Torch
in the parent process), feeds 25 phrases at real-time 32 ms pacing into real
Silero VAD + LiveVosk, benchmarks EchoGate vs the current PortableCore energy
threshold across noise / delayed echo / double-talk mixtures / 16-48 kHz /
abrupt cutoff / timestamp resets, and probes Runtime lifecycle (cold warmup on
first speech, idle unload, device-switch cancellation & rollback).

Writes aggregate telemetry only to COORDINATION/NEON4_VOICE_S14.json (no raw
user audio, transcripts, secrets, or user profile paths).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib
import json
import math
import os
from pathlib import Path
import queue
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

import numpy as np
import onnxruntime as ort
import psutil
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import portable_core  # noqa: E402
from astra_assistant.app import voice_access as app_voice_access  # noqa: E402
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.desktop_api import DesktopAPI  # noqa: E402
from astra_assistant.app.live_stt import LiveVosk  # noqa: E402
from astra_assistant.app.providers.stt import SpeechRecognizer  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402
from astra_assistant.app.voice_activity import EchoGate  # noqa: E402

app_config = importlib.import_module("astra_assistant.app.config")

SILERO_VAD = ROOT / "resources" / "silero" / "silero_vad.onnx"
OUT_JSON = ROOT / "COORDINATION" / "NEON4_VOICE_S14.json"


def _loopback_only(event: str, args: tuple) -> None:
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        host = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if host not in {"127.0.0.1", "::1", "localhost", "", None}:
            raise RuntimeError(f"Blocked non-loopback network call: {event} -> {host!r}")


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (p / 100.0)
    lo = int(math.floor(idx))
    hi = min(len(ordered) - 1, lo + 1)
    frac = idx - lo
    return round(ordered[lo] * (1.0 - frac) + ordered[hi] * frac, 3)


def _tree_rss_mb(proc: psutil.Process) -> float:
    total = proc.memory_info().rss
    for child in proc.children(recursive=True):
        try:
            total += child.memory_info().rss
        except psutil.Error:
            pass
    return round(total / (1024 * 1024), 2)


def _float_to_s16(samples: np.ndarray) -> bytes:
    return np.clip(samples * 32767.0, -32768.0, 32767.0).round().astype("<i2").tobytes()


def _s16_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def _rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples * samples))) if len(samples) else 0.0


def _scale_rms(samples: np.ndarray, target_rms: float) -> np.ndarray:
    cur = _rms(samples)
    if cur <= 1e-9:
        return samples.copy()
    return (samples * (target_rms / cur)).astype(np.float32)


def _resample_linear_float(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or len(samples) == 0:
        return samples.astype(np.float32, copy=False)
    if src_rate > dst_rate:
        n = np.arange(-15, 16, dtype=np.float64)
        cutoff = 0.90 * (dst_rate / float(src_rate))
        kernel = np.sinc(cutoff * n) * cutoff * np.hanning(len(n))
        kernel /= np.sum(kernel)
        samples = np.convolve(samples.astype(np.float64), kernel, mode="same")
    positions = np.arange(0.0, len(samples) - 1.0, float(src_rate) / float(dst_rate))
    idx = np.floor(positions).astype(np.int64)
    frac = positions - idx
    return (samples[idx] + (samples[idx + 1] - samples[idx]) * frac).astype(np.float32)


CORPUS = [
    # 15 wake-addressed phrases (3 per speaker across 5 Silero speakers)
    ("w01", "xenia", True, "Астра, который час?"),
    ("w02", "baya", True, "Астра, сделай громкость тридцать."),
    ("w03", "kseniya", True, "Астра, выключи звук."),
    ("w04", "aidar", True, "Астра, покажи рабочий стол."),
    ("w05", "eugene", True, "Астра, следующий трек."),
    ("w06", "xenia", True, "Астра, сколько сейчас времени?"),
    ("w07", "baya", True, "Астра, сделай потише."),
    ("w08", "kseniya", True, "Астра, включи звук."),
    ("w09", "aidar", True, "Астра, громкость семьдесят пять."),
    ("w10", "eugene", True, "Астра, пауза."),
    ("w11", "xenia", True, "Астра, запомни мой любимый цвет зелёный."),
    ("w12", "baya", True, "Астра, расскажи короткую новость."),
    ("w13", "kseniya", True, "Астра, какая сегодня погода?"),
    ("w14", "aidar", True, "Астра, сделай погромче."),
    ("w15", "eugene", True, "Астра, привет!"),
    # 10 non-addressed / near-miss phrases (2 per speaker across 5 Silero speakers)
    ("n01", "xenia", False, "Астрахань сегодня очень солнечный город."),
    ("n02", "baya", False, "Сегодня на улице отличная погода."),
    ("n03", "kseniya", False, "Подскажи дорогу до вокзала."),
    ("n04", "aidar", False, "Мы вчера смотрели интересный фильм."),
    ("n05", "eugene", False, "Не нужно менять громкость."),
    ("n06", "xenia", False, "Проверь расписание поездов на завтра."),
    ("n07", "baya", False, "Какая температура воды в море?"),
    ("n08", "kseniya", False, "Расскажи о планетах солнечной системы."),
    ("n09", "aidar", False, "Который сейчас может быть час в Лондоне?"),
    ("n10", "eugene", False, "Выключать свет ещё слишком рано."),
]


def _synthesize_corpus_subprocess(out_dir: Path) -> dict[str, tuple[str, bool, np.ndarray]]:
    spec = {cid: (spk, text) for cid, spk, _, text in CORPUS}
    extra = {
        "ref_xenia": ("xenia", "Привет, я Астра. Сейчас расскажу о погоде на завтра и главных новостях."),
        "mix_aidar": ("aidar", "Астра, остановись, скажи который час прямо сейчас."),
        "mix_baya": ("baya", "Астра, сделай громкость сорок и открой заметки."),
        "mix_eugene": ("eugene", "Астра, хватит, поставь музыку на паузу."),
    }
    all_items = {**spec, **extra}
    script = f"""
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT.parent)!r})
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_DEVICE="cpu", ASTRA_TTS="silero", ASTRA_TORCH_THREADS="2")
from astra_assistant.app.providers.tts import SpeechSynthesizer
from astra_assistant.app.providers.stt import _resample

out = Path({str(out_dir)!r})
items = {json.dumps(all_items, ensure_ascii=False)}
async def main():
    tts = SpeechSynthesizer()
    for key, (spk, text) in items.items():
        chunks = [c async for c in tts.synthesize_stream(text, "neutral", spk)]
        pcm16 = _resample(b"".join(c.pcm for c in chunks), chunks[0].sample_rate)
        (out / f"{{key}}.pcm").write_bytes(pcm16)
asyncio.run(main())
"""
    env = os.environ.copy()
    env.update(
        ASTRA_OFFLINE="1",
        ASTRA_ALLOW_CLOUD="0",
        ASTRA_DEVICE="cpu",
        ASTRA_TTS="silero",
        ASTRA_TORCH_THREADS="2",
    )
    subprocess.run([sys.executable, "-X", "utf8", "-c", script], cwd=str(ROOT), env=env, check=True, timeout=180)
    clips: dict[str, tuple[str, bool, np.ndarray]] = {}
    for cid, spk, is_wake, _ in CORPUS:
        clips[cid] = (spk, is_wake, _s16_to_float((out_dir / f"{cid}.pcm").read_bytes()))
    for k, (spk, _) in extra.items():
        clips[k] = (spk, False, _s16_to_float((out_dir / f"{k}.pcm").read_bytes()))
    return clips


def _run_vad_frames(vad_sess: ort.InferenceSession, samples_16k: np.ndarray) -> list[tuple[bytes, float]]:
    state = np.zeros((2, 1, 128), np.float32)
    win = np.zeros((1, 576), np.float32)
    sr = np.array(16000, dtype=np.int64)
    padded_len = ((len(samples_16k) + 511) // 512) * 512
    padded = np.zeros(padded_len, dtype=np.float32)
    padded[: len(samples_16k)] = samples_16k
    out: list[tuple[bytes, float]] = []
    for off in range(0, padded_len, 512):
        chunk = padded[off : off + 512]
        win[0, :64] = win[0, -64:]
        win[0, 64:] = chunk
        prob, state = vad_sess.run(None, {"input": win, "state": state, "sr": sr})
        out.append((_float_to_s16(chunk), float(prob.item())))
    return out


def _bench_paced_vad_live_vosk(
    clips: dict[str, tuple[str, bool, np.ndarray]],
    vad_sess: ort.InferenceSession,
    tmp_root: Path,
) -> dict:
    proc = psutil.Process()
    services = AssistantServices(tmp_root / "svc_live")
    vosk = LiveVosk()
    # Warm Vosk model first on a tiny silence flush? No, measure cold+warm across 25 phrases cleanly,
    # while distinguishing first-phrase cold Vosk vs remaining 24 warm phrases!
    residual_stt_ms_all: list[float] = []
    residual_stt_ms_warm: list[float] = []
    buffered_stt_ms_warm: list[float] = []
    vad_ms_all: list[float] = []
    speech_segments: list[bytes] = []
    wake_expected = 0
    wake_matched = 0
    nonwake_expected = 0
    nonwake_false_accept = 0
    per_speaker: dict[str, dict[str, int]] = {}

    proc.cpu_percent()
    cpu_t0 = time.process_time()
    wall_t0 = time.perf_counter()

    try:
        for idx, (cid, spk, is_wake, _) in enumerate(CORPUS):
            audio = clips[cid][2]
            padded = np.concatenate([np.zeros(2560, dtype=np.float32), audio, np.zeros(11200, dtype=np.float32)])
            # Real-time 32 ms streaming VAD + LiveVosk exactly as PortableCore feeds them
            state = np.zeros((2, 1, 128), np.float32)
            win = np.zeros((1, 576), np.float32)
            sr = np.array(16000, dtype=np.int64)
            speech_buf = bytearray()
            pre = bytearray()
            in_speech = False
            silence = 0
            last_speech_ts = 0.0
            recognized_text = ""
            res_ms = 0.0
            vad_ms = 0.0
            frame_count = ((len(padded) + 511) // 512)
            next_tick = time.perf_counter()

            for f_i in range(frame_count):
                chunk = padded[f_i * 512 : (f_i + 1) * 512]
                if len(chunk) < 512:
                    chunk = np.pad(chunk, (0, 512 - len(chunk)))
                pcm = _float_to_s16(chunk)
                win[0, :64] = win[0, -64:]
                win[0, 64:] = chunk
                prob_arr, state = vad_sess.run(None, {"input": win, "state": state, "sr": sr})
                prob = float(prob_arr.item())
                now = time.perf_counter()
                if prob >= (0.35 if in_speech else 0.60):
                    if not in_speech:
                        in_speech = True
                        speech_buf.extend(pre)
                        pre.clear()
                    speech_buf.extend(pcm)
                    silence = 0
                    last_speech_ts = now
                elif in_speech:
                    silence += 1
                    speech_buf.extend(pcm)
                else:
                    pre.extend(pcm)
                    del pre[:-9600]

                finished = in_speech and (silence >= 12 or len(speech_buf) >= 640000)
                fut = vosk.feed(speech_buf, finished)
                if finished:
                    vad_ms = (now - last_speech_ts) * 1000.0
                    t_wait = time.perf_counter()
                    recognized_text = fut.result(timeout=15)
                    res_ms = (time.perf_counter() - t_wait) * 1000.0
                    break
                next_tick += 0.032
                rem = next_tick - time.perf_counter()
                if rem > 0:
                    time.sleep(rem)

            # Reset LiveVosk state cleanly if last frame fell short
            if not recognized_text and speech_buf:
                fut = vosk.feed(speech_buf, True)
                if fut is not None:
                    recognized_text = fut.result(timeout=15)

            residual_stt_ms_all.append(res_ms)
            if idx > 0:
                residual_stt_ms_warm.append(res_ms)
            vad_ms_all.append(vad_ms)
            speech_segments.append(bytes(speech_buf))

            addressed = services.addressed(recognized_text)[0] if recognized_text else False
            sp = per_speaker.setdefault(spk, {"wake_total": 0, "wake_hit": 0, "nonwake_total": 0, "nonwake_fa": 0})
            if is_wake:
                wake_expected += 1
                sp["wake_total"] += 1
                if addressed:
                    wake_matched += 1
                    sp["wake_hit"] += 1
            else:
                nonwake_expected += 1
                sp["nonwake_total"] += 1
                if addressed:
                    nonwake_false_accept += 1
                    sp["nonwake_fa"] += 1

        wall_elapsed = time.perf_counter() - wall_t0
        cpu_elapsed = time.process_time() - cpu_t0
        rss_active = _tree_rss_mb(proc)
    finally:
        vosk.close()

    rec = SpeechRecognizer()
    try:
        for b_idx, seg in enumerate(speech_segments):
            tb0 = time.perf_counter()
            rec._recognize_vosk(seg, 16000)
            elapsed_buf = (time.perf_counter() - tb0) * 1000.0
            if b_idx > 0:
                buffered_stt_ms_warm.append(elapsed_buf)
    finally:
        rec.release()

    return {
        "phrases_total": len(CORPUS),
        "wake_phrases": wake_expected,
        "wake_exact_recognized": wake_matched,
        "wake_exact_rate": round(wake_matched / max(1, wake_expected), 4),
        "nonwake_phrases": nonwake_expected,
        "nonwake_false_accept": nonwake_false_accept,
        "per_speaker": per_speaker,
        "residual_stt_ms_all": {"p50": _pct(residual_stt_ms_all, 50), "p95": _pct(residual_stt_ms_all, 95), "cold_first": round(residual_stt_ms_all[0], 3)},
        "residual_stt_ms_warm": {"p50": _pct(residual_stt_ms_warm, 50), "p95": _pct(residual_stt_ms_warm, 95)},
        "buffered_vosk_stt_ms_warm": {"p50": _pct(buffered_stt_ms_warm, 50), "p95": _pct(buffered_stt_ms_warm, 95)},
        "vad_ms": {"p50": _pct(vad_ms_all, 50), "p95": _pct(vad_ms_all, 95)},
        "cpu_core_pct": round((cpu_elapsed / max(1e-6, wall_elapsed)) * 100.0, 2),
        "wall_s": round(wall_elapsed, 2),
        "active_rss_mb": rss_active,
    }


def _naive_check(pcm: bytes, prob: float, in_speech: bool, ts: float, last_sound_ts: float, last_level: float) -> bool:
    playing = (ts - last_sound_ts) < 0.18
    samples = _s16_to_float(pcm)
    loud = (not playing) or (_rms(samples) > max(0.02, last_level * 0.4))
    return loud and prob >= (0.35 if in_speech else 0.60)


def _eval_stream(
    vad_sess: ort.InferenceSession,
    mic_16k: np.ndarray,
    ref_samples: np.ndarray | None,
    ref_rate: int,
    ref_chunk_len: int,
    *,
    ref_stop_at_s: float | None = None,
    ref_gain: float = 0.0,
) -> dict:
    del ref_gain
    gate = EchoGate(sample_rate=16000)
    frames = _run_vad_frames(vad_sess, mic_16k)
    ref_16_for_naive = _resample_linear_float(ref_samples, ref_rate, 16000) if ref_samples is not None else None

    obs_times_ms: list[float] = []
    feed_times_ms: list[float] = []
    ref_pos = 0
    ref_pos_16 = 0
    last_sound_ts = -10.0
    last_level = 0.0
    naive_in_speech = False

    gate_interrupts: list[float] = []
    naive_interrupts: list[float] = []
    gate_speech_frames = 0
    gate_echo_frames = 0
    voiced_frames = 0

    for idx, (pcm, prob) in enumerate(frames):
        ts = (idx + 1) * 0.032
        if ref_samples is not None:
            limit_s = ts if ref_stop_at_s is None else min(ts, ref_stop_at_s)
            while (ref_pos / float(ref_rate)) <= limit_s and ref_pos < len(ref_samples):
                c = ref_samples[ref_pos : ref_pos + ref_chunk_len]
                c_bytes = _float_to_s16(c)
                tf0 = time.perf_counter()
                gate.feed_reference(c_bytes, ref_rate, ref_pos / float(ref_rate))
                feed_times_ms.append((time.perf_counter() - tf0) * 1000.0)
                ref_pos += len(c)
            while ref_16_for_naive is not None and (ref_pos_16 / 16000.0) <= limit_s and ref_pos_16 < len(ref_16_for_naive):
                c16 = ref_16_for_naive[ref_pos_16 : ref_pos_16 + 320]
                last_level = _rms(c16)
                last_sound_ts = ref_pos_16 / 16000.0
                ref_pos_16 += len(c16)

        to0 = time.perf_counter()
        d = gate.observe(pcm, ts, prob)
        obs_times_ms.append((time.perf_counter() - to0) * 1000.0)

        if _rms(_s16_to_float(pcm)) >= 0.02 and prob >= 0.50:
            voiced_frames += 1
        if d.speech:
            gate_speech_frames += 1
        if d.echo:
            gate_echo_frames += 1
        if d.interrupt:
            gate_interrupts.append(ts)

        n_speech = _naive_check(pcm, prob, naive_in_speech, ts, last_sound_ts, last_level)
        if n_speech and not naive_in_speech and ((ts - last_sound_ts) < 0.18):
            naive_interrupts.append(ts)
        naive_in_speech = n_speech

    return {
        "frames": len(frames),
        "voiced_frames": voiced_frames,
        "gate_speech_frames": gate_speech_frames,
        "gate_echo_frames": gate_echo_frames,
        "gate_interrupts": gate_interrupts,
        "naive_interrupts": naive_interrupts,
        "obs_ms": obs_times_ms,
        "feed_ms": feed_times_ms,
    }


def _bench_echo_and_barge_in(clips: dict[str, tuple[str, bool, np.ndarray]], vad_sess: ort.InferenceSession) -> dict:
    rng = np.random.default_rng(1402)
    ref_16 = _scale_rms(clips["ref_xenia"][2], 0.16)
    obs_all: list[float] = []
    feed_all: list[float] = []

    scenarios: dict[str, dict] = {}
    false_interrupt_echo = 0
    false_interrupt_naive = 0

    # 1. Background noise (no playback & during playback)
    t_axis = np.arange(len(ref_16), dtype=np.float32) / 16000.0
    noises = {
        "noise_white": rng.normal(0.0, 0.012, len(ref_16)).astype(np.float32),
        "noise_hum": (0.014 * np.sin(2.0 * math.pi * 50.0 * t_axis) + 0.008 * np.sin(2.0 * math.pi * 120.0 * t_axis)).astype(np.float32),
        "noise_pink": _scale_rms(np.cumsum(rng.normal(0.0, 0.005, len(ref_16))).astype(np.float32), 0.012),
    }
    for name, sig in noises.items():
        r = _eval_stream(vad_sess, sig, ref_16, 16000, 320)
        obs_all.extend(r["obs_ms"])
        feed_all.extend(r["feed_ms"])
        scenarios[name] = {
            "gate_false_interrupts": len(r["gate_interrupts"]),
            "naive_false_interrupts": len(r["naive_interrupts"]),
        }

    # 2. Delayed & filtered echo across 16 / 24 / 44.1 / 48 kHz
    rate_configs = [(16000, 320, 96), (24000, 480, 120), (44100, 1024, 160), (48000, 960, 220)]
    for rate, chunk_len, delay_ms in rate_configs:
        delay_samp = int(round(delay_ms * 16))
        echo = np.zeros(len(ref_16) + delay_samp, dtype=np.float32)
        echo[delay_samp:] = 0.85 * ref_16
        ref_sr = _resample_linear_float(ref_16, 16000, rate)
        r = _eval_stream(vad_sess, echo, ref_sr, rate, chunk_len)
        obs_all.extend(r["obs_ms"])
        feed_all.extend(r["feed_ms"])
        false_interrupt_echo += len(r["gate_interrupts"])
        false_interrupt_naive += len(r["naive_interrupts"])
        scenarios[f"delayed_echo_{rate}hz_{delay_ms}ms"] = {
            "voiced_frames": r["voiced_frames"],
            "echo_detected_frames": r["gate_echo_frames"],
            "gate_false_interrupts": len(r["gate_interrupts"]),
            "naive_false_interrupts": len(r["naive_interrupts"]),
        }

    # 3. Near-equal level mixtures (-3, 0, +3 dB) & 4 sample rates
    user_pairs = [
        ("aidar", -3.0, 16000, 320),
        ("baya", 0.0, 24000, 480),
        ("eugene", 0.0, 44100, 1024),
        ("aidar", 3.0, 48000, 960),
    ]
    onset_latencies_ms: list[float] = []
    barge_in_total = 0
    barge_in_hits = 0
    naive_barge_hits = 0
    echo_rms = _rms(0.85 * ref_16)
    delay_samp = int(0.100 * 16000)
    lead_echo = np.zeros(len(ref_16) + delay_samp, dtype=np.float32)
    lead_echo[delay_samp:] = 0.85 * ref_16
    user_start_s = 0.90
    user_start_samp = int(user_start_s * 16000)

    for spk_key, snr_db, rate, chunk_len in user_pairs:
        barge_in_total += 1
        user = _scale_rms(clips[f"mix_{spk_key}"][2], echo_rms * (10.0 ** (snr_db / 20.0)))
        mix = lead_echo.copy()
        end_i = min(len(mix), user_start_samp + len(user))
        mix[user_start_samp:end_i] += user[: end_i - user_start_samp]
        ref_sr = _resample_linear_float(ref_16, 16000, rate)
        r = _eval_stream(vad_sess, mix, ref_sr, rate, chunk_len)
        obs_all.extend(r["obs_ms"])
        feed_all.extend(r["feed_ms"])

        pre_false = sum(1 for t in r["gate_interrupts"] if t < user_start_s - 0.02)
        valid_int = [t for t in r["gate_interrupts"] if t >= user_start_s - 0.02]
        n_valid_int = [t for t in r["naive_interrupts"] if t >= user_start_s - 0.02]
        if valid_int:
            barge_in_hits += 1
            onset_latencies_ms.append((valid_int[0] - user_start_s) * 1000.0)
        if n_valid_int:
            naive_barge_hits += 1

        scenarios[f"mixture_{spk_key}_{snr_db:+.0f}db_{rate}hz"] = {
            "pre_double_talk_false_interrupts": pre_false,
            "barge_in_detected": bool(valid_int),
            "onset_delay_ms": round((valid_int[0] - user_start_s) * 1000.0, 1) if valid_int else None,
            "naive_detected": bool(n_valid_int),
        }

    # 4. Independent speech (headphones during playback)
    u_hp = _scale_rms(clips["mix_aidar"][2], 0.16)
    r_hp = _eval_stream(vad_sess, u_hp, ref_16, 16000, 320)
    scenarios["independent_speech_headphones"] = {
        "barge_in_detected": bool(r_hp["gate_interrupts"]),
        "interrupt_frames": len(r_hp["gate_interrupts"]),
        "echo_false_frames": r_hp["gate_echo_frames"],
    }

    # 5. Abrupt playback cutoff + immediate echo tail + delayed independent user speech
    cutoff_s = 0.90
    cutoff_samp = int(cutoff_s * 16000)
    mic_cut = np.zeros(int(2.0 * 16000), dtype=np.float32)
    mic_cut[delay_samp : delay_samp + cutoff_samp] = 0.85 * ref_16[:cutoff_samp]
    u_after = _scale_rms(clips["mix_aidar"][2], 0.14)
    u_start = int(1.35 * 16000)
    u_end = min(len(mic_cut), u_start + len(u_after))
    mic_cut[u_start:u_end] += u_after[: u_end - u_start]
    r_cut = _eval_stream(vad_sess, mic_cut, ref_16, 16000, 320, ref_stop_at_s=cutoff_s)
    scenarios["abrupt_cutoff"] = {
        "tail_false_interrupts": sum(1 for t in r_cut["gate_interrupts"] if t <= 1.25),
        "post_cutoff_user_speech_frames": r_cut["gate_speech_frames"],
    }

    # 6. Timestamp backward/forward resets
    gate_rst = EchoGate(sample_rate=16000)
    gate_rst.feed_reference(_float_to_s16(ref_16[:320]), 16000, 5.0)
    gate_rst.feed_reference(_float_to_s16(ref_16[:320]), 16000, 0.2)
    d_back = gate_rst.observe(_float_to_s16(0.85 * ref_16[:512]), 0.232, 0.85)
    gate_rst.feed_reference(_float_to_s16(ref_16[:320]), 16000, 90.0)
    d_fwd = gate_rst.observe(_float_to_s16(0.85 * ref_16[:512]), 90.032, 0.85)
    scenarios["timestamp_reset"] = {
        "backward_suppressed": (not d_back.interrupt and not d_back.speech),
        "forward_suppressed": (not d_fwd.interrupt and not d_fwd.speech),
    }

    return {
        "scenarios": scenarios,
        "summary": {
            "gate_echo_false_interrupts": false_interrupt_echo,
            "naive_echo_false_interrupts": false_interrupt_naive,
            "gate_barge_in_detected": barge_in_hits,
            "gate_barge_in_total": barge_in_total,
            "gate_barge_in_missed": barge_in_total - barge_in_hits,
            "naive_barge_in_detected": naive_barge_hits,
            "barge_in_onset_delay_ms": {
                "p50": _pct(onset_latencies_ms, 50),
                "p95": _pct(onset_latencies_ms, 95),
            },
            "observe_ms": {"p50": _pct(obs_all, 50), "p95": _pct(obs_all, 95)},
            "feed_reference_ms": {"p50": _pct(feed_all, 50), "p95": _pct(feed_all, 95)},
        },
    }


class _PacedMic:
    def __init__(self):
        self.q: queue.Queue[bytes] = queue.Queue()

    def push(self, pcm: bytes) -> None:
        for off in range(0, len(pcm), 1024):
            self.q.put(pcm[off : off + 1024].ljust(1024, b"\x00"))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, count: int):
        time.sleep(count / 16000.0)
        try:
            b = self.q.get_nowait()
        except queue.Empty:
            b = b"\x00" * (count * 2)
        return b[: count * 2].ljust(count * 2, b"\x00"), False


class _CaptureOut:
    def __init__(self, rate: int):
        self.samplerate = rate
        self.samples = 0

    def start(self):
        pass

    def write(self, pcm: bytes):
        self.samples += len(pcm) // 2

    def close(self):
        pass


def _probe_runtime_lifecycle(clips: dict[str, tuple[str, bool, np.ndarray]], tmp_dir: Path) -> dict:
    proc = psutil.Process()
    idle_rss = _tree_rss_mb(proc)
    assert "torch" not in sys.modules
    assert "transformers" not in sys.modules

    app_config.USER_CONFIG_FILE = tmp_dir / "rt_config.json"
    app_voice_access.USER_CONFIG_FILE = tmp_dir / "rt_config.json"
    app_config.config.voice_id = "xenia"
    os.environ["ASTRA_MEMORY_DB"] = str(tmp_dir / "rt_memory.sqlite")
    os.environ["ASTRA_IDLE_SECONDS"] = "3"
    os.environ["ASTRA_PRELOAD_VOICE"] = "0"

    mic1 = _PacedMic()
    mic2 = _PacedMic()

    def fake_wasapi(direction: str, rate: int, dev: str = ""):
        if direction == "output":
            return _CaptureOut(rate)
        if dev == "BrokenMic":
            raise RuntimeError("Missing device")
        return mic2 if dev == "MicTwo" else mic1

    speech_pcm = _float_to_s16(
        np.concatenate([np.zeros(1600, dtype=np.float32), clips["w11"][2], np.zeros(9600, dtype=np.float32)])
    )

    with patch.object(portable_core, "_wasapi", fake_wasapi):
        rt = Runtime(None, lambda _: None)
        api = DesktopAPI()
        api._runtime = rt
        api.get_microphones = lambda: ["MicOne", "MicTwo", "BrokenMic"]
        rt.start()
        try:
            async def run_flow():
                async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                    await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                    assert json.loads(await ws.recv())["type"] == "ready"
                    assert rt.local.process is None
                    assert await asyncio.to_thread(rt.capture, True)
                    t0 = time.perf_counter()
                    proc.cpu_percent()
                    mic1.push(speech_pcm)
                    warmup_started_on_speech = False
                    turn_ms = 0.0
                    peak_rss = _tree_rss_mb(proc)
                    async with asyncio.timeout(45):
                        while True:
                            peak_rss = max(peak_rss, _tree_rss_mb(proc))
                            if rt.mic_warmup is not None:
                                warmup_started_on_speech = True
                            msg = json.loads(await ws.recv())
                            if msg["type"] in ("telemetry", "mic.level", "mic.state", "speech.start"):
                                continue
                            if msg["type"] == "chat.done":
                                turn_ms = (time.perf_counter() - t0) * 1000.0
                                break
                    gen0 = rt._listening_generation
                    switch_ok = api.save_profile(dict(rt.services.profile, microphone="MicTwo")) == {"ok": True}
                    gen1 = rt._listening_generation
                    fail_res = api.save_profile(dict(rt.services.profile, microphone="BrokenMic"))
                    rollback_ok = ("error" in fail_res) and rt.core.microphone == "MicTwo" and rt.core.capture_running()

                    assert await asyncio.to_thread(rt.capture, False)
                    t_idle = time.perf_counter()
                    unloaded = False
                    while time.perf_counter() - t_idle < 10.0:
                        if rt.local.process is None and rt.core._out is None and not proc.children(recursive=True):
                            unloaded = True
                            break
                        await asyncio.sleep(0.15)
                    unload_s = time.perf_counter() - t_idle
                    after_unload_rss = _tree_rss_mb(proc)
                    return {
                        "idle_rss_mb_before_speech": idle_rss,
                        "warmup_started_on_first_speech": warmup_started_on_speech,
                        "first_speech_cold_turn_ms": round(turn_ms, 1),
                        "peak_tree_rss_mb": peak_rss,
                        "idle_unloaded": unloaded,
                        "unload_elapsed_s": round(unload_s, 2),
                        "after_unload_rss_mb": after_unload_rss,
                        "device_switch_ok": switch_ok and (gen1 > gen0),
                        "device_switch_rollback_ok": rollback_ok,
                        "torch_in_parent": "torch" in sys.modules,
                        "transformers_in_parent": "transformers" in sys.modules,
                        "local_chat_in_parent": "astra_assistant.app.local_chat" in sys.modules,
                    }

            return asyncio.run(run_flow())
        finally:
            rt.close()


def main() -> None:
    os.environ.update(
        ASTRA_OFFLINE="1",
        ASTRA_ALLOW_CLOUD="0",
        ASTRA_DEVICE="cpu",
        ASTRA_TTS="silero",
        ASTRA_STT="vosk",
        ASTRA_TORCH_THREADS="2",
        ASTRA_PRELOAD_VOICE="0",
    )
    sys.addaudithook(_loopback_only)

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    vad_sess = ort.InferenceSession(str(SILERO_VAD), sess_options=opts, providers=["CPUExecutionProvider"])

    with TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        clips = _synthesize_corpus_subprocess(tmp_dir)
        # Measure runtime lifecycle BEFORE LiveVosk enters parent RSS so idle_rss is clean!
        lifecycle = _probe_runtime_lifecycle(clips, tmp_dir)
        live_stt = _bench_paced_vad_live_vosk(clips, vad_sess, tmp_dir)
        echo_bench = _bench_echo_and_barge_in(clips, vad_sess)

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": sys.version.split()[0],
            "torch_threads": 2,
            "mode": "offline_local_mocks_no_hardware_mic_or_speakers",
        },
        "runtime_lifecycle": lifecycle,
        "live_vad_vosk_25_phrases": live_stt,
        "echo_gate_vs_portable_core": echo_bench,
    }
    OUT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"written": str(OUT_JSON), "summary": echo_bench["summary"], "lifecycle": lifecycle, "live_stt": {k: v for k, v in live_stt.items() if k != "per_speaker"}}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

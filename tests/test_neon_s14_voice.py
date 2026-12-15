"""Sprint 1.4 QA & verification suite for EchoGate, Silero VAD, LiveVosk, and Runtime."""
from __future__ import annotations

import ast
import asyncio
import importlib
import io
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import numpy as np
import onnxruntime as ort
import psutil
import pytest
from websockets.asyncio.client import connect

from astra_assistant.app import portable_core
from astra_assistant.app import voice_access as app_voice_access
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.live_stt import LiveVosk
from astra_assistant.app.providers.stt import _resample
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.voice_access import VoiceAccess
from astra_assistant.app.voice_activity import Decision, EchoGate

app_config = importlib.import_module("astra_assistant.app.config")

ROOT = Path(__file__).resolve().parents[1]
SILERO_VAD = ROOT / "resources" / "silero" / "silero_vad.onnx"

_AUDIT_ENABLED = False
_AUDIT_INSTALLED = False


def _loopback_audit(event: str, args: tuple) -> None:
    if not _AUDIT_ENABLED:
        return
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        host = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if host not in {"127.0.0.1", "::1", "localhost", "", None}:
            raise RuntimeError(f"Blocked external network call in offline S1.4 QA: {event} -> {host!r}")


@pytest.fixture(autouse=True)
def _isolated_offline_env(tmp_path, monkeypatch):
    global _AUDIT_ENABLED, _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_audit)
        _AUDIT_INSTALLED = True
    _AUDIT_ENABLED = True
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_TORCH_THREADS", "2")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setattr(app_config, "USER_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(app_voice_access, "USER_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(app_config.config, "voice_id", "xenia")
    try:
        yield
    finally:
        _AUDIT_ENABLED = False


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
    out = samples[idx] + (samples[idx + 1] - samples[idx]) * frac
    return out.astype(np.float32)


def _float_to_s16(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples * 32767.0, -32768.0, 32767.0).round().astype("<i2")
    return clipped.tobytes()


def _s16_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def _rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples * samples))) if len(samples) else 0.0


def _scale_rms(samples: np.ndarray, target_rms: float) -> np.ndarray:
    cur = _rms(samples)
    if cur <= 1e-9:
        return samples.copy()
    return (samples * (target_rms / cur)).astype(np.float32)


def _silero_vad_probs(samples_16k: np.ndarray) -> list[tuple[bytes, float]]:
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    sess = ort.InferenceSession(str(SILERO_VAD), sess_options=opts, providers=["CPUExecutionProvider"])
    state = np.zeros((2, 1, 128), np.float32)
    win = np.zeros((1, 576), np.float32)
    sr = np.array(16000, dtype=np.int64)
    frames: list[tuple[bytes, float]] = []
    padded_len = ((len(samples_16k) + 511) // 512) * 512
    padded = np.zeros(padded_len, dtype=np.float32)
    padded[: len(samples_16k)] = samples_16k
    for off in range(0, padded_len, 512):
        chunk = padded[off : off + 512]
        win[0, :64] = win[0, -64:]
        win[0, 64:] = chunk
        prob, state = sess.run(None, {"input": win, "state": state, "sr": sr})
        frames.append((_float_to_s16(chunk), float(prob.item())))
    return frames


def _naive_portable_core_loud(mic_pcm: bytes, playing: bool, last_ref_level: float) -> bool:
    """Faithful replica of current PortableCore line 227 threshold."""
    if not playing:
        return True
    samples = _s16_to_float(mic_pcm)
    return _rms(samples) > max(0.02, last_ref_level * 0.4)


@pytest.fixture(scope="module")
def silero_clips(tmp_path_factory) -> dict[str, np.ndarray]:
    """Synthesize clean Russian speech clips in an isolated child process so torch stays out of pytest."""
    out_dir = tmp_path_factory.mktemp("silero_s14_clips")
    code = f"""
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT.parent)!r})
os.environ.update(ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_DEVICE="cpu", ASTRA_TTS="silero", ASTRA_TORCH_THREADS="2")
from astra_assistant.app.providers.tts import SpeechSynthesizer
from astra_assistant.app.providers.stt import _resample

out = Path({str(out_dir)!r})
tts = SpeechSynthesizer()
items = {{
    "assistant_xenia": ("Привет, я Астра. Сейчас расскажу о погоде на завтра и главных новостях.", "xenia"),
    "user_aidar": ("Астра, остановись, скажи который час прямо сейчас.", "aidar"),
    "user_baya": ("Астра, сделай громкость сорок и открой заметки.", "baya"),
    "user_wake_xenia": ("Астра, который час?", "xenia"),
}}
async def build():
    for name, (text, spk) in items.items():
        chunks = [c async for c in tts.synthesize_stream(text, "neutral", spk)]
        pcm16 = _resample(b"".join(c.pcm for c in chunks), chunks[0].sample_rate)
        (out / f"{{name}}.pcm").write_bytes(pcm16)
asyncio.run(build())
"""
    env = os.environ.copy()
    env.update(
        ASTRA_OFFLINE="1",
        ASTRA_ALLOW_CLOUD="0",
        ASTRA_DEVICE="cpu",
        ASTRA_TTS="silero",
        ASTRA_TORCH_THREADS="2",
    )
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert proc.returncode == 0
    clips: dict[str, np.ndarray] = {}
    for p in out_dir.glob("*.pcm"):
        clips[p.stem] = _s16_to_float(p.read_bytes())
    return clips


def test_decision_contract_and_input_validation():
    gate = EchoGate()
    assert gate.sample_rate == 16000
    d_empty = gate.observe(b"", 1.0, 0.9)
    assert isinstance(d_empty, Decision)
    assert d_empty == Decision(speech=False, echo=False, interrupt=False, confidence=0.0)

    # Empty feed_reference is safe no-op
    gate.feed_reference(b"", 24000, 1.0)

    with pytest.raises(ValueError):
        EchoGate(sample_rate=4000)
    with pytest.raises(ValueError):
        gate.feed_reference(b"\x00\x01\x02", 16000, 1.0)
    with pytest.raises(ValueError):
        gate.feed_reference(b"\x00\x00", 4000, 1.0)
    with pytest.raises(ValueError):
        gate.feed_reference(b"\x00\x00", 16000, float("nan"))
    with pytest.raises(ValueError):
        gate.observe(b"\x00", 1.0, 0.5)
    with pytest.raises(ValueError):
        gate.observe(b"\x00\x00", 1.0, float("inf"))


def test_echo_gate_bounded_memory_and_thread_safety(silero_clips):
    gate = EchoGate(sample_rate=16000, max_reference_s=1.0)
    cap_bytes = gate._ring.nbytes
    assert cap_bytes <= 80 * 1024  # 16000 * 4 B = 64000 B

    ref_48 = _float_to_s16(_resample_linear_float(silero_clips["assistant_xenia"], 16000, 48000))
    frame_0 = _float_to_s16(silero_clips["assistant_xenia"][:512])
    errors: list[BaseException] = []
    done = threading.Event()

    def writer():
        try:
            ts = 10.0
            step_bytes = 960 * 2  # 20 ms at 48 kHz
            for rep in range(25):  # > 30 seconds total
                for off in range(0, len(ref_48) - step_bytes, step_bytes):
                    gate.feed_reference(ref_48[off : off + step_bytes], 48000, ts)
                    ts += 0.020
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    def reader():
        try:
            ts = 10.0
            while not done.is_set():
                d = gate.observe(frame_0, ts, 0.85)
                assert isinstance(d, Decision)
                assert 0.0 <= d.confidence <= 1.0
                ts += 0.032
                time.sleep(0.0005)
        except BaseException as exc:
            errors.append(exc)

    wt = threading.Thread(target=writer)
    rt = threading.Thread(target=reader)
    wt.start()
    rt.start()
    wt.join(timeout=15)
    done.set()
    rt.join(timeout=15)
    assert not errors
    assert gate._ring.nbytes == cap_bytes
    assert gate._valid == gate._capacity


def test_echo_gate_background_noise_zero_false_interrupts(silero_clips):
    rng = np.random.default_rng(1401)
    ref = _scale_rms(silero_clips["assistant_xenia"], 0.14)
    dur_s = len(ref) / 16000.0
    n_samples = len(ref)

    t = np.arange(n_samples, dtype=np.float32) / 16000.0
    white = rng.normal(0.0, 0.010, n_samples).astype(np.float32)
    hum = (0.014 * np.sin(2.0 * math.pi * 50.0 * t) + 0.008 * np.sin(2.0 * math.pi * 120.0 * t)).astype(np.float32)
    pink = np.cumsum(rng.normal(0.0, 0.004, n_samples)).astype(np.float32)
    pink = _scale_rms(pink - np.mean(pink), 0.012)

    for label, noise in (("white", white), ("hum", hum), ("pink", pink)):
        # Case A: noise only, no playback
        gate = EchoGate()
        for idx, (pcm, prob) in enumerate(_silero_vad_probs(noise)):
            # Stress even elevated accidental VAD probability against low-SNR stationary noise floor
            d = gate.observe(pcm, (idx + 1) * 0.032, min(prob, 0.45))
            assert not d.interrupt, f"{label} produced interrupt with no playback"
            assert not d.speech, f"{label} classified as speech"

        # Case B: playback active (muted speaker or very faint leakage + noise)
        gate_pb = EchoGate()
        for off in range(0, len(ref), 320):
            chunk = ref[off : off + 320]
            gate_pb.feed_reference(_float_to_s16(chunk), 16000, off / 16000.0)
        false_int = 0
        for idx, (pcm, prob) in enumerate(_silero_vad_probs(noise)):
            d = gate_pb.observe(pcm, (idx + 1) * 0.032, prob)
            if d.interrupt:
                false_int += 1
        assert false_int == 0, f"{label} caused {false_int} false interrupts during playback on {dur_s:.1f}s clip"


@pytest.mark.parametrize("delay_ms", [32, 96, 180, 280])
@pytest.mark.parametrize("gain", [0.35, 0.85, -0.8, 1.25])
def test_echo_gate_delayed_and_inverted_echo_suppressed(silero_clips, delay_ms, gain):
    ref = _scale_rms(silero_clips["assistant_xenia"], 0.16)
    delay_samp = int(round(delay_ms * 16))
    echo = np.zeros(len(ref) + delay_samp + 1024, dtype=np.float32)
    echo[delay_samp : delay_samp + len(ref)] = gain * ref
    # Mild 1-pole acoustic LPF coloration + low ambient floor
    color = np.empty_like(echo)
    prev = 0.0
    for i, s in enumerate(echo):
        prev = 0.78 * s + 0.22 * prev
        color[i] = prev
    color += np.random.default_rng(delay_ms).normal(0.0, 0.002, len(color)).astype(np.float32)

    gate = EchoGate()
    ref_chunk = 320
    # Feed ref chunk-by-chunk synchronized by timestamp
    ref_pos = 0
    false_interrupts = 0
    echo_hits = 0
    active_voiced_frames = 0
    for idx, (pcm, prob) in enumerate(_silero_vad_probs(color[: len(ref) + delay_samp])):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            c = ref[ref_pos : ref_pos + ref_chunk]
            gate.feed_reference(_float_to_s16(c), 16000, ref_pos / 16000.0)
            ref_pos += len(c)
        d = gate.observe(pcm, ts, prob)
        if _rms(_s16_to_float(pcm)) >= 0.02 and prob >= 0.5:
            active_voiced_frames += 1
            if d.echo:
                echo_hits += 1
        assert not d.interrupt, f"False interrupt at delay={delay_ms}ms gain={gain} ts={ts:.3f}"
        assert not d.speech, f"False speech at delay={delay_ms}ms gain={gain} ts={ts:.3f}"
    assert false_interrupts == 0
    assert active_voiced_frames > 10
    assert echo_hits / active_voiced_frames >= 0.85


@pytest.mark.parametrize("rate,chunk_len", [(16000, 320), (24000, 480), (44100, 1024), (48000, 960)])
def test_echo_gate_sample_rates_16_24_441_48_khz(silero_clips, rate, chunk_len):
    ref_16 = _scale_rms(silero_clips["assistant_xenia"], 0.16)
    ref_sr = _resample_linear_float(ref_16, 16000, rate)
    delay_samp = int(round(0.120 * 16000))  # 120 ms acoustic delay
    mic_echo = np.zeros(len(ref_16) + delay_samp, dtype=np.float32)
    mic_echo[delay_samp : delay_samp + len(ref_16)] = 0.85 * ref_16

    # 1) Pure delayed echo must produce 0 false interrupts at any output sample rate
    gate = EchoGate(sample_rate=16000)
    ref_pos = 0
    voiced_echo_frames = 0
    echo_detected_frames = 0
    for idx, (pcm, prob) in enumerate(_silero_vad_probs(mic_echo)):
        ts = (idx + 1) * 0.032
        while (ref_pos / float(rate)) <= ts and ref_pos < len(ref_sr):
            c = ref_sr[ref_pos : ref_pos + chunk_len]
            gate.feed_reference(_float_to_s16(c), rate, ref_pos / float(rate))
            ref_pos += len(c)
        d = gate.observe(pcm, ts, prob)
        if _rms(_s16_to_float(pcm)) >= 0.02 and prob >= 0.5:
            voiced_echo_frames += 1
            if d.echo:
                echo_detected_frames += 1
        assert not d.interrupt, f"False barge-in at {rate} Hz ts={ts:.3f}"
    assert voiced_echo_frames > 10
    assert echo_detected_frames / voiced_echo_frames >= 0.85

    # 2) Double-talk mixture at 0 dB must reliably interrupt at this sample rate
    user = _scale_rms(silero_clips["user_aidar"], 0.16)
    start_user = int(0.80 * 16000)
    mic_mix = mic_echo.copy()
    end_user = min(len(mic_mix), start_user + len(user))
    mic_mix[start_user:end_user] += user[: end_user - start_user]

    gate_dt = EchoGate(sample_rate=16000)
    ref_pos = 0
    interrupts = []
    double_talk_echo_seen = False
    for idx, (pcm, prob) in enumerate(_silero_vad_probs(mic_mix)):
        ts = (idx + 1) * 0.032
        while (ref_pos / float(rate)) <= ts and ref_pos < len(ref_sr):
            c = ref_sr[ref_pos : ref_pos + chunk_len]
            gate_dt.feed_reference(_float_to_s16(c), rate, ref_pos / float(rate))
            ref_pos += len(c)
        d = gate_dt.observe(pcm, ts, prob)
        if ts < 0.78:
            assert not d.interrupt, f"Premature interrupt before user started at {rate} Hz"
        else:
            if d.interrupt:
                interrupts.append(ts)
                if d.echo:
                    double_talk_echo_seen = True
    assert interrupts, f"Missed 0 dB double-talk barge-in at {rate} Hz"
    assert double_talk_echo_seen, f"Did not flag echo component alongside user speech at {rate} Hz"


def test_echo_gate_independent_speech_and_near_equal_mixtures(silero_clips):
    ref = _scale_rms(silero_clips["assistant_xenia"], 0.15)
    user = _scale_rms(silero_clips["user_aidar"], 0.15)

    # 1) Independent user speech, NO playback -> speech=True, echo=False, interrupt=False
    gate_idle = EchoGate()
    idle_speech_frames = 0
    for idx, (pcm, prob) in enumerate(_silero_vad_probs(user)):
        d = gate_idle.observe(pcm, (idx + 1) * 0.032, prob)
        assert not d.echo
        assert not d.interrupt
        if d.speech:
            idle_speech_frames += 1
    assert idle_speech_frames >= 12

    # 2) Independent user speech DURING active playback (headphones, zero mic leakage) -> interrupt=True, echo=False
    gate_hp = EchoGate()
    ref_pos = 0
    hp_interrupts = 0
    for idx, (pcm, prob) in enumerate(_silero_vad_probs(user)):
        ts = (idx + 1) * 0.032
        while ref_pos / 16000.0 <= ts and ref_pos < len(ref):
            c = ref[ref_pos : ref_pos + 320]
            gate_hp.feed_reference(_float_to_s16(c), 16000, ref_pos / 16000.0)
            ref_pos += len(c)
        d = gate_hp.observe(pcm, ts, prob)
        assert not d.echo
        if d.interrupt:
            assert d.speech
            hp_interrupts += 1
    assert hp_interrupts >= 10

    # 3) Near-equal mixtures: -3 dB, 0 dB, +3 dB user-to-echo ratios (after 0.8s pure echo lead-in)
    delay = 1440  # 90 ms
    pure_echo = np.zeros(len(ref) + delay, dtype=np.float32)
    pure_echo[delay : delay + len(ref)] = 0.85 * ref
    echo_rms_ref = _rms(0.85 * ref)
    user_offset = int(0.85 * 16000)

    for snr_db in (-3.0, 0.0, 3.0):
        target_user_rms = echo_rms_ref * (10.0 ** (snr_db / 20.0))
        u_scaled = _scale_rms(silero_clips["user_baya"], target_user_rms)
        mix = pure_echo.copy()
        end_idx = min(len(mix), user_offset + len(u_scaled))
        mix[user_offset:end_idx] += u_scaled[: end_idx - user_offset]

        gate_mix = EchoGate()
        ref_pos = 0
        triggered = False
        double_talk_with_echo = False
        for idx, (pcm, prob) in enumerate(_silero_vad_probs(mix)):
            ts = (idx + 1) * 0.032
            while ref_pos / 16000.0 <= ts and ref_pos < len(ref):
                c = ref[ref_pos : ref_pos + 320]
                gate_mix.feed_reference(_float_to_s16(c), 16000, ref_pos / 16000.0)
                ref_pos += len(c)
            d = gate_mix.observe(pcm, ts, prob)
            if ts < 0.82:
                assert not d.interrupt, f"False trigger before double-talk in {snr_db} dB mixture"
            elif d.interrupt:
                triggered = True
                assert d.speech
                if d.echo:
                    double_talk_with_echo = True
        assert triggered, f"Failed to detect {snr_db} dB double-talk mixture"
        assert double_talk_with_echo, f"Expected overlapping echo+speech classification in {snr_db} dB mixture"


def test_echo_gate_abrupt_playback_cutoff_and_timestamp_resets(silero_clips):
    ref = _scale_rms(silero_clips["assistant_xenia"], 0.16)
    delay = 1600  # 100 ms acoustic delay
    cutoff_samp = int(0.90 * 16000)

    # Playback cuts off abruptly at 0.90s, but delayed echo tail arrives until 1.00s.
    mic = np.zeros(int(1.80 * 16000), dtype=np.float32)
    mic[delay : delay + cutoff_samp] = 0.90 * ref[:cutoff_samp]
    user = _scale_rms(silero_clips["user_aidar"], 0.14)
    user_start = int(1.30 * 16000)
    end_u = min(len(mic), user_start + len(user))
    mic[user_start:end_u] += user[: end_u - user_start]

    gate = EchoGate(tail_hold_s=0.30)
    ref_pos = 0
    user_detected = False
    for idx, (pcm, prob) in enumerate(_silero_vad_probs(mic)):
        ts = (idx + 1) * 0.032
        while ref_pos / 16000.0 <= ts and ref_pos < cutoff_samp:
            c = ref[ref_pos : min(cutoff_samp, ref_pos + 320)]
            gate.feed_reference(_float_to_s16(c), 16000, ref_pos / 16000.0)
            ref_pos += len(c)
        d = gate.observe(pcm, ts, prob)
        if ts <= 1.15:
            assert not d.interrupt, f"Echo tail after abrupt cutoff triggered false interrupt at ts={ts:.3f}"
        if ts >= 1.35 and prob >= 0.65 and d.speech:
            user_detected = True
            assert not d.echo
            assert not d.interrupt  # past tail_hold_s after cutoff
    assert user_detected

    # Timestamp jumps (backward reset + large forward jump) recover cleanly on both sides
    gate.feed_reference(_float_to_s16(ref[:320]), 16000, 0.20)  # backward jump from ~0.90 -> 0.20
    gate.feed_reference(_float_to_s16(ref[320:640]), 16000, 0.22)
    d_after_back = gate.observe(_float_to_s16(0.9 * ref[:512]), 0.232, 0.85)
    assert isinstance(d_after_back, Decision)
    assert not d_after_back.interrupt

    gate.feed_reference(_float_to_s16(ref[:320]), 16000, 50.0)  # large forward jump
    d_after_fwd = gate.observe(_float_to_s16(0.9 * ref[:512]), 50.032, 0.85)
    assert isinstance(d_after_fwd, Decision)
    assert not d_after_fwd.interrupt


def test_echo_gate_outperforms_portable_core_threshold(silero_clips):
    """Compare EchoGate vs current PortableCore playing<0.18 + 0.4*level threshold on delayed echo."""
    ref = _scale_rms(silero_clips["assistant_xenia"], 0.16)
    delay = 2880  # 180 ms delay (matches PortableCore window boundary & syllable pauses)
    mic = np.zeros(len(ref) + delay, dtype=np.float32)
    mic[delay : delay + len(ref)] = 0.85 * ref

    gate = EchoGate()
    ref_pos = 0
    gate_false = 0
    naive_false = 0
    last_ref_level = 0.0
    last_sound_ts = -10.0

    for idx, (pcm, prob) in enumerate(_silero_vad_probs(mic)):
        ts = (idx + 1) * 0.032
        while ref_pos / 16000.0 <= ts and ref_pos < len(ref):
            c = ref[ref_pos : ref_pos + 320]
            gate.feed_reference(_float_to_s16(c), 16000, ref_pos / 16000.0)
            last_ref_level = _rms(c)
            last_sound_ts = ref_pos / 16000.0
            ref_pos += len(c)

        d = gate.observe(pcm, ts, prob)
        if d.interrupt:
            gate_false += 1
        playing = (ts - last_sound_ts) < 0.18
        if _naive_portable_core_loud(pcm, playing, last_ref_level) and prob >= 0.60:
            naive_false += 1

    assert gate_false == 0
    assert naive_false >= 8


def test_live_vosk_paced_capture_low_residual_stt_ms(silero_clips):
    speech = _s16_to_float(_float_to_s16(silero_clips["user_wake_xenia"]))
    padded = np.concatenate([np.zeros(3200, dtype=np.float32), speech, np.zeros(8000, dtype=np.float32)])
    frames = _silero_vad_probs(padded)

    vosk = LiveVosk()
    try:
        speech_buf = bytearray()
        pre = bytearray()
        in_speech = False
        silence = 0
        transcript_future = None
        last_speech_ts = 0.0
        endpoint_ts = 0.0
        for idx, (pcm, prob) in enumerate(frames):
            ts = idx * 0.032
            if prob >= (0.35 if in_speech else 0.60):
                if not in_speech:
                    in_speech = True
                    speech_buf.extend(pre)
                    pre.clear()
                speech_buf.extend(pcm)
                silence = 0
                last_speech_ts = ts
            elif in_speech:
                silence += 1
                speech_buf.extend(pcm)
            else:
                pre.extend(pcm)
                del pre[:-9600]
            finished = in_speech and (silence >= 12 or len(speech_buf) >= 640000)
            res = vosk.feed(speech_buf, finished)
            time.sleep(0.032)
            if finished:
                endpoint_ts = ts
                transcript_future = res
                t0 = time.perf_counter()
                text = transcript_future.result(timeout=10)
                residual_stt_ms = (time.perf_counter() - t0) * 1000.0
                break
        else:
            pytest.fail("Silero VAD never reached speech endpoint on wake phrase")
        assert "астра" in text.lower()
        assert residual_stt_ms < 250.0
        vad_ms = (endpoint_ts - last_speech_ts) * 1000.0
        assert 300.0 <= vad_ms <= 600.0
    finally:
        vosk.close()
        assert vosk.model is None and vosk.pending is None


class _MockInput:
    def __init__(self, initial_pcm: bytes = b""):
        self.q: queue.Queue[bytes] = queue.Queue()
        self.push(initial_pcm)
        self.closed = False

    def push(self, pcm: bytes) -> None:
        for off in range(0, len(pcm), 1024):
            self.q.put(pcm[off : off + 1024].ljust(1024, b"\x00"))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def read(self, count: int):
        time.sleep(count / 16000.0)
        try:
            chunk = self.q.get_nowait()
        except queue.Empty:
            chunk = b"\x00" * (count * 2)
        return chunk[: count * 2].ljust(count * 2, b"\x00"), False


class _MockOutput:
    def __init__(self, rate: int):
        self.samplerate = rate
        self.samples = 0
        self.closed = False

    def start(self):
        pass

    def write(self, pcm: bytes):
        self.samples += len(pcm) // 2

    def close(self):
        self.closed = True


def test_runtime_cold_warmup_on_first_speech_idle_unload_and_no_qwen(silero_clips, tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    proc = psutil.Process()

    speech_pcm = _float_to_s16(
        np.concatenate([np.zeros(1600, dtype=np.float32), silero_clips["user_wake_xenia"], np.zeros(8000, dtype=np.float32)])
    )
    mic = _MockInput()
    outputs: list[_MockOutput] = []

    def fake_wasapi(direction: str, rate: int, *args):
        if direction == "input":
            return mic
        out = _MockOutput(rate)
        outputs.append(out)
        return out

    with patch.object(portable_core, "_wasapi", fake_wasapi):
        rt = Runtime(None, lambda _: None)
        rt.start()
        try:
            assert "torch" not in sys.modules
            assert "transformers" not in sys.modules
            assert rt.local.process is None
            assert not proc.children(recursive=True)

            async def exercise():
                async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                    await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                    assert json.loads(await ws.recv())["type"] == "ready"
                    assert await asyncio.to_thread(rt.capture, True)
                    mic.push(speech_pcm)
                    saw_done = False
                    async with asyncio.timeout(35):
                        while True:
                            msg = json.loads(await ws.recv())
                            if msg["type"] in ("telemetry", "mic.level", "mic.state"):
                                continue
                            if msg["type"] == "speech.start":
                                # LocalInference warmup may start asynchronously right on speech.start
                                continue
                            if msg["type"] == "chat.done":
                                saw_done = True
                                assert msg["text"]
                                break
                    assert saw_done
                    assert await asyncio.to_thread(rt.capture, False)
                    # Wait past ASTRA_IDLE_SECONDS=2 -> child + output released
                    deadline = time.monotonic() + 8.0
                    while time.monotonic() < deadline:
                        if rt.local.process is None and rt.core._out is None and not proc.children(recursive=True):
                            break
                        await asyncio.sleep(0.2)
                    assert rt.local.process is None
                    assert rt.core._out is None
                    assert not proc.children(recursive=True)

            asyncio.run(exercise())
            assert "torch" not in sys.modules
            assert "transformers" not in sys.modules
            assert "astra_assistant.app.local_chat" not in sys.modules
        finally:
            rt.close()
            assert not rt.thread.is_alive()


def test_runtime_device_switch_cancellation_and_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "5")
    mic1 = _MockInput()
    mic2 = _MockInput()
    active_mics: list[str] = []

    def fake_wasapi(direction: str, rate: int, device_name: str = ""):
        if direction == "output":
            return _MockOutput(rate)
        if device_name == "BrokenMic":
            raise RuntimeError("Device unplugged")
        active_mics.append(device_name or "Default")
        return mic2 if device_name == "MicTwo" else mic1

    with patch.object(portable_core, "_wasapi", fake_wasapi):
        rt = Runtime(None, lambda _: None)
        api = DesktopAPI()
        api._runtime = rt
        api.get_microphones = lambda: ["MicOne", "MicTwo", "BrokenMic"]
        rt.start()
        try:
            assert rt.capture(True)
            gen0 = rt._listening_generation

            # Mock slow transcribe to verify generation increment drops stale address recognition
            async def slow_transcribe(pcm, sr=16000):
                await asyncio.sleep(0.4)
                return "Астра, привет"

            rt.local.transcribe = slow_transcribe
            rt.services.save(profile=dict(rt.services.profile, wake_only=True))
            rt.loop.call_soon_threadsafe(rt.handle, {"type": "speech", "vad_ms": 200.0}, b"\x01\x02" * 1600)
            time.sleep(0.05)

            res = api.save_profile(dict(rt.services.profile, microphone="MicTwo"))
            assert res == {"ok": True}, res
            assert rt._listening_generation > gen0
            assert rt.core.microphone == "MicTwo"
            assert rt.core.capture_running()

            # Failed switch to BrokenMic rolls back cleanly to MicTwo with zero orphan threads
            fail_res = api.save_profile(dict(rt.services.profile, microphone="BrokenMic"))
            assert "error" in fail_res
            assert rt.core.microphone == "MicTwo"
            assert rt.services.profile["microphone"] == "MicTwo"
            assert rt.core.capture_running()
            assert rt.capture(False)
            assert not rt.core.capture_running()
        finally:
            rt.close()
            assert not rt.thread.is_alive()


def test_runtime_static_and_dynamic_absence_of_qwen_transformers():
    checked = [
        ROOT / "app" / "runtime.py",
        ROOT / "app" / "pipeline.py",
        ROOT / "app" / "assistant_services.py",
        ROOT / "app" / "inference.py",
        ROOT / "app" / "desktop_api.py",
        ROOT / "app" / "portable_core.py",
        ROOT / "app" / "voice_access.py",
        ROOT / "app" / "live_stt.py",
        ROOT / "app" / "voice_activity.py",
    ]
    for path in checked:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert "transformers" not in name, f"{path} imports transformers"
                assert "local_chat" not in name, f"{path} imports local_chat"

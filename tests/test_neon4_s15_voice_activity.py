"""Sprint 1.5 QA & regression suite for EchoGate races, barge-in, and PCM overflow."""
from __future__ import annotations

import asyncio
import importlib
import math
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from astra_assistant.app import portable_core
from astra_assistant.app import voice_access as app_voice_access
from astra_assistant.app.voice_activity import Decision, EchoGate

app_config = importlib.import_module("astra_assistant.app.config")

_AUDIT_ACTIVE = False
_AUDIT_INSTALLED = False


def _loopback_audit(event: str, args: tuple) -> None:
    if not _AUDIT_ACTIVE:
        return
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        host = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if host not in {"127.0.0.1", "::1", "localhost", "", None}:
            raise RuntimeError(f"Blocked non-loopback network call: {event} -> {host!r}")


@pytest.fixture(autouse=True)
def _isolated_offline_env(tmp_path, monkeypatch):
    global _AUDIT_ACTIVE, _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_audit)
        _AUDIT_INSTALLED = True
    _AUDIT_ACTIVE = True
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setattr(app_config, "USER_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(app_voice_access, "USER_CONFIG_FILE", tmp_path / "config.json")
    try:
        yield
    finally:
        _AUDIT_ACTIVE = False


def _synth_voice(
    sr: int,
    dur_s: float,
    f0: float,
    *,
    rms_target: float = 0.16,
    phase: float = 0.0,
    mod_hz: float = 3.7,
) -> np.ndarray:
    """Synthesize non-periodic multi-harmonic formant speech-like waveform in float32."""
    n = int(round(sr * dur_s))
    t = np.arange(n, dtype=np.float32) / float(sr)
    f0_mod = f0 * (1.0 + 0.16 * np.sin(2.0 * math.pi * mod_hz * t + phase))
    ph = 2.0 * math.pi * np.cumsum(f0_mod, dtype=np.float64) / float(sr)
    sig = (
        0.52 * np.sin(ph)
        + 0.34 * np.sin(2.0 * ph + 0.45)
        + 0.24 * np.sin(3.0 * ph + 1.15)
        + 0.16 * np.sin(5.0 * ph + 2.05)
        + 0.09 * np.sin(7.0 * ph + 0.70)
    )
    env = 0.52 + 0.48 * np.sin(2.0 * math.pi * (mod_hz + 1.1) * t + phase)
    sig = sig * env
    cur = float(np.sqrt(np.mean(sig * sig))) if len(sig) else 0.0
    if cur <= 1e-9:
        return np.zeros(n, dtype=np.float32)
    return (sig * (rms_target / cur)).astype(np.float32)


def _to_s16(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples * 32767.0, -32768.0, 32767.0).round().astype("<i2")
    return clipped.tobytes()


def _rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples * samples))) if len(samples) else 0.0


def _scale_rms(samples: np.ndarray, target_rms: float) -> np.ndarray:
    cur = _rms(samples)
    if cur <= 1e-9:
        return samples.copy()
    return (samples * (target_rms / cur)).astype(np.float32)


def _lpf_color(samples: np.ndarray, alpha: float = 0.78) -> np.ndarray:
    out = np.empty_like(samples)
    prev = 0.0
    inv = 1.0 - alpha
    for i, s in enumerate(samples):
        prev = alpha * float(s) + inv * prev
        out[i] = prev
    return out


# ---------------------------------------------------------------------------
# 1. Races on _locked_delay_s (TOCTOU, ABA stale write-back, short slice, stress)
# ---------------------------------------------------------------------------


def test_locked_delay_aba_stale_writeback_blocked_on_ref_reset():
    ref = _synth_voice(16000, 1.0, 185.0)
    delay = 1440  # 90 ms
    echo = np.zeros(len(ref) + delay, dtype=np.float32)
    echo[delay : delay + len(ref)] = 0.85 * ref

    gate = EchoGate()
    for off in range(0, 8000, 320):
        gate.feed_reference(_to_s16(ref[off : off + 320]), 16000, off / 16000.0)

    # First verify normal lock works before injecting reset race
    d0 = gate.observe(_to_s16(echo[5 * 512 : 6 * 512]), 6 * 0.032, 0.85)
    assert d0.echo and not d0.interrupt
    assert gate._locked_delay_s is not None
    assert abs(gate._locked_delay_s - 0.090) <= 0.002

    # Inject a reference reset right inside _analyze_echo (simulating concurrent new playback/reset)
    orig_analyze = gate._analyze_echo
    gen_before = gate._ref_generation

    def racing_analyze(x0, energy_x, ref_slice, expected_k):
        res = orig_analyze(x0, energy_x, ref_slice, expected_k)
        gate.feed_reference(_to_s16(ref[:320]), 16000, 50.0)
        return res

    gate._analyze_echo = racing_analyze
    d1 = gate.observe(_to_s16(echo[6 * 512 : 7 * 512]), 7 * 0.032, 0.85)
    assert isinstance(d1, Decision)
    assert gate._ref_generation == gen_before + 1
    assert gate._locked_delay_s is None
    assert gate._lock_confidence == 0

    # Inject gate.reset() mid-_analyze_echo as well (another thread calls reset after ref fetch;
    # here called from _analyze_echo before releasing or via helper thread queued on _obs_lock).
    gate2 = EchoGate()
    for off in range(0, 8000, 320):
        gate2.feed_reference(_to_s16(ref[off : off + 320]), 16000, off / 16000.0)
    orig2 = gate2._analyze_echo
    gen2_before = gate2._ref_generation

    def racing_reset_ref(x0, energy_x, ref_slice, expected_k):
        res = orig2(x0, energy_x, ref_slice, expected_k)
        with gate2._lock:
            gate2._reset_reference_locked()
        return res

    gate2._analyze_echo = racing_reset_ref
    gate2.observe(_to_s16(echo[6 * 512 : 7 * 512]), 7 * 0.032, 0.85)
    assert gate2._ref_generation == gen2_before + 1
    assert gate2._locked_delay_s is None
    assert gate2._lock_confidence == 0


def test_locked_delay_multithreaded_race_stress():
    ref = _synth_voice(16000, 1.0, 195.0)
    ref_48 = _synth_voice(48000, 1.0, 195.0)
    pcm_ref_16 = _to_s16(ref[:320])
    pcm_ref_48 = _to_s16(ref_48[:960])
    pcm_mic = _to_s16(0.85 * ref[:512])

    gate = EchoGate(sample_rate=16000, max_reference_s=0.6)
    cap_bytes = gate._ring.nbytes
    stop = threading.Event()
    errors: list[BaseException] = []

    def writer():
        try:
            i = 0
            ts = 1.0
            while not stop.is_set():
                if i % 9 == 0:
                    # Backward & forward jumps trigger _reset_reference_locked frequently
                    ts = 0.2 if (i % 18 == 0) else 25.0
                if i % 3 == 0:
                    gate.feed_reference(pcm_ref_48, 48000, ts)
                else:
                    gate.feed_reference(pcm_ref_16, 16000, ts)
                ts += 0.020
                i += 1
        except BaseException as exc:
            errors.append(exc)

    def reader():
        try:
            ts = 1.0
            i = 0
            while not stop.is_set():
                if i % 37 == 0:
                    gate.reset_capture()
                elif i % 101 == 0:
                    gate.reset()
                d = gate.observe(pcm_mic, ts, 0.85)
                assert isinstance(d, Decision)
                assert 0.0 <= d.confidence <= 1.0
                ts += 0.032
                i += 1
        except BaseException as exc:
            errors.append(exc)

    old_switch = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        wt = threading.Thread(target=writer)
        rt = threading.Thread(target=reader)
        wt.start()
        rt.start()
        time.sleep(0.75)
        stop.set()
        wt.join(timeout=5.0)
        rt.join(timeout=5.0)
    finally:
        sys.setswitchinterval(old_switch)

    assert not wt.is_alive() and not rt.is_alive()
    assert not errors
    assert gate._ring.nbytes == cap_bytes
    gate.reset()
    assert gate._valid == 0
    assert gate._locked_delay_s is None
    assert gate._lock_confidence == 0
    assert gate._in_speech is False
    assert gate._barge_streak == 0


def test_short_reference_slice_does_not_bias_locked_delay():
    ref = _synth_voice(16000, 0.8, 180.0)
    gate = EchoGate()
    # Feed only 300 samples (< 512-sample mic frame)
    gate.feed_reference(_to_s16(ref[:300]), 16000, 1.000)
    frame = np.concatenate([np.zeros(212, dtype=np.float32), 0.9 * ref[:300]])
    ts_short = 1.000 + 300 / 16000.0
    d_short = gate.observe(_to_s16(frame), ts_short, 0.85)
    assert d_short.echo is True
    assert d_short.interrupt is False
    # Must NOT lock negative biased delay (-212/16000 = -13.25 ms) from left zero-padding
    assert gate._locked_delay_s is None
    assert gate._lock_confidence == 0

    # Once enough reference samples exist (>= 512), delay locks accurately within +-2 ms
    for off in range(300, 3200, 320):
        gate.feed_reference(_to_s16(ref[off : off + 320]), 16000, 1.000 + off / 16000.0)
    delay_ms = 64
    delay_samp = int(round(delay_ms * 16))
    echo = np.zeros(len(ref) + delay_samp, dtype=np.float32)
    echo[delay_samp : delay_samp + len(ref)] = 0.85 * ref
    d_full = gate.observe(_to_s16(echo[delay_samp + 640 : delay_samp + 1152]), 1.000 + (delay_samp + 1152) / 16000.0, 0.85)
    assert d_full.echo and not d_full.interrupt
    assert gate._locked_delay_s is not None
    assert abs(gate._locked_delay_s - 0.064) <= 0.002


# ---------------------------------------------------------------------------
# 2. Synthetic PCM barge-in, sample rates, double-talk SNR, headphones, cutoff
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rate,block", [(16000, 160), (24000, 240), (44100, 441), (48000, 480)])
@pytest.mark.parametrize("delay_ms,gain", [(32, 0.85), (96, -0.80), (180, 0.45), (280, 1.15)])
def test_synthetic_pcm_echo_suppressed_across_rates_delays_and_gains(rate, block, delay_ms, gain):
    ref_16 = _synth_voice(16000, 1.4, 185.0, phase=0.2)
    ref_out = _synth_voice(rate, 1.4, 185.0, phase=0.2)
    # Use downsampled ref_out as acoustic reference model so 44.1k resampling phase aligns with 16k mic
    delay_samp = int(round(delay_ms * 16))
    t_out = np.arange(0, len(ref_out), dtype=np.float32) / float(rate)
    t_16 = np.arange(0, int(1.4 * 16000), dtype=np.float32) / 16000.0
    # Synchronized same phase trajectory rendered cleanly at both 16k and output rate
    ref_mic_base = _scale_rms(np.interp(t_16, t_out, ref_out).astype(np.float32), 0.16)
    echo = np.zeros(len(ref_mic_base) + delay_samp + 512, dtype=np.float32)
    echo[delay_samp : delay_samp + len(ref_mic_base)] = _lpf_color(gain * ref_mic_base, alpha=0.80)

    gate = EchoGate(sample_rate=16000)
    ref_pos = 0
    echo_hits = 0
    active_frames = 0
    for idx in range(0, (len(echo) // 512)):
        ts = (idx + 1) * 0.032
        while (ref_pos / float(rate)) <= ts and ref_pos < len(ref_out):
            c = ref_out[ref_pos : ref_pos + block]
            gate.feed_reference(_to_s16(c), rate, ref_pos / float(rate))
            ref_pos += len(c)
        frame = echo[idx * 512 : (idx + 1) * 512]
        frame_rms = _rms(frame)
        d = gate.observe(_to_s16(frame), ts, 0.85 if frame_rms >= 0.015 else 0.05)
        assert not d.interrupt, f"False interrupt rate={rate} delay={delay_ms} gain={gain} ts={ts:.3f}"
        assert not d.speech, f"False speech rate={rate} delay={delay_ms} gain={gain} ts={ts:.3f}"
        if frame_rms >= 0.03:
            active_frames += 1
            if d.echo:
                echo_hits += 1
    assert active_frames >= 15
    assert echo_hits / active_frames >= 0.85


@pytest.mark.parametrize("snr_db", [-3.0, 0.0, 3.0])
def test_synthetic_double_talk_barge_in_and_single_glitch_rejection(snr_db):
    ref = _synth_voice(16000, 1.8, 210.0, phase=0.0, mod_hz=3.2)
    user = _synth_voice(16000, 0.8, 112.0, phase=1.4, mod_hz=4.9)

    delay = 1440  # 90 ms
    echo_rms = 0.14
    pure_echo = np.zeros(len(ref) + delay, dtype=np.float32)
    pure_echo[delay : delay + len(ref)] = _scale_rms(ref, echo_rms)

    # Inject 1-frame transient click at t=0.512s -> must NOT trigger interrupt (confirm_frames=2)
    mix_glitch = pure_echo.copy()
    glitch_idx = 16  # ts = 0.544s
    mix_glitch[glitch_idx * 512 : (glitch_idx + 1) * 512] += _scale_rms(user[:512], echo_rms * 1.5)

    # Inject sustained user barge-in starting at 0.90s
    user_rms = echo_rms * (10.0 ** (snr_db / 20.0))
    u_scaled = _scale_rms(user, user_rms)
    u_start = int(0.90 * 16000)
    mix = mix_glitch.copy()
    u_end = min(len(mix), u_start + len(u_scaled))
    mix[u_start:u_end] += u_scaled[: u_end - u_start]

    gate = EchoGate(barge_in_confirm_frames=2)
    ref_pos = 0
    barge_frames = 0
    double_talk_echo = False
    for idx in range(len(mix) // 512):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            gate.feed_reference(_to_s16(ref[ref_pos : ref_pos + 320]), 16000, ref_pos / 16000.0)
            ref_pos += 320
        frame = mix[idx * 512 : (idx + 1) * 512]
        d = gate.observe(_to_s16(frame), ts, 0.88 if _rms(frame) >= 0.015 else 0.05)
        if ts < 0.90:
            assert not d.interrupt, f"Premature or 1-frame glitch interrupt at ts={ts:.3f} (snr={snr_db} dB)"
        else:
            if d.interrupt:
                barge_frames += 1
                assert d.speech
                if d.echo:
                    double_talk_echo = True
    assert barge_frames >= 8, f"Missed sustained double-talk at snr={snr_db} dB"
    assert double_talk_echo, f"Expected echo+speech flag in double-talk at snr={snr_db} dB"


def test_barge_in_headphones_and_abrupt_playback_cutoff():
    ref = _synth_voice(16000, 1.6, 200.0, phase=0.1, mod_hz=3.1)
    user = _synth_voice(16000, 0.8, 118.0, phase=1.7, mod_hz=5.1)

    # 1) Headphones (active playback in ring, zero acoustic echo in mic) -> interrupt=True, echo=False
    gate_hp = EchoGate()
    ref_pos = 0
    hp_int = 0
    for idx in range(len(user) // 512):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            gate_hp.feed_reference(_to_s16(ref[ref_pos : ref_pos + 320]), 16000, ref_pos / 16000.0)
            ref_pos += 320
        d = gate_hp.observe(_to_s16(user[idx * 512 : (idx + 1) * 512]), ts, 0.88)
        assert not d.echo
        if d.interrupt:
            assert d.speech
            hp_int += 1
    assert hp_int >= 12

    # 2) Abrupt playback cutoff at 0.80s with 90ms delayed echo tail, then clean user speech at 1.25s
    gate_cut = EchoGate(tail_hold_s=0.30)
    cutoff_samp = int(0.80 * 16000)
    delay = 1440  # 90 ms
    mic = np.zeros(int(1.80 * 16000), dtype=np.float32)
    mic[delay : delay + cutoff_samp] = 0.85 * ref[:cutoff_samp]
    u_start = int(1.25 * 16000)
    u_end = min(len(mic), u_start + len(user))
    mic[u_start:u_end] += user[: u_end - u_start]

    ref_pos = 0
    post_speech = 0
    for idx in range(len(mic) // 512):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < cutoff_samp:
            c = ref[ref_pos : min(cutoff_samp, ref_pos + 320)]
            gate_cut.feed_reference(_to_s16(c), 16000, ref_pos / 16000.0)
            ref_pos += len(c)
        frame = mic[idx * 512 : (idx + 1) * 512]
        d = gate_cut.observe(_to_s16(frame), ts, 0.85 if _rms(frame) >= 0.015 else 0.05)
        if ts <= 1.10:
            assert not d.interrupt, f"Echo tail after cutoff caused false interrupt at ts={ts:.3f}"
        if ts >= 1.32 and d.speech:
            post_speech += 1
            assert not d.echo
            assert not d.interrupt
    assert post_speech >= 8


# ---------------------------------------------------------------------------
# 3. EchoGate reset on capture overflow & ring-buffer overflow
# ---------------------------------------------------------------------------


def test_capture_overflow_reset_capture_preserves_reference_and_clears_stale_speech():
    ref = _synth_voice(16000, 2.0, 190.0, phase=0.0, mod_hz=3.3)
    user = _synth_voice(16000, 0.8, 110.0, phase=1.2, mod_hz=4.7)
    delay = 1920  # 120 ms
    echo = np.zeros(len(ref) + delay, dtype=np.float32)
    echo[delay : delay + len(ref)] = 0.85 * ref

    gate = EchoGate(barge_in_confirm_frames=2)

    # First calibrate quiet noise floor, then enter _in_speech=True before playback
    quiet = np.full(512, 0.003, dtype=np.float32)
    gate.observe(_to_s16(quiet), 0.032, 0.05)
    assert gate._noise_initialized
    saved_noise = gate._noise_rms
    for i in range(1, 5):
        d = gate.observe(_to_s16(user[i * 512 : (i + 1) * 512]), (i + 1) * 0.032, 0.88)
    assert gate._in_speech is True

    # Start playback + lock echo delay on first chunk of playback
    ref_pos = 0
    for idx in range(6, 22):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            gate.feed_reference(_to_s16(ref[ref_pos : ref_pos + 320]), 16000, ref_pos / 16000.0)
            ref_pos += 320
        gate.observe(_to_s16(echo[idx * 512 : (idx + 1) * 512]), ts, 0.85)

    valid_before = gate._valid
    ref_end_before = gate._ref_end_ts
    ref_gen_before = gate._ref_generation
    assert valid_before > 0

    # Simulate input stream overflow while user speech state was dirty:
    gate._in_speech = True
    gate._barge_streak = 1
    gate.reset_capture(preserve_noise_floor=True)

    # Capture state cleared cleanly, reference ring preserved intact!
    assert gate._in_speech is False
    assert gate._barge_streak == 0
    assert gate._locked_delay_s is None
    assert gate._lock_confidence == 0
    assert gate._last_obs_ts is None
    assert gate._noise_rms == saved_noise
    assert gate._valid == valid_before
    assert gate._ref_end_ts == ref_end_before
    assert gate._ref_generation == ref_gen_before

    # Single sub-onset glitch frame right after overflow cannot bypass confirm_frames via stale _in_speech
    d_glitch = gate.observe(_to_s16(user[:512]), 0.768, 0.40)  # < onset_prob 0.60
    assert d_glitch.interrupt is False
    assert d_glitch.speech is False

    # Pure delayed echo immediately following overflow remains suppressed (0 false interrupts)
    false_echo = 0
    for idx in range(25, 42):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            gate.feed_reference(_to_s16(ref[ref_pos : ref_pos + 320]), 16000, ref_pos / 16000.0)
            ref_pos += 320
        d = gate.observe(_to_s16(echo[idx * 512 : (idx + 1) * 512]), ts, 0.85)
        if d.interrupt or d.speech:
            false_echo += 1
    assert false_echo == 0

    # Sustained user barge-in after recovery still works cleanly
    barge_hits = 0
    for j in range(10):
        idx = 42 + j
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            gate.feed_reference(_to_s16(ref[ref_pos : ref_pos + 320]), 16000, ref_pos / 16000.0)
            ref_pos += 320
        mix_f = echo[idx * 512 : (idx + 1) * 512] + _scale_rms(user[j * 512 : (j + 1) * 512], 0.16)
        d = gate.observe(_to_s16(mix_f), ts, 0.90)
        if d.interrupt and d.speech:
            barge_hits += 1
    assert barge_hits >= 5

    # Full reset() wipes everything (appropriate on capture stop, NOT mid-playback overflow)
    gate.reset()
    assert gate._valid == 0
    assert gate._ref_end_ts is None
    assert gate._ref_generation == ref_gen_before + 1


def test_ring_buffer_overflow_wraparound_oversized_chunks_and_fast_producer_recovery():
    gate = EchoGate(sample_rate=16000, max_reference_s=1.0)
    cap = gate._capacity
    assert cap == 16000

    # 1) Continuous 10x ring overflow wrap-around (10 seconds fed in 20 ms chunks)
    ref = _synth_voice(16000, 1.0, 180.0)
    for step in range(500):  # 500 * 20 ms = 10.0 s
        off = (step * 320) % (len(ref) - 320)
        gate.feed_reference(_to_s16(ref[off : off + 320]), 16000, 1.0 + step * 0.020)
    assert gate._valid == cap
    assert gate._ring.nbytes == cap * 4

    # 2) Single oversized chunk (2.5s > max_reference_s=1.0s) keeps tail `cap` samples accurately
    oversized = _synth_voice(16000, 2.5, 195.0)
    gate.reset()
    gen0 = gate._ref_generation
    gate.feed_reference(_to_s16(oversized), 16000, 10.0)
    assert gate._valid == cap
    assert gate._ref_end_ts == pytest.approx(12.5, abs=1e-4)
    # Tail matches last 1.0s of oversized chunk: observation aligned at ts=12.40s catches echo cleanly
    tail_frame = 0.85 * oversized[-5120:-4608]  # corresponds to 12.18s..12.212s in reference
    d_tail = gate.observe(_to_s16(tail_frame), 12.212 + 0.080, 0.85)
    assert d_tail.echo and not d_tail.interrupt

    # Observing at ts=10.20s (when single 2.5s push pushed window tail to [11.5..12.5]) is outside ring window
    d_too_early = gate.observe(_to_s16(0.85 * oversized[:512]), 10.20, 0.85)
    assert not d_too_early.echo

    # 3) Large gap (> max_reference_s) triggers clean _reset_reference_locked + increments _ref_generation
    gate.feed_reference(_to_s16(ref[:320]), 16000, 20.0)
    assert gate._ref_generation == gen0 + 1
    assert gate._valid == 320

    # 4) Medium gap (> 0.045s and <= max_reference_s) triggers zero-padding wrap-around without corruption
    for k in range(30):
        gate.feed_reference(_to_s16(ref[k * 320 : (k + 1) * 320]), 16000, 20.02 + k * 0.02)
    gate.feed_reference(_to_s16(ref[:320]), 16000, 21.10)  # gap ~0.48s with ring near capacity
    assert gate._valid == cap
    with gate._lock:
        sl = gate._slice_ring_locked(0, cap)
    assert len(sl) == cap
    assert np.all(np.isfinite(sl))

    # 5) Fast-ahead bursts > max_reference_s pushed at constant rate, followed by synchronized ts catch-up
    gate.reset()
    long_ref = _synth_voice(16000, 2.4, 175.0)
    for k in range(120):
        gate.feed_reference(_to_s16(long_ref[k * 320 : (k + 1) * 320]), 16000, 30.0 + k * 0.02)
    # Capture aligned with tail [31.4..32.4] suppresses echo
    d_sync = gate.observe(_to_s16(0.85 * long_ref[-3200:-2688]), 32.232 + 0.090, 0.85)
    assert d_sync.echo and not d_sync.interrupt


def test_portable_core_capture_overflow_reset_and_barge_in(monkeypatch):
    """Genuine near-end speech interrupts exactly once. Overflow discards a partial transcript."""
    speech_wave = _synth_voice(16000, 0.35, 120.0, rms_target=0.25)
    noisy_wave = _synth_voice(16000, 0.25, 190.0, rms_target=0.22)

    class _FakeVadSession:
        def __init__(self, *args, **kwargs):
            self.calls = 0

        def run(self, _outputs, inputs):
            # High prob when input chunk RMS is above 0.05, else low
            pcm = inputs["input"][0, 64:]
            prob = 0.88 if float(np.sqrt(np.mean(pcm * pcm))) >= 0.05 else 0.04
            self.calls += 1
            return np.array([[prob]], dtype=np.float32), inputs["state"]

    class _FakeInputStream:
        def __init__(self):
            self.items: queue.Queue[tuple[bytes, bool]] = queue.Queue()
            for off in range(0, 6 * 1024, 1024):
                self.items.put((_to_s16(speech_wave[off // 2 : off // 2 + 512]), False))
            # Trigger overflow on 7th frame to verify reset of speech/pre buffers + live.reset()
            self.items.put((b"\x00" * 1024, True))
            # Silence long enough (>=12 frames) that speech would emit if overflow did not clear buffer
            for _ in range(16):
                self.items.put((b"\x00" * 1024, False))
            self.read_count = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, count):
            self.read_count += 1
            try:
                chunk, overflow = self.items.get_nowait()
            except queue.Empty:
                time.sleep(0.01)
                chunk, overflow = b"\x00" * (count * 2), False
            return chunk, overflow

    class _FakeOutput:
        samplerate = 16000

        def start(self):
            pass

        def write(self, pcm):
            pass

        def close(self):
            pass

    reset_calls = 0
    closed_calls = 0

    class _FakeLiveVosk:
        def reset(self):
            nonlocal reset_calls
            reset_calls += 1

        def feed(self, speech, finished):
            return None

        def close(self):
            nonlocal closed_calls
            closed_calls += 1

    fake_in = _FakeInputStream()

    def fake_wasapi(direction, rate, device_name=""):
        return fake_in if direction == "input" else _FakeOutput()

    events: list[tuple[dict, bytes]] = []
    fake_ort = type("FakeOrt", (), {"SessionOptions": lambda: type("O", (), {"intra_op_num_threads": 1})(), "InferenceSession": _FakeVadSession})
    fake_live_mod = type("FakeLiveSttMod", (), {"LiveVosk": _FakeLiveVosk})
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "astra_assistant.app.live_stt", fake_live_mod)

    async def exercise():
        core = portable_core.PortableCore()
        core.live_vosk = True
        core.configure_capture("fake.onnx")
        epoch = core.begin_playback()
        # Simulate recently written playback audio so playing == True
        with patch.object(portable_core, "_wasapi", fake_wasapi):
            await core.open("tok123", lambda msg, pcm: events.append((dict(msg), pcm)))
            try:
                assert core.write_pcm(epoch, _to_s16(noisy_wave[:1024]), 16000)
                assert core.start_audio_capture()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and (not any(m["type"] == "barge_in" for m, _ in events) or fake_in.read_count < 23):
                    await asyncio.sleep(0.02)
                await asyncio.sleep(0.05)
            finally:
                await core.close()

    asyncio.run(exercise())

    kinds = [m["type"] for m, _ in events]
    assert "speech.start" in kinds
    assert kinds.count("barge_in") == 1
    # Because frame 7 had overflow=True, PortableCore must have cleared speech buffer and reset LiveVosk
    assert "speech" not in kinds
    assert reset_calls == 1
    assert closed_calls == 1


@pytest.mark.parametrize("wake_only,replace_epoch", [(True, False), (False, False), (False, True)])
def test_interrupt_confirmed_after_speech_start(monkeypatch, wake_only, replace_epoch):
    core = portable_core.PortableCore()
    core.wake_only = wake_only
    core._clients["dashboard"].add(object())
    events = []
    core._loop = SimpleNamespace(call_soon_threadsafe=lambda callback, *args: callback(*args))
    core._handler = lambda msg, pcm: events.append(msg)
    core._out = SimpleNamespace(samplerate=16000, write=lambda pcm: None)
    epoch = core.begin_playback()
    assert core.write_pcm(epoch, b"\0\x20" * 512, 16000)
    frames = 0

    class FakeMicrophone:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, count):
            nonlocal frames
            frames += 1
            if frames == 3:
                core._stop.set()
            return b"\0\x20" * count, False

    def observe(*_):
        if replace_epoch and frames == 2:
            core.begin_playback()
        return Decision(speech=True, echo=False, interrupt=frames > 1, confidence=1.0)

    fake_vad = SimpleNamespace(run=lambda _, inp: (np.array([0.9]), inp["state"]))
    monkeypatch.setattr(portable_core, "_wasapi", lambda *_: FakeMicrophone())
    monkeypatch.setattr(core._echo_gate, "observe", observe)
    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(
        SessionOptions=SimpleNamespace, InferenceSession=lambda *a, **kw: fake_vad,
    ))
    core._capture("fake.onnx", threading.Event())
    assert frames == 3 and not core.audio_error()
    assert [event["type"] for event in events if event["type"] != "mic.level"] == (
        ["speech.start"] if wake_only or replace_epoch else ["speech.start", "barge_in"]
    )
    if replace_epoch:
        assert core._epoch == epoch + 1


def test_reference_precedes_each_write_and_stops_on_cancellation(monkeypatch):
    core = portable_core.PortableCore()
    epoch = core.begin_playback()
    calls = []

    def write(pcm):
        calls.append(("write", len(pcm)))
        if len(calls) == 4:
            core.cancel_playback(epoch)

    def feed(pcm, rate, timestamp):
        assert rate == 48000 and timestamp <= time.monotonic()
        calls.append(("ref", len(pcm)))

    monkeypatch.setattr(core._echo_gate, "feed_reference", feed)
    core._out = SimpleNamespace(samplerate=48000, write=write)
    assert not core.write_pcm(epoch, b"\0\x20" * 96000, 48000)
    assert calls == [("ref", 9600), ("write", 9600)] * 2
    assert not core.write_pcm(epoch, b"\0\x20" * 16, 48000)
    assert len(calls) == 4


@pytest.mark.parametrize("overflow_frame", [None, 8])
def test_portable_core_capture_rejects_delayed_echo(monkeypatch, overflow_frame):
    """A loud 96 ms delayed echo remains suppressed even across input overflow."""
    ref = _synth_voice(16000, 0.45, 195.0, rms_target=0.22)
    delay_ms = 96
    delay_samp = int(round(delay_ms * 16))
    # The previous RMS threshold falsely accepted this 80% reflection.
    clock = SimpleNamespace(now=10.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(portable_core, "time", clock)
    mic_wave = np.zeros(delay_samp + len(ref) + 1600, dtype=np.float32)
    mic_wave[delay_samp : delay_samp + len(ref)] = 0.80 * ref

    class _FakeVadSession:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, _outputs, inputs):
            pcm = inputs["input"][0, 64:]
            prob = 0.88 if float(np.sqrt(np.mean(pcm * pcm))) >= 0.03 else 0.04
            return np.array([[prob]], dtype=np.float32), inputs["state"]

    class _FakeInputStream:
        def __init__(self, frames_pcm: list[bytes]):
            self.items: queue.Queue[bytes] = queue.Queue()
            self.frame_no = 0
            for f in frames_pcm:
                self.items.put(f)
            self.drained = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, count):
            try:
                self.frame_no += 1
                clock.now += count / 16000
                return self.items.get_nowait(), self.frame_no == overflow_frame
            except queue.Empty:
                self.drained = True
                time.sleep(0.01)
                return b"\x00" * (count * 2), False

    class _FakeOutput:
        samplerate = 16000

        def start(self):
            pass

        def write(self, pcm):
            pass

        def close(self):
            pass

    frames_pcm = [_to_s16(mic_wave[off : off + 512]) for off in range(0, len(mic_wave) - 511, 512)]
    fake_in = _FakeInputStream(frames_pcm)
    events: list[tuple[dict, bytes]] = []
    fake_ort = type("FakeOrt", (), {"SessionOptions": lambda: type("O", (), {"intra_op_num_threads": 1})(), "InferenceSession": _FakeVadSession})
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    async def exercise():
        core = portable_core.PortableCore()
        core.configure_capture("fake.onnx")
        core._clients["dashboard"].add(object())
        epoch = core.begin_playback()
        with patch.object(portable_core, "_wasapi", lambda d, r, dev="": fake_in if d == "input" else _FakeOutput()):
            await core.open("tok_echo", lambda msg, pcm: events.append((dict(msg), pcm)))
            try:
                assert core.write_pcm(epoch, _to_s16(ref), 16000)
                assert core.start_audio_capture()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not fake_in.drained:
                    await asyncio.sleep(0.02)
                assert fake_in.drained and not core.audio_error()
                assert core._epoch == epoch
                assert core._echo_gate._valid > 0
            finally:
                await core.close()
            assert core._echo_gate._valid == 0

    asyncio.run(exercise())
    assert not any(m["type"] in {"barge_in", "speech.start", "speech", "audio.error"} for m, _ in events)

    # Identical stream through EchoGate produces 0 false interrupts and 0 false speech
    gate = EchoGate()
    ref_pos = 0
    for idx, f_pcm in enumerate(frames_pcm):
        ts = (idx + 1) * 0.032
        while (ref_pos / 16000.0) <= ts and ref_pos < len(ref):
            c = ref[ref_pos : ref_pos + 320]
            gate.feed_reference(_to_s16(c), 16000, ref_pos / 16000.0)
            ref_pos += len(c)
        f_arr = np.frombuffer(f_pcm, dtype="<i2").astype(np.float32) / 32768.0
        d = gate.observe(f_pcm, ts, 0.88 if _rms(f_arr) >= 0.03 else 0.04)
        assert not d.interrupt
        assert not d.speech


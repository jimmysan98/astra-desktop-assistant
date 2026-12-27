"""Reference-aware echo suppression and double-talk speech gate for PortableCore.

IMPORTANT LIMITATION — NOT FULL ACOUSTIC ECHO CANCELLATION (AEC):
This module does NOT output echo-cancelled PCM audio for speech recognition.
It only uses a bounded playback reference ring buffer, FFT cross-correlation,
and a short-window multi-tap regularized linear echo estimator to classify each
capture frame into ``Decision(speech, echo, interrupt, confidence)`` so
``PortableCore`` can avoid self-triggering on speaker echo while still permitting
near-equal level barge-in (double-talk).

Physical and algorithmic boundaries:
- Synchronous API designed for a single playback writer (``feed_reference``)
  and a single capture reader (``observe``); no network, GPU, or heavy deps.
- Tracks delays up to ``max_delay_s`` (default 0.36 s) and short linear coloration
  or early reflections spanning ~2 ms around the peak echo lag.
- Performance degrades under severe speaker saturation/clipping, long room
  reverberation (>15 ms), strong non-linear audio effects, or very quiet user
  speech buried well below loud speaker playback (e.g. <= -8 dB SNR).
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import threading
import time
from typing import Final

import numpy as np

_EPS: Final[float] = 1e-12
_REF_ACTIVE_RMS: Final[float] = 0.0025
_MIC_ACTIVE_RMS: Final[float] = 0.0020
_SINC_HALF_WIDTH: Final[int] = 15
_MAX_FIR_CACHE: Final[int] = 8


@dataclass(frozen=True, slots=True)
class Decision:
    """Per-frame voice / echo classification returned by ``EchoGate.observe``."""

    speech: bool
    echo: bool
    interrupt: bool
    confidence: float


def _as_pcm16_bytes(pcm: bytes | bytearray | memoryview, name: str) -> bytes:
    try:
        view = memoryview(pcm)
    except TypeError as exc:
        raise TypeError(f"{name} must be bytes-like") from exc
    raw = view.tobytes() if view.format != "B" or not view.c_contiguous else bytes(view)
    if len(raw) % 2 != 0:
        raise ValueError(f"{name} length must be a multiple of 2 bytes (s16le)")
    return raw


def _validate_rate(rate: int) -> int:
    if isinstance(rate, bool) or not isinstance(rate, int) or not 8000 <= rate <= 96000:
        raise ValueError(f"sample_rate must be an int in [8000, 96000], got {rate!r}")
    return rate


def _validate_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return val


class EchoGate:
    """Bounded-memory self-voice suppression and barge-in detector."""

    def __init__(
        self,
        sample_rate: int = 16000,
        *,
        max_reference_s: float = 1.2,
        max_delay_s: float = 0.36,
        tail_hold_s: float = 0.32,
        onset_prob: float = 0.60,
        keep_prob: float = 0.35,
        double_talk_prob: float = 0.45,
        barge_in_confirm_frames: int = 2,
    ) -> None:
        self.sample_rate = _validate_rate(sample_rate)
        self.max_reference_s = _validate_finite("max_reference_s", max_reference_s)
        self.max_delay_s = _validate_finite("max_delay_s", max_delay_s)
        self.tail_hold_s = _validate_finite("tail_hold_s", tail_hold_s)
        if self.max_reference_s <= 0.1 or self.max_delay_s < 0.02 or self.tail_hold_s < 0.0:
            raise ValueError("Invalid window duration")
        if self.max_delay_s >= self.max_reference_s:
            raise ValueError("max_delay_s must be smaller than max_reference_s")
        self.onset_prob = min(max(_validate_finite("onset_prob", onset_prob), 0.0), 1.0)
        self.keep_prob = min(max(_validate_finite("keep_prob", keep_prob), 0.0), 1.0)
        self.double_talk_prob = min(max(_validate_finite("double_talk_prob", double_talk_prob), 0.0), 1.0)
        if isinstance(barge_in_confirm_frames, bool) or not isinstance(barge_in_confirm_frames, int) or barge_in_confirm_frames < 1:
            raise ValueError("barge_in_confirm_frames must be an int >= 1")
        self.barge_in_confirm_frames = barge_in_confirm_frames

        self._capacity = int(round(self.max_reference_s * self.sample_rate))
        self._ring = np.zeros(self._capacity, dtype=np.float32)
        self._write_pos = 0
        self._valid = 0

        self._lock = threading.Lock()
        # Capture methods acquire _obs_lock before _lock; feed_reference only acquires _lock.
        self._obs_lock = threading.Lock()
        self._ref_generation = 0

        # Reference timeline & streaming resampler state (guarded by self._lock / writer-owned).
        self._ref_end_ts: float | None = None
        self._last_feed_ts: float | None = None
        self._last_active_ref_ts: float | None = None
        self._resampler_rate: int | None = None
        self._fir_tail = np.zeros(2 * _SINC_HALF_WIDTH, dtype=np.float32)
        self._fir_cache: OrderedDict[int, np.ndarray] = OrderedDict()
        self._interp_prev = 0.0
        self._has_interp_prev = False
        self._resample_phase = 0.0

        # Capture-side state (owned by single consumer).
        self._last_obs_ts: float | None = None
        self._in_speech = False
        self._barge_streak = 0
        self._noise_rms = 0.004
        self._noise_initialized = False
        self._locked_delay_s: float | None = None
        self._lock_confidence = 0

    def reset(self) -> None:
        """Clear all reference audio and capture state."""
        with self._obs_lock:
            with self._lock:
                self._reset_reference_locked()
            self._reset_capture_fields_locked(preserve_noise_floor=False)

    def clear_reference(self) -> None:
        """Forget cancelled playback without losing live speech or room noise."""
        with self._lock:
            self._reset_reference_locked()

    def reset_capture(self, *, preserve_noise_floor: bool = True) -> None:
        """Reset capture-side VAD/barge-in/delay-lock state on input overflow without wiping playback reference."""
        with self._obs_lock:
            with self._lock:
                self._locked_delay_s = None
                self._lock_confidence = 0
            self._reset_capture_fields_locked(preserve_noise_floor=preserve_noise_floor)

    def _reset_reference_locked(self) -> None:
        self._ring.fill(0.0)
        self._write_pos = 0
        self._valid = 0
        self._ref_end_ts = None
        self._last_feed_ts = None
        self._last_active_ref_ts = None
        self._reset_resampler_locked()
        self._locked_delay_s = None
        self._lock_confidence = 0
        self._ref_generation += 1

    def _reset_resampler_locked(self) -> None:
        self._resampler_rate = None
        self._fir_tail.fill(0.0)
        self._interp_prev = 0.0
        self._has_interp_prev = False
        self._resample_phase = 0.0

    def _reset_capture_fields_locked(self, *, preserve_noise_floor: bool = False) -> None:
        self._last_obs_ts = None
        self._in_speech = False
        self._barge_streak = 0
        if not preserve_noise_floor:
            self._noise_rms = 0.004
            self._noise_initialized = False

    def _reset_capture_state(self) -> None:
        with self._lock:
            self._locked_delay_s = None
            self._lock_confidence = 0
        self._reset_capture_fields_locked(preserve_noise_floor=False)

    def _get_lpf_kernel(self, src_rate: int) -> np.ndarray:
        kernel = self._fir_cache.get(src_rate)
        if kernel is not None:
            self._fir_cache.move_to_end(src_rate)
            return kernel
        n = np.arange(-_SINC_HALF_WIDTH, _SINC_HALF_WIDTH + 1, dtype=np.float64)
        cutoff = 0.90 * (self.sample_rate / float(src_rate))
        sinc = np.sinc(cutoff * n) * cutoff
        window = np.hanning(len(n))
        kernel = (sinc * window)
        kernel /= np.sum(kernel)
        kernel = kernel.astype(np.float32)
        self._fir_cache[src_rate] = kernel
        if len(self._fir_cache) > _MAX_FIR_CACHE:
            self._fir_cache.popitem(last=False)
        return kernel

    def _resample_chunk_locked(self, samples: np.ndarray, src_rate: int) -> np.ndarray:
        if len(samples) == 0:
            return samples
        if self._resampler_rate != src_rate:
            self._reset_resampler_locked()
            self._resampler_rate = src_rate

        if src_rate == self.sample_rate:
            return samples

        # Apply streaming anti-aliasing low-pass FIR when downsampling.
        if src_rate > self.sample_rate:
            kernel = self._get_lpf_kernel(src_rate)
            k_len = len(kernel)  # 31
            tail_len = k_len - 1  # 30
            padded = np.concatenate((self._fir_tail, samples))
            self._fir_tail = padded[-tail_len:].copy()
            filtered = np.convolve(padded, kernel, mode="valid")
            # convolve 'valid' aligns output sample j to center index (j + 15) in padded.
            # Over multiple chunks this introduces a fixed group delay of _SINC_HALF_WIDTH / src_rate
            # (~0.3–0.6 ms), completely absorbed by the multi-tap echo estimator.
            work = filtered.astype(np.float32, copy=False)
        else:
            work = samples

        step = float(src_rate) / float(self.sample_rate)
        if not self._has_interp_prev:
            self._interp_prev = float(work[0])
            self._has_interp_prev = True
            self._resample_phase = 0.0

        # Extended signal: index 0 is previous chunk's last sample, index 1..len(work) are current.
        ext = np.empty(len(work) + 1, dtype=np.float32)
        ext[0] = self._interp_prev
        ext[1:] = work
        self._interp_prev = float(work[-1])

        pos = self._resample_phase + 1.0  # position in ext coordinates; starts at ext[1] = work[0]
        max_pos = float(len(work))
        if pos >= max_pos:
            # Extremely short chunk where next phase hasn't reached ext[len(work)] yet.
            self._resample_phase = (pos - len(work)) - 1.0
            return np.empty(0, dtype=np.float32)

        count = int(math.floor((max_pos - pos - 1e-9) / step)) + 1
        positions = pos + np.arange(count, dtype=np.float64) * step
        idx = np.floor(positions).astype(np.int64)
        idx = np.clip(idx, 0, len(ext) - 2)
        frac = (positions - idx).astype(np.float32)
        out = ext[idx] + (ext[idx + 1] - ext[idx]) * frac

        next_pos = pos + count * step
        self._resample_phase = (next_pos - len(work)) - 1.0
        return out.astype(np.float32, copy=False)

    def _append_ring_locked(self, data: np.ndarray) -> None:
        n = len(data)
        if n == 0:
            return
        cap = self._capacity
        if n >= cap:
            self._ring[:] = data[-cap:]
            self._write_pos = 0
            self._valid = cap
            return
        first = min(n, cap - self._write_pos)
        self._ring[self._write_pos : self._write_pos + first] = data[:first]
        rem = n - first
        if rem:
            self._ring[:rem] = data[first:]
        self._write_pos = (self._write_pos + n) % cap
        self._valid = min(cap, self._valid + n)

    def _append_zeros_locked(self, count: int) -> None:
        if count <= 0:
            return
        cap = self._capacity
        if count >= cap:
            self._ring.fill(0.0)
            self._write_pos = 0
            self._valid = cap
            return
        first = min(count, cap - self._write_pos)
        self._ring[self._write_pos : self._write_pos + first] = 0.0
        rem = count - first
        if rem:
            self._ring[:rem] = 0.0
        self._write_pos = (self._write_pos + count) % cap
        self._valid = min(cap, self._valid + count)

    def _slice_ring_locked(self, start_from_oldest: int, end_from_oldest: int) -> np.ndarray:
        """Return contiguous slice [start_from_oldest:end_from_oldest] of valid samples."""
        if start_from_oldest < 0:
            start_from_oldest = 0
        if end_from_oldest > self._valid:
            end_from_oldest = self._valid
        if start_from_oldest >= end_from_oldest:
            return np.empty(0, dtype=np.float32)
        cap = self._capacity
        oldest_idx = (self._write_pos - self._valid) % cap
        phys_start = (oldest_idx + start_from_oldest) % cap
        length = end_from_oldest - start_from_oldest
        if phys_start + length <= cap:
            return self._ring[phys_start : phys_start + length].copy()
        first = cap - phys_start
        out = np.empty(length, dtype=np.float32)
        out[:first] = self._ring[phys_start:]
        out[first:] = self._ring[: length - first]
        return out

    def feed_reference(self, pcm: bytes, sample_rate: int, timestamp: float) -> None:
        """Feed one playback PCM s16le mono chunk into the bounded reference ring buffer."""
        raw = _as_pcm16_bytes(pcm, "pcm")
        src_rate = _validate_rate(sample_rate)
        ts = _validate_finite("timestamp", timestamp)
        if not raw:
            return

        samples_in = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        chunk_rms = float(np.sqrt(np.mean(samples_in * samples_in)))
        chunk_dur = len(samples_in) / float(src_rate)

        with self._lock:
            if self._ref_end_ts is not None:
                if (
                    (self._last_feed_ts is not None and ts < self._last_feed_ts - 0.05)
                    or (ts - self._ref_end_ts > self.max_reference_s)
                ):
                    self._reset_reference_locked()

            resampled = self._resample_chunk_locked(samples_in, src_rate)

            if self._ref_end_ts is None:
                self._ref_end_ts = ts
            else:
                gap = ts - self._ref_end_ts
                if gap > 0.045:
                    pad_samples = int(round(gap * self.sample_rate))
                    self._append_zeros_locked(pad_samples)
                    self._ref_end_ts = ts

            self._append_ring_locked(resampled)
            self._ref_end_ts += len(resampled) / float(self.sample_rate)
            self._last_feed_ts = ts
            if chunk_rms >= _REF_ACTIVE_RMS:
                # Audio chunk starts around ts and spans chunk_dur (or ends at _ref_end_ts).
                self._last_active_ref_ts = max(ts, self._ref_end_ts)

    def _analyze_echo(
        self,
        x0: np.ndarray,
        energy_x: float,
        ref: np.ndarray,
        expected_k: int | None,
    ) -> tuple[bool, float, float, int | None]:
        """Estimate echo correlation & multi-tap residual against reference slice."""
        n = len(x0)
        if len(ref) < n:
            pad = np.zeros(n - len(ref), dtype=np.float32)
            ref = np.concatenate((pad, ref))
        m = len(ref)
        num_lags = m - n + 1
        if num_lags <= 0:
            return False, 0.0, 1.0, None

        # Normalized sliding zero-mean cross-correlation via FFT + cumulative sums.
        fft_len = 1 << (m + n - 1).bit_length()
        corr_full = np.fft.irfft(
            np.fft.rfft(ref, fft_len) * np.conj(np.fft.rfft(x0, fft_len)),
            fft_len,
        )
        dots = corr_full[:num_lags]

        r64 = ref.astype(np.float64, copy=False)
        cs1 = np.empty(m + 1, dtype=np.float64)
        cs1[0] = 0.0
        np.cumsum(r64, out=cs1[1:])

        cs2 = np.empty(m + 1, dtype=np.float64)
        cs2[0] = 0.0
        np.cumsum(r64 * r64, out=cs2[1:])

        sum_r = cs1[n:] - cs1[:-n]
        sum_r2 = cs2[n:] - cs2[:-n]
        energy_r = sum_r2 - (sum_r * sum_r) / float(n)
        min_energy = max(1e-7, float(n) * (_REF_ACTIVE_RMS ** 2))
        energy_r_safe = np.maximum(energy_r, min_energy)
        rho = dots / np.sqrt(energy_r_safe * max(energy_x, _EPS))

        abs_rho = np.abs(rho)
        best_k = int(np.argmax(abs_rho))
        best_rho = float(abs_rho[best_k])

        candidate_ks = [best_k]
        if expected_k is not None and 0 <= expected_k < num_lags and abs(expected_k - best_k) > 4:
            candidate_ks.append(expected_k)

        best_explained = 0.0
        best_residual = 1.0
        chosen_k = best_k
        any_echo = False

        for center_k in candidate_ks:
            explained = self._multi_tap_explained(x0, energy_x, ref, center_k)
            rho_val = float(abs_rho[center_k])
            near_lock = expected_k is not None and abs(center_k - expected_k) <= 6
            is_echo = (
                (rho_val >= 0.36 and explained >= 0.22) or (explained >= 0.35)
                if near_lock
                else (rho_val >= 0.56 and explained >= 0.38) or (explained >= 0.45)
            )
            if is_echo and (not any_echo or explained > best_explained):
                any_echo = True
                best_explained = explained
                chosen_k = center_k
            elif not any_echo and explained > best_explained:
                best_explained = explained
                chosen_k = center_k

        best_residual = math.sqrt(max(0.0, 1.0 - best_explained))
        return any_echo, best_explained, best_residual, (chosen_k if any_echo else None)

    @staticmethod
    def _multi_tap_explained(
        x0: np.ndarray,
        energy_x: float,
        ref: np.ndarray,
        center_k: int,
    ) -> float:
        """Fit a compact linear echo filter [-2..+4] around center_k without vowel overfit."""
        n = len(x0)
        m = len(ref)
        taps = [k for k in range(center_k - 2, center_k + 5) if 0 <= k <= m - n]
        if not taps:
            return 0.0
        cols = np.empty((n, len(taps)), dtype=np.float64)
        for i, lag in enumerate(taps):
            seg = ref[lag : lag + n]
            cols[:, i] = seg - float(np.mean(seg))

        ata = cols.T @ cols
        mean_diag = float(np.trace(ata)) / float(len(taps))
        if mean_diag <= 1e-10:
            return 0.0
        reg = 0.015 * mean_diag + 1e-7
        ata[np.diag_indices_from(ata)] += reg
        atx = cols.T @ x0.astype(np.float64, copy=False)
        try:
            weights = np.linalg.solve(ata, atx)
        except np.linalg.LinAlgError:
            return 0.0
        y_hat = cols @ weights
        err = x0.astype(np.float64, copy=False) - y_hat
        err_energy = float(np.dot(err, err))
        explained = 1.0 - (err_energy / max(energy_x, _EPS))
        return float(min(max(explained, 0.0), 1.0))

    def observe(self, pcm16: bytes, timestamp: float, probability: float) -> Decision:
        """Classify one microphone capture frame using VAD probability and playback reference."""
        raw = _as_pcm16_bytes(pcm16, "pcm16")
        ts = _validate_finite("timestamp", timestamp)
        prob = min(max(_validate_finite("probability", probability), 0.0), 1.0)
        if not raw:
            return Decision(speech=False, echo=False, interrupt=False, confidence=0.0)

        frame = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        n = len(frame)
        frame_dur = n / float(self.sample_rate)

        with self._obs_lock:
            if self._last_obs_ts is not None and (ts < self._last_obs_ts - 0.05 or ts - self._last_obs_ts > 2.5):
                self._reset_capture_state()
            self._last_obs_ts = ts

            mic_rms = float(np.sqrt(np.mean(frame * frame)))
            x0 = frame - float(np.mean(frame))
            energy_x = float(np.dot(x0, x0))

            lookback = self.max_delay_s + frame_dur + 0.06
            lookahead = 0.08

            with self._lock:
                ref_end_ts = self._ref_end_ts
                last_active_ts = self._last_active_ref_ts
                valid = self._valid
                ref_gen = self._ref_generation
                locked_delay_s = self._locked_delay_s
                if ref_end_ts is not None and valid > 0:
                    ref_start_ts = ref_end_ts - (valid / float(self.sample_rate))
                    win_start_ts = ts - lookback
                    win_end_ts = ts + lookahead
                    s_idx = int(math.floor((win_start_ts - ref_start_ts) * self.sample_rate))
                    e_idx = int(math.ceil((win_end_ts - ref_start_ts) * self.sample_rate))
                    ref_slice = self._slice_ring_locked(s_idx, e_idx)
                    actual_win_start_ts = ref_start_ts + max(0, s_idx) / float(self.sample_rate)
                else:
                    ref_start_ts = ts
                    ref_slice = np.empty(0, dtype=np.float32)
                    actual_win_start_ts = ts

            playback_active = (
                last_active_ts is not None
                and ref_end_ts is not None
                and ts >= (ref_start_ts - 0.10)
                and ts <= (last_active_ts + self.tail_hold_s + frame_dur)
            )

            ref_rms = float(np.sqrt(np.mean(ref_slice * ref_slice))) if len(ref_slice) else 0.0

            echo_detected = False
            explained_ratio = 0.0
            residual_ratio = 1.0
            residual_rms = mic_rms

            if playback_active and len(ref_slice) >= max(64, n // 2) and ref_rms >= _REF_ACTIVE_RMS and mic_rms >= _MIC_ACTIVE_RMS:
                expected_k = None
                if locked_delay_s is not None and len(ref_slice) >= n:
                    # expected frame start timestamp when frame ends at ts
                    target_start_ts = (ts - frame_dur) - locked_delay_s
                    expected_k = int(round((target_start_ts - actual_win_start_ts) * self.sample_rate))
                echo_detected, explained_ratio, residual_ratio, matched_k = self._analyze_echo(
                    x0, energy_x, ref_slice, expected_k
                )
                residual_rms = mic_rms * residual_ratio

                if len(ref_slice) >= n:
                    if matched_k is not None and explained_ratio >= 0.72:
                        matched_start_ts = actual_win_start_ts + matched_k / float(self.sample_rate)
                        new_delay_s = (ts - frame_dur) - matched_start_ts
                        with self._lock:
                            if self._ref_generation == ref_gen:
                                self._locked_delay_s = new_delay_s
                                self._lock_confidence = min(10, self._lock_confidence + 1)
                    elif not echo_detected:
                        with self._lock:
                            if self._ref_generation == ref_gen and self._lock_confidence > 0:
                                self._lock_confidence -= 1
                                if self._lock_confidence == 0:
                                    self._locked_delay_s = None
            else:
                if not playback_active:
                    with self._lock:
                        if self._ref_generation == ref_gen:
                            self._locked_delay_s = None
                            self._lock_confidence = 0

            # Update adaptive noise floor only on clean non-echo, low-VAD frames.
            if not echo_detected and prob < 0.25 and mic_rms >= 0.0005:
                if not self._noise_initialized:
                    self._noise_rms = min(max(mic_rms, 0.001), 0.04)
                    self._noise_initialized = True
                else:
                    self._noise_rms = min(max(0.92 * self._noise_rms + 0.08 * mic_rms, 0.001), 0.05)

            if not playback_active:
                prob_thr = self.keep_prob if self._in_speech else self.onset_prob
                energy_ok = mic_rms >= max(0.005, self._noise_rms * (1.25 if self._in_speech else 1.55))
                is_speech = (prob >= prob_thr) and energy_ok
                self._in_speech = is_speech
                self._barge_streak = 0
                conf = float(min(max(prob * (1.0 if energy_ok else 0.35), 0.0), 1.0))
                return Decision(speech=is_speech, echo=False, interrupt=False, confidence=conf)

            if not echo_detected:
                prob_thr = self.keep_prob if self._in_speech else self.onset_prob
                energy_ok = mic_rms >= max(0.008, self._noise_rms * 1.65)
                candidate = (prob >= prob_thr) and energy_ok
                if candidate:
                    self._barge_streak = min(self.barge_in_confirm_frames, self._barge_streak + 1)
                else:
                    self._barge_streak = 0
                confirmed = (self._in_speech and candidate) or (self._barge_streak >= self.barge_in_confirm_frames)
                self._in_speech = confirmed
                conf = float(min(max(prob if candidate else prob * 0.4, 0.0), 1.0))
                return Decision(speech=confirmed, echo=False, interrupt=confirmed, confidence=conf)

            # Playback is active AND echo correlation matched: require meaningful residual energy (double-talk).
            dt_prob_thr = self.keep_prob if self._in_speech else self.double_talk_prob
            candidate_dt = (
                prob >= dt_prob_thr
                and residual_ratio >= 0.44
                and residual_rms >= max(0.012, self._noise_rms * 1.85, mic_rms * 0.42)
            )
            if candidate_dt:
                self._barge_streak = min(self.barge_in_confirm_frames, self._barge_streak + 1)
            else:
                self._barge_streak = 0

            confirmed_dt = (self._in_speech and candidate_dt) or (self._barge_streak >= self.barge_in_confirm_frames)
            self._in_speech = confirmed_dt
            if confirmed_dt:
                conf = float(min(max(prob * min(1.0, residual_ratio / 0.72), 0.0), 1.0))
                return Decision(speech=True, echo=True, interrupt=True, confidence=conf)

            # Pure echo suppressed.
            conf = float(min(max(prob * (1.0 - explained_ratio) * 0.4, 0.0), 0.35))
            return Decision(speech=False, echo=True, interrupt=False, confidence=conf)

"""Astra Desktop Assistant — Speech Synthesis (TTS) & Audio Pipeline.

Module: astra_assistant.app.voice_studio
Reference Specification: ORIGINAL_REQUEST.md (R5), PROJECT.md (Feature 19-21)

This module implements a production-grade 4-tier speech synthesis pipeline:
- Tier 1: Cloud TTS via Voice Studio / Fish Audio API (requires FISH_API_KEY / VOICE_STUDIO_KEY)
- Tier 2: Local Neural TTS via edge-tts (ru-RU-SvetlanaNeural, zero-config high quality)
- Tier 3: Offline Windows SAPI via pyttsx3 (Microsoft Irina Desktop - Russian)
- Tier 4: Algorithmic Synthetic PCM/WAV speech generator (fail-safe for isolated/test environments)

Outputs Base64 Data URIs (data:audio/mp3;base64,... or data:audio/wav;base64,...)
and extracts real-time amplitude envelope and phoneme/formant hints ('aa', 'ih', 'ou')
synchronized with speech playback for 3D VRM avatar lipsync.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import io
import json
import logging
import math
import os
import re
import struct
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger("astra_assistant.voice_studio")

# Try optional third-party modules
try:
    import requests  # type: ignore
except ImportError:
    requests = None  # type: ignore

try:
    import urllib.error
    import urllib.request
except ImportError:
    urllib = None  # type: ignore

try:
    import edge_tts  # type: ignore
except ImportError:
    edge_tts = None  # type: ignore

try:
    import pyttsx3  # type: ignore
except ImportError:
    pyttsx3 = None  # type: ignore


# ---------------------------------------------------------------------------
# Phonetic & Blend Shape Mappings (VRM 'aa', 'ih', 'ou' Targets)
# ---------------------------------------------------------------------------

# Vowel mappings to VRM blendshapes and formant frequencies (F1, F2 in Hz)
VOWEL_MAP: dict[str, tuple[str, float, float, float]] = {
    # Russian Cyrillic vowels -> (blendshape, F1, F2, default_weight)
    "а": ("aa", 750.0, 1200.0, 0.90),
    "я": ("aa", 720.0, 1300.0, 0.85),
    "о": ("aa", 500.0, 950.0, 0.80),
    "у": ("ou", 350.0, 800.0, 0.85),
    "ю": ("ou", 340.0, 850.0, 0.80),
    "ё": ("ou", 380.0, 900.0, 0.75),
    "и": ("ih", 300.0, 2200.0, 0.80),
    "ы": ("ih", 330.0, 1900.0, 0.75),
    "е": ("ih", 400.0, 1850.0, 0.80),
    "э": ("ih", 450.0, 1750.0, 0.85),
    # Latin / English vowels
    "a": ("aa", 750.0, 1200.0, 0.90),
    "o": ("aa", 500.0, 950.0, 0.80),
    "u": ("ou", 350.0, 800.0, 0.85),
    "i": ("ih", 300.0, 2200.0, 0.80),
    "e": ("ih", 400.0, 1850.0, 0.80),
    "y": ("ih", 330.0, 1900.0, 0.75),
}


# ---------------------------------------------------------------------------
# Audio Parsing Utilities (MP3 & WAV)
# ---------------------------------------------------------------------------

def parse_mp3_duration(data: bytes) -> tuple[float, int, int]:
    """Parse MPEG Layer III frame headers to compute exact duration and sample rate.

    Returns:
        (duration_seconds, frame_count, sample_rate)
    """
    if not data:
        return 0.0, 0, 24000

    bitrates_v1_l3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
    bitrates_v2_l3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
    sample_rates_v1 = [44100, 48000, 32000, 0]
    sample_rates_v2 = [22050, 24000, 16000, 0]
    sample_rates_v25 = [11025, 12000, 8000, 0]

    offset = 0
    # Skip ID3v2 header if present
    if data.startswith(b"ID3") and len(data) >= 10:
        tag_size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        offset = 10 + tag_size

    total_samples = 0
    sample_rate = 24000
    frame_count = 0

    while offset + 4 <= len(data):
        b1, b2, b3 = data[offset], data[offset + 1], data[offset + 2]
        if b1 == 0xFF and (b2 & 0xE0) == 0xE0:
            version_bits = (b2 >> 3) & 0x03
            layer_bits = (b2 >> 1) & 0x03
            br_idx = (b3 >> 4) & 0x0F
            sr_idx = (b3 >> 2) & 0x03
            padding = (b3 >> 1) & 0x01

            # Only care about Layer III (layer_bits == 1)
            if layer_bits == 1:
                if version_bits == 3:  # MPEG 1
                    sr = sample_rates_v1[sr_idx]
                    br = bitrates_v1_l3[br_idx] * 1000
                    spf = 1152
                    frame_len = (144 * br // sr) + padding if sr and br else 0
                elif version_bits in (0, 2):  # MPEG 2 or 2.5
                    sr = sample_rates_v2[sr_idx] if version_bits == 2 else sample_rates_v25[sr_idx]
                    br = bitrates_v2_l3[br_idx] * 1000
                    spf = 576
                    frame_len = (72 * br // sr) + padding if sr and br else 0
                else:
                    frame_len = 0

                if frame_len > 0 and sr > 0:
                    sample_rate = sr
                    total_samples += spf
                    frame_count += 1
                    offset += frame_len
                    continue
        offset += 1

    duration = (total_samples / sample_rate) if (sample_rate > 0 and total_samples > 0) else 0.0
    return duration, frame_count, sample_rate


def parse_wav_duration_and_samples(data: bytes) -> tuple[float, list[int], int]:
    """Parse RIFF WAV data, returning (duration_seconds, int16_mono_samples, framerate)."""
    if not data or len(data) < 44:
        return 0.0, [], 24000

    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            n_frames = wf.getnframes()
            raw_frames = wf.readframes(n_frames)

        duration = n_frames / float(framerate) if framerate > 0 else 0.0
        samples: list[int] = []

        if sampwidth == 2:
            count = len(raw_frames) // 2
            unpacked = struct.unpack(f"<{count}h", raw_frames)
            if n_channels == 1:
                samples = list(unpacked)
            elif n_channels == 2:
                # Average left and right channels to mono
                samples = [
                    (unpacked[i] + unpacked[i + 1]) // 2
                    for i in range(0, count, 2)
                ]
            else:
                samples = [unpacked[i] for i in range(0, count, n_channels)]
        elif sampwidth == 1:
            # 8-bit unsigned PCM
            samples = [(int(b) - 128) * 256 for b in raw_frames]

        return duration, samples, framerate
    except Exception as e:
        logger.debug("Failed to parse WAV frames: %s", e)
        return 0.0, [], 24000


# ---------------------------------------------------------------------------
# Synthetic Audio Generator (Tier 4 Fail-Safe)
# ---------------------------------------------------------------------------

def generate_synthetic_audio(
    text: str,
    sample_rate: int = 24000,
    base_f0: float = 220.0
) -> tuple[bytes, float]:
    """Algorithmic formant-synthesized speech generator.

    Provides a clean-room, zero-dependency fail-safe implementation producing
    melodic voiced syllables with vowel formants and intonation contours.
    """
    cleaned_text = text.strip()
    if not cleaned_text:
        # Return 0.1s of quiet silence
        n_silence = int(sample_rate * 0.1)
        raw = struct.pack(f"<{n_silence}h", *([0] * n_silence))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(raw)
        return buf.getvalue(), 0.1

    words = re.findall(r"[\w]+|[.,!?;]", cleaned_text, re.UNICODE)
    if not words:
        # Non-speech / pure emoji fallback tone (pleasant harmonic chime with duration >= 0.5s)
        fallback_dur = 0.5
        n_samples = int(sample_rate * fallback_dur)
        samples = []
        for i in range(n_samples):
            rel = i / float(n_samples)
            # Attack and exponential decay envelope
            env = math.exp(-3.0 * rel) * math.sin(math.pi * min(1.0, rel * 10.0))
            # Harmonic chime (A4 440Hz + E5 660Hz)
            t = i / float(sample_rate)
            val = (0.6 * math.sin(2.0 * math.pi * 440.0 * t) + 0.4 * math.sin(2.0 * math.pi * 659.25 * t)) * env
            clamped = max(-32767, min(32767, int(val * 16000)))
            samples.append(clamped)

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            raw = struct.pack(f"<{len(samples)}h", *samples)
            wf.writeframes(raw)

        return buf.getvalue(), fallback_dur

    total_words = max(1, len(words))
    samples: list[int] = []

    phase_f0 = 0.0
    phase_f1 = 0.0
    phase_f2 = 0.0

    for w_idx, token in enumerate(words):
        if token in ",.!?;":
            pause_sec = 0.22 if token in ".!?" else 0.12
            n_pause = int(sample_rate * pause_sec)
            samples.extend([0] * n_pause)
            continue

        chars = list(token.lower())
        for ch in chars:
            if ch in VOWEL_MAP:
                _, f1, f2, _ = VOWEL_MAP[ch]
                dur_sec = 0.13
                is_voiced = True
            else:
                dur_sec = 0.06
                is_voiced = False
                f1 = 500.0
                f2 = 1200.0

            n_samples = max(1, int(sample_rate * dur_sec))

            # Intonation contour: subtle declination with pitch rise on question mark
            pitch_mod = 1.0 - 0.12 * (w_idx / total_words)
            if "?" in cleaned_text and w_idx >= total_words - 2:
                pitch_mod = 1.25
            cur_f0 = base_f0 * pitch_mod

            for i in range(n_samples):
                # Hann-like envelope windowing to avoid audio clicks
                rel_pos = i / float(n_samples)
                if rel_pos < 0.15:
                    env = rel_pos / 0.15
                elif rel_pos > 0.80:
                    env = (1.0 - rel_pos) / 0.20
                else:
                    env = 1.0

                if is_voiced:
                    phase_f0 += 2.0 * math.pi * cur_f0 / sample_rate
                    phase_f1 += 2.0 * math.pi * f1 / sample_rate
                    phase_f2 += 2.0 * math.pi * f2 / sample_rate
                    val = (
                        0.55 * math.sin(phase_f0)
                        + 0.28 * math.sin(phase_f1)
                        + 0.17 * math.sin(phase_f2)
                    ) * env
                else:
                    # Light soft noise for consonants
                    phase_f0 += 2.0 * math.pi * 400.0 / sample_rate
                    val = (0.04 * math.sin(phase_f0 * 2.3)) * env

                clamped = max(-32767, min(32767, int(val * 16000)))
                samples.append(clamped)

        # Word boundary pause
        samples.extend([0] * int(sample_rate * 0.07))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        raw = struct.pack(f"<{len(samples)}h", *samples)
        wf.writeframes(raw)

    wav_bytes = buf.getvalue()
    duration = len(samples) / float(sample_rate)
    return wav_bytes, duration


# ---------------------------------------------------------------------------
# VoiceStudioClient Class (4-Tier TTS Pipeline)
# ---------------------------------------------------------------------------

class VoiceStudioClient:
    """Multi-tier Speech Synthesis Client for Astra Desktop Assistant."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        default_voice: str = "ru-RU-SvetlanaNeural"
    ):
        self.api_key = api_key or os.environ.get("FISH_API_KEY") or os.environ.get("VOICE_STUDIO_KEY")
        self.api_url = api_url or os.environ.get("FISH_API_URL") or os.environ.get("VOICE_STUDIO_URL") or "https://api.fish.audio/v1/tts"
        self.default_voice = os.environ.get("EDGE_TTS_VOICE", default_voice)

    # -----------------------------------------------------------------------
    # Tier 1: Cloud TTS (Voice Studio / Fish Audio)
    # -----------------------------------------------------------------------

    def synthesize_cloud(
        self, text: str, voice_id: Optional[str] = None
    ) -> Optional[Tuple[bytes, str, float]]:
        """Tier 1: Request TTS from Fish Audio / Voice Studio API.

        Returns (audio_bytes, mime_type, duration) or None if unconfigured/failed.
        """
        api_key = self.api_key or os.environ.get("FISH_API_KEY") or os.environ.get("VOICE_STUDIO_KEY")
        if not api_key:
            return None

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "text": text,
            "reference_id": voice_id or "default",
            "format": "mp3",
            "latency": "normal"
        }

        try:
            if requests:
                resp = requests.post(self.api_url, headers=headers, json=payload, timeout=5.0)
                if resp.status_code == 200 and resp.content:
                    dur, _, _ = parse_mp3_duration(resp.content)
                    return resp.content, "audio/mp3", dur
            elif urllib:
                req = urllib.request.Request(
                    self.api_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=5.0) as response:
                    content = response.read()
                    if content:
                        dur, _, _ = parse_mp3_duration(content)
                        return content, "audio/mp3", dur
        except Exception as e:
            logger.warning("Tier 1 (Fish Audio / Voice Studio) request failed: %s", e)

        return None

    # -----------------------------------------------------------------------
    # Tier 2: Neural Local/Online TTS (edge-tts)
    # -----------------------------------------------------------------------

    async def _async_edge_tts(
        self, text: str, voice: str
    ) -> Tuple[bytes, float, List[Dict[str, Any]]]:
        """Async worker streaming audio and WordBoundary timing from edge-tts."""
        comm = edge_tts.Communicate(text, voice=voice, boundary="WordBoundary")
        chunks: List[bytes] = []
        word_boundaries: List[Dict[str, Any]] = []

        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                word_boundaries.append(chunk)

        audio_bytes = b"".join(chunks)
        dur, _, _ = parse_mp3_duration(audio_bytes)

        # If word boundaries indicate longer speech, honor the maximum
        if word_boundaries:
            last = word_boundaries[-1]
            end_sec = (last.get("offset", 0) + last.get("duration", 0)) / 10000000.0
            dur = max(dur, end_sec)

        return audio_bytes, dur, word_boundaries

    def synthesize_edge_tts(
        self, text: str, voice_id: Optional[str] = None
    ) -> Optional[Tuple[bytes, str, float, List[Dict[str, Any]]]]:
        """Tier 2: Synthesize neural audio using edge-tts.

        Returns (audio_bytes, mime_type, duration, word_boundaries) or None on failure.
        """
        if edge_tts is None:
            return None

        voice = voice_id if (voice_id and "Neural" in voice_id) else self.default_voice

        try:
            # Check if an asyncio event loop is already running in current thread
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

            if loop and loop.is_running():
                # Run in worker thread to prevent event loop collision in async frameworks
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    audio_bytes, duration, wb = pool.submit(
                        lambda: asyncio.run(self._async_edge_tts(text, voice))
                    ).result(timeout=10.0)
            else:
                audio_bytes, duration, wb = asyncio.run(self._async_edge_tts(text, voice))

            if audio_bytes:
                return audio_bytes, "audio/mp3", duration, wb
        except Exception as e:
            logger.warning("Tier 2 (edge-tts) failed: %s", e)

        return None

    # -----------------------------------------------------------------------
    # Tier 3: Offline Windows SAPI (pyttsx3)
    # -----------------------------------------------------------------------

    def synthesize_pyttsx3(
        self, text: str, voice_id: Optional[str] = None
    ) -> Optional[Tuple[bytes, str, float, List[int]]]:
        """Tier 3: Synthesize local offline speech using Windows SAPI / pyttsx3.

        Returns (wav_bytes, "audio/wav", duration, samples) or None on failure.
        """
        if pyttsx3 is None:
            return None

        temp_path = None
        try:
            engine = pyttsx3.init()
            voices = engine.getProperty("voices") or []

            chosen_voice_id = None
            for v in voices:
                v_name = (v.name or "").lower()
                v_id = (v.id or "").lower()
                if voice_id and (voice_id.lower() in v_id or voice_id.lower() in v_name):
                    chosen_voice_id = v.id
                    break
                # Default to Russian voice (Irina) if present
                if "irina" in v_name or "russian" in v_name:
                    chosen_voice_id = v.id
                    break

            if chosen_voice_id:
                engine.setProperty("voice", chosen_voice_id)
            elif voices:
                engine.setProperty("voice", voices[0].id)

            engine.setProperty("rate", 170)
            engine.setProperty("volume", 1.0)

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                temp_path = tf.name

            engine.save_to_file(text, temp_path)
            engine.runAndWait()

            with open(temp_path, "rb") as f:
                wav_bytes = f.read()

            duration, samples, _ = parse_wav_duration_and_samples(wav_bytes)
            if wav_bytes:
                return wav_bytes, "audio/wav", duration, samples
        except Exception as e:
            logger.warning("Tier 3 (pyttsx3) failed: %s", e)
        finally:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

        return None

    # -----------------------------------------------------------------------
    # Tier 4: Synthetic PCM Fail-Safe
    # -----------------------------------------------------------------------

    def synthesize_synthetic(
        self, text: str, voice_id: Optional[str] = None
    ) -> Tuple[bytes, str, float, List[int]]:
        """Tier 4: Pure algorithmic speech synthesizer fail-safe."""
        wav_bytes, duration = generate_synthetic_audio(text)
        _, samples, _ = parse_wav_duration_and_samples(wav_bytes)
        return wav_bytes, "audio/wav", duration, samples

    # -----------------------------------------------------------------------
    # Lipsync Feature Extraction: Amplitude Envelope & Phonemes
    # -----------------------------------------------------------------------

    def extract_amplitude_envelope(
        self,
        audio_bytes: bytes,
        mime_type: str,
        duration: float,
        samples: Optional[List[int]] = None,
        word_boundaries: Optional[List[Dict[str, Any]]] = None,
        target_fps: int = 25
    ) -> List[float]:
        """Extract a normalized [0.0, 1.0] amplitude envelope for UI speech bars / lipsync."""
        if duration <= 0:
            return [0.0]

        n_points = max(20, int(duration * target_fps))

        # If PCM samples are available (WAV from pyttsx3 or synthetic)
        if samples and len(samples) > 0:
            chunk_size = max(1, len(samples) // n_points)
            rms_values: List[float] = []

            for i in range(n_points):
                start = i * chunk_size
                end = min(len(samples), start + chunk_size)
                window = samples[start:end]
                if not window:
                    rms_values.append(0.0)
                    continue
                sum_sq = sum(s * s for s in window)
                rms = math.sqrt(sum_sq / float(len(window))) / 32768.0
                rms_values.append(rms)

            max_rms = max(rms_values) if rms_values else 0.0
            if max_rms > 0.001:
                return [round(min(1.0, (r / max_rms) * 0.95), 3) for r in rms_values]
            return [round(r, 3) for r in rms_values]

        # For MP3 with word boundaries (edge-tts)
        if word_boundaries:
            envelope = [0.0] * n_points
            dt = duration / float(n_points)

            for wb in word_boundaries:
                w_start = wb.get("offset", 0) / 10000000.0
                w_dur = wb.get("duration", 0) / 10000000.0
                w_end = w_start + w_dur

                start_idx = max(0, min(n_points - 1, int(w_start / dt)))
                end_idx = max(0, min(n_points - 1, int(w_end / dt)))

                span = max(1, end_idx - start_idx + 1)
                for step, idx in enumerate(range(start_idx, end_idx + 1)):
                    # Bell curve envelope over each spoken word
                    norm_pos = step / float(span)
                    curve = math.sin(norm_pos * math.pi)
                    envelope[idx] = max(envelope[idx], round(0.3 + 0.65 * curve, 3))

            return envelope

        # General rhythmic speech envelope based on duration
        envelope = []
        for i in range(n_points):
            t = (i / float(n_points)) * duration
            # Harmonic cadence modeling speech syllables (~4 Hz syllable rate)
            val = 0.5 + 0.35 * math.sin(t * 2.0 * math.pi * 3.8) + 0.15 * math.cos(t * 2.0 * math.pi * 7.6)
            envelope.append(round(max(0.0, min(1.0, val)), 3))

        return envelope

    def extract_phonemes(
        self,
        text: str,
        duration: float,
        word_boundaries: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        """Extract timestamped phoneme / blend shape hints ('aa', 'ih', 'ou') for Three.js VRM."""
        phonemes: List[Dict[str, Any]] = []
        if not text.strip() or duration <= 0:
            return phonemes

        if word_boundaries:
            # High-accuracy phonemes aligned with edge-tts WordBoundary events
            for wb in word_boundaries:
                w_text = wb.get("text", "")
                w_start = wb.get("offset", 0) / 10000000.0
                w_dur = wb.get("duration", 0) / 10000000.0

                vowels = [
                    (idx, ch.lower())
                    for idx, ch in enumerate(w_text)
                    if ch.lower() in VOWEL_MAP
                ]
                if not vowels:
                    mid_time = w_start + w_dur * 0.5
                    phonemes.append({
                        "time": round(mid_time, 3),
                        "time_ms": int(mid_time * 1000),
                        "phoneme": "aa",
                        "blendshape": "aa",
                        "weight": 0.5
                    })
                else:
                    n_v = len(vowels)
                    step = w_dur / float(n_v + 1)
                    for i, (_, ch) in enumerate(vowels):
                        t = w_start + (i + 1) * step
                        blendshape, _, _, weight = VOWEL_MAP[ch]
                        phonemes.append({
                            "time": round(t, 3),
                            "time_ms": int(t * 1000),
                            "phoneme": blendshape,
                            "blendshape": blendshape,
                            "weight": round(weight, 3)
                        })
        else:
            # Proportional phonetic segmentation across audio duration
            tokens = re.findall(r"[\w]+|[.,!?;]", text, re.UNICODE)
            if not tokens:
                mid = max(0.25, duration * 0.5)
                return [{
                    "time": round(mid, 3),
                    "time_ms": int(mid * 1000),
                    "phoneme": "aa",
                    "blendshape": "aa",
                    "weight": 0.5,
                }]
            total_chars = max(1, sum(max(1, len(t)) for t in tokens))
            time_per_char = max(0.02, (duration * 0.90) / float(total_chars))
            current_time = 0.05

            for token in tokens:
                if token in ".,!?;":
                    current_time += 0.15
                    continue

                w_chars = list(token.lower())
                vowels = [
                    (idx, ch) for idx, ch in enumerate(w_chars) if ch in VOWEL_MAP
                ]
                w_dur = max(0.08, len(w_chars) * time_per_char)

                if not vowels:
                    mid = current_time + w_dur * 0.5
                    phonemes.append({
                        "time": round(mid, 3),
                        "time_ms": int(mid * 1000),
                        "phoneme": "aa",
                        "blendshape": "aa",
                        "weight": 0.5
                    })
                else:
                    n_v = len(vowels)
                    step = w_dur / float(n_v + 1)
                    for i, (_, ch) in enumerate(vowels):
                        t = current_time + (i + 1) * step
                        blendshape, _, _, weight = VOWEL_MAP[ch]
                        phonemes.append({
                            "time": round(t, 3),
                            "time_ms": int(t * 1000),
                            "phoneme": blendshape,
                            "blendshape": blendshape,
                            "weight": round(weight, 3)
                        })

                current_time += w_dur + 0.04

        return phonemes

    # -----------------------------------------------------------------------
    # Main Synthesis Dispatcher
    # -----------------------------------------------------------------------

    def synthesize(
        self,
        text: str,
        voice_id: Optional[str] = None,
        force_tier: Optional[int] = None
    ) -> Dict[str, Any]:
        """Synthesize speech with multi-tier fallback and lipsync envelope analysis.

        Args:
            text: Text string to synthesize.
            voice_id: Optional voice model identifier.
            force_tier: Optional tier selector (1=Cloud, 2=edge-tts, 3=pyttsx3, 4=synthetic).

        Returns:
            {
                "success": True,
                "audio_url": "data:audio/mp3;base64,...",
                "duration": float,
                "amplitude_envelope": list[float],
                "phonemes": list[dict],
                "visemes": list[dict],
                "tier_used": str,
                "mime_type": str
            }
        """
        text_clean = text.strip()
        if not text_clean:
            wav_bytes, dur = generate_synthetic_audio("")
            b64_audio = base64.b64encode(wav_bytes).decode("ascii")
            return {
                "success": True,
                "audio_url": f"data:audio/wav;base64,{b64_audio}",
                "duration": 0.0,
                "amplitude_envelope": [0.0],
                "phonemes": [],
                "visemes": [],
                "tier_used": "tier4_synthetic",
                "mime_type": "audio/wav"
            }

        audio_bytes: Optional[bytes] = None
        mime_type = "audio/mp3"
        duration = 1.0
        tier_used = "none"
        samples: Optional[List[int]] = None
        word_boundaries: Optional[List[Dict[str, Any]]] = None

        # Tier 1: Cloud API (Voice Studio / Fish Audio)
        if force_tier == 1 or (force_tier is None and (self.api_key or os.environ.get("FISH_API_KEY") or os.environ.get("VOICE_STUDIO_KEY"))):
            res_t1 = self.synthesize_cloud(text_clean, voice_id=voice_id)
            if res_t1:
                audio_bytes, mime_type, duration = res_t1
                tier_used = "tier1_fish_audio"

        # Tier 2: Neural edge-tts
        if not audio_bytes and (force_tier in (None, 2)):
            res_t2 = self.synthesize_edge_tts(text_clean, voice_id=voice_id)
            if res_t2:
                audio_bytes, mime_type, duration, word_boundaries = res_t2
                tier_used = "tier2_edge_tts"

        # Tier 3: Offline Windows SAPI via pyttsx3
        if not audio_bytes and (force_tier in (None, 3)):
            res_t3 = self.synthesize_pyttsx3(text_clean, voice_id=voice_id)
            if res_t3:
                audio_bytes, mime_type, duration, samples = res_t3
                tier_used = "tier3_pyttsx3"

        # Tier 4: Algorithmic Synthetic Generator (Absolute Fail-Safe)
        if not audio_bytes or duration <= 0.0:
            audio_bytes, mime_type, duration, samples = self.synthesize_synthetic(text_clean, voice_id=voice_id)
            tier_used = "tier4_synthetic"

        # Compute amplitude envelope and phonemes
        amplitude_envelope = self.extract_amplitude_envelope(
            audio_bytes,
            mime_type,
            duration,
            samples=samples,
            word_boundaries=word_boundaries
        )
        phonemes = self.extract_phonemes(
            text_clean,
            duration,
            word_boundaries=word_boundaries
        )

        b64_audio = base64.b64encode(audio_bytes).decode("ascii")
        audio_url = f"data:{mime_type};base64,{b64_audio}"

        return {
            "success": True,
            "audio_url": audio_url,
            "duration": round(duration, 3),
            "amplitude_envelope": amplitude_envelope,
            "phonemes": phonemes,
            "visemes": phonemes,  # Alias for consumers expecting 'visemes'
            "tier_used": tier_used,
            "mime_type": mime_type
        }

    def synthesize_b64(
        self, text: str, voice_id: Optional[str] = None
    ) -> Tuple[str, float]:
        """Convenience method returning (audio_url, duration) for bridge integration."""
        res = self.synthesize(text, voice_id=voice_id)
        return res["audio_url"], res["duration"]


# ---------------------------------------------------------------------------
# Module Singleton and Top-Level Functions
# ---------------------------------------------------------------------------

default_client = VoiceStudioClient()


def synthesize_speech(
    text: str,
    voice_id: Optional[str] = None,
    force_tier: Optional[int] = None
) -> Dict[str, Any]:
    """Primary module entry point for speech synthesis.

    Returns:
        {
            "success": True,
            "audio_url": "data:audio/mp3;base64,...",
            "duration": float,
            "amplitude_envelope": list[float],
            "phonemes": list[dict]
        }
    """
    return default_client.synthesize(text, voice_id=voice_id, force_tier=force_tier)


def get_available_voices() -> List[Dict[str, Any]]:
    """Return catalog of available voices across tiers."""
    catalog: List[Dict[str, Any]] = [
        {"id": "ru-RU-SvetlanaNeural", "name": "Астра (Светлана)", "lang": "ru-RU", "tier": "tier2_edge_tts"},
        {"id": "ru-RU-DmitryNeural", "name": "Дмитрий", "lang": "ru-RU", "tier": "tier2_edge_tts"},
        {"id": "en-US-JennyNeural", "name": "Jenny (English)", "lang": "en-US", "tier": "tier2_edge_tts"},
    ]

    if pyttsx3:
        try:
            engine = pyttsx3.init()
            for v in engine.getProperty("voices") or []:
                catalog.append({
                    "id": v.id,
                    "name": v.name,
                    "lang": "ru-RU" if "irina" in v.name.lower() or "russian" in v.name.lower() else "en-US",
                    "tier": "tier3_pyttsx3"
                })
        except Exception:
            pass

    return catalog


if __name__ == "__main__":
    import sys
    test_phrase = sys.argv[1] if len(sys.argv) > 1 else "Привет, я Астра!"
    print(f"Synthesizing: {test_phrase!r}")
    result = synthesize_speech(test_phrase)
    print("Success:", result["success"])
    print("Tier Used:", result.get("tier_used"))
    print("Duration:", result["duration"], "s")
    print("Audio URL length:", len(result["audio_url"]))
    print("Envelope points:", len(result["amplitude_envelope"]))
    print("Phonemes count:", len(result["phonemes"]))
    if result["phonemes"]:
        print("Sample phoneme:", result["phonemes"][0])

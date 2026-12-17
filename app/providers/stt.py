"""Offline Russian STT for the mono s16le stream supplied by the core."""

import asyncio
import json
import logging
import os
from threading import Lock

from ._settings import cuda_has_room, resource_path


log = logging.getLogger(__name__)


class SpeechRecognizer:
    def __init__(self) -> None:
        self._backend = os.getenv("ASTRA_STT", "auto").lower()
        self._device = os.getenv("ASTRA_DEVICE", "auto").lower()
        self._lock = Lock()
        self._whisper = None
        self._vosk = None
        self._use_vosk = self._backend == "vosk"

    def release(self):
        with self._lock:
            self._whisper = self._vosk = None

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        if not isinstance(pcm, bytes) or len(pcm) % 2 or not 8000 <= sample_rate <= 96000:
            raise ValueError("Expected mono s16le PCM at 8–96 kHz")
        if not pcm:
            return ""
        return await asyncio.to_thread(self._recognize, pcm, sample_rate)

    def _recognize(self, pcm: bytes, sample_rate: int) -> str:
        if self._backend not in {"auto", "whisper", "vosk"}:
            raise ValueError("ASTRA_STT must be auto, whisper or vosk")
        with self._lock:
            if not self._use_vosk:
                try:
                    return self._recognize_whisper(pcm, sample_rate)
                except Exception as exc:
                    if self._backend == "whisper":
                        raise RuntimeError("Check ASTRA_WHISPER_MODEL and faster-whisper") from exc
                    log.info("Whisper unavailable (%s), switching to local Vosk", type(exc).__name__)
                    self._whisper = None
                    self._use_vosk = True
            return self._recognize_vosk(pcm, sample_rate)

    def _recognize_vosk(self, pcm: bytes, rate: int) -> str:
        from vosk import KaldiRecognizer, Model

        if self._vosk is None:
            path = resource_path("ASTRA_VOSK_MODEL", "vosk/vosk-model-small-ru-0.22")
            if not path.is_dir():
                raise FileNotFoundError("Set ASTRA_VOSK_MODEL to a local Vosk directory")
            self._vosk = Model(str(path))
        if rate < 16000:
            pcm = _resample(pcm, rate)
            rate = 16000
        if rate == 16000:
            from .speech_signal import SpeechSignal
            pcm = SpeechSignal().process(pcm)
        recognizer = KaldiRecognizer(self._vosk, rate)
        parts = []
        for offset in range(0, len(pcm), 8000):
            if recognizer.AcceptWaveform(pcm[offset:offset + 8000]):
                parts.append(json.loads(recognizer.Result()).get("text", ""))
        parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
        return " ".join(filter(None, parts)).strip()

    def _load_whisper(self):
        gpu_path = resource_path("ASTRA_WHISPER_MODEL", "models/faster-whisper-large-v3-turbo")
        cpu_path = resource_path("ASTRA_WHISPER_MODEL", "models/faster-whisper-small")
        cuda = self._device != "cpu" and gpu_path.is_dir() and cuda_has_room(3)
        path = gpu_path if cuda else cpu_path
        # Without a tokenizer faster-whisper can try the hub even for a local model.
        if not all((path / name).is_file() for name in ("tokenizer.json", "config.json", "model.bin")):
            raise FileNotFoundError("Missing local Whisper model or tokenizer")
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from faster_whisper import WhisperModel

        return WhisperModel(str(path), device="cuda" if cuda else "cpu",
                            compute_type="float16" if cuda else "int8", local_files_only=True)

    def _recognize_whisper(self, pcm: bytes, rate: int) -> str:
        if self._whisper is None:
            self._whisper = self._load_whisper()
        import numpy as np

        if rate != 16000:
            pcm = _resample(pcm, rate)
        from .speech_signal import SpeechSignal
        audio = np.frombuffer(SpeechSignal().process(pcm), dtype="<i2").astype(np.float32) / 32768.0
        segments, _ = self._whisper.transcribe(audio, language="ru", beam_size=3,
                                               condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments if s.text.strip())


def _resample(pcm: bytes, rate: int) -> bytes:
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2")
    if rate > 16000:
        # Suppress aliasing on higher-rate inputs. The core normally sends 16 kHz.
        cutoff = 15000 / rate
        kernel = np.sinc(np.arange(-32, 33) * cutoff) * np.hanning(65)
        samples = np.convolve(np.pad(samples, 32, mode="edge"), kernel / kernel.sum(), mode="valid")
    target = np.arange(0, len(samples), rate / 16000)
    result = np.interp(target, np.arange(len(samples)), samples)
    return result.clip(-32768, 32767).round().astype("<i2").tobytes()

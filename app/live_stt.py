"""Overlap Vosk decoding with WASAPI capture, one serial decoder per live input."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import time

from .providers._settings import resource_path


def _idle_timeout(default: int = 60) -> int:
    raw = os.environ.get("ASTRA_IDLE_SECONDS", "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def use_live_vosk():
    engine = os.getenv("ASTRA_STT", "auto").lower()
    if engine != "auto":
        return engine == "vosk"
    # Leave backend selection to the existing worker if Whisper is installed.
    return not any(resource_path("ASTRA_WHISPER_MODEL", "models/" + folder).is_dir()
                   for folder in ("faster-whisper-small", "faster-whisper-large-v3-turbo"))


class LiveVosk:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="AstraVosk")
        self.model = self.pending = None
        self.last = 0.0
        self.timeout = _idle_timeout()
        self._closed = False
        self._lock = threading.Lock()
        self._status = "idle"
        self._last_error = ""
        self.reset()

    def _set_status(self, state: str, error: str = "") -> None:
        with self._lock:
            self._status = state
            self._last_error = error

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "state": self._status,
                "ready": self.model is not None and not self._closed,
                "error": self._last_error,
            }

    def reset(self):
        self.state = {"parts": []}
        self.offset = 0

    def _decode(self, state, data, final):
        try:
            if "failed" in state:
                raise RuntimeError("Cannot reuse incomplete transcript")
            if "decoder" not in state:
                import vosk
                from .providers.speech_signal import SpeechSignal
                if hasattr(vosk, "SetLogLevel"):
                    vosk.SetLogLevel(-1)
                if self.model is None:
                    self._set_status("loading")
                    path = resource_path("ASTRA_VOSK_MODEL", "vosk/vosk-model-small-ru-0.22")
                    try:
                        self.model = vosk.Model(str(path))
                    except Exception as exc:
                        if not path.is_dir():
                            raise FileNotFoundError("Локальная модель Vosk не найдена.") from exc
                        raise
                state["decoder"] = vosk.KaldiRecognizer(self.model, 16000)
                state["signal"] = SpeechSignal()
            self._set_status("decoding")
            decoder = state["decoder"]
            if data and decoder.AcceptWaveform(state["signal"].process(data)):
                state["parts"].append(json.loads(decoder.Result()).get("text", ""))
            if final:
                state["parts"].append(json.loads(decoder.FinalResult()).get("text", ""))
                text = " ".join(filter(None, state["parts"])).strip()
                self._set_status("ready")
                return text
        except Exception as exc:
            state["failed"] = True
            self._set_status("error", type(exc).__name__)
            if final:
                raise

    def feed(self, speech, final=False):
        # At most one speculative write. Accumulate the rest in the bounded VAD
        # buffer and flush all outstanding bytes exactly once on the final frame.
        if self._closed:
            return None
        if not speech:
            if self.pending and self.pending.done() and time.monotonic() - self.last > self.timeout:
                self.model = self.pending = None
                self._set_status("idle")
            return None
        if not final and (len(speech) - self.offset < 4096 or self.pending and not self.pending.done()):
            return None
        self.last = time.monotonic()
        self._set_status("decoding")
        self.pending = self.pool.submit(self._decode, self.state, bytes(speech[self.offset:]), final)
        self.offset = len(speech)
        if final:
            self.reset()
            return self.pending
        return None

    def close(self):
        self._closed = True
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.model = self.pending = None
        self._set_status("closed")
        self.reset()


class NativeSpeech:
    """Speculate on ordered VAD chunks. Only the final event can yield a transcript."""

    def __init__(self):
        self.live = LiveVosk()
        self.prefix = bytearray()

    def reset(self):
        self.prefix.clear()
        self.live.reset()

    def feed(self, offset, pcm):
        if not pcm:
            self.live.feed(b"")  # release the model on the normal idle timeout
            return
        if (offset != len(self.prefix) or len(pcm) % 1024 or
                len(self.prefix) + len(pcm) > 20 * 16000 * 2 + 1024):
            self.reset()
            return
        self.prefix.extend(pcm)
        self.live.feed(self.prefix)

    def finish(self, pcm):
        if not self.prefix or not pcm.startswith(self.prefix):
            self.reset()
            return None  # normal buffered recognition handles incomplete or mismatched data
        self.prefix.clear()
        return self.live.feed(pcm, final=True)

    def close(self):
        self.prefix.clear()
        self.live.close()

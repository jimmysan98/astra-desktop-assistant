"""Lazy streaming providers. No network, database, audio or model work on import."""

from ..contracts import LLMRouter, MemoryStore, STTProvider, TTSProvider
from .llm import StreamingLLM
from .memory import SQLiteMemory
from .stt import SpeechRecognizer
from .tts import SpeechSynthesizer


def build_providers() -> tuple[STTProvider, TTSProvider, LLMRouter, MemoryStore]:
    return SpeechRecognizer(), SpeechSynthesizer(), StreamingLLM(), SQLiteMemory()

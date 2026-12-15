"""Astra stream v1. Provider construction must be lazy and side-effect free."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, AsyncIterator, Protocol


@dataclass(frozen=True)
class PcmChunk:
    pcm: bytes
    sample_rate: int

    def __post_init__(self) -> None:
        if not isinstance(self.pcm, bytes) or not self.pcm or len(self.pcm) % 2:
            raise ValueError("Expected non-empty signed 16-bit mono PCM")
        if not 8000 <= self.sample_rate <= 96000:
            raise ValueError("Unsupported PCM sample rate")


class STTProvider(Protocol):
    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str: ...


class TTSProvider(Protocol):
    def synthesize_stream(self, text: str, emotion: str, voice: str) -> AsyncIterator[PcmChunk]: ...


class LLMRouter(Protocol):
    def stream(self, text: str, mode: str, context: list[str]) -> AsyncIterator[str]: ...


class MemoryStore(Protocol):
    async def search(self, query: str, scope: str, limit: int = 5) -> list[str]: ...
    async def add(self, text: str, scope: str) -> None: ...


class MCPManager(Protocol):
    async def list_tools(self, server: str) -> list[dict[str, Any]]: ...
    async def call_tool(self, server: str, name: str, arguments: dict[str, Any],
                        *, timeout_s: float = 15.0) -> dict[str, Any]: ...
    async def aclose(self) -> None: ...

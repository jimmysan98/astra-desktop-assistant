"""ElevenLabs Flash v2.5 WebSocket streaming TTS provider (PCM 24 kHz s16le mono).

Protocol reference: ElevenLabs Text-to-Speech WebSocket ``stream-input`` API:
  wss://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream-input
    ?model_id=eleven_flash_v2_5&output_format=pcm_24000&language_code=ru

Design invariants:
- Lazy, side-effect-free construction (no network/threads/logging in __init__).
- API key is passed exclusively via constructor and transmitted only in the
  ``xi-api-key`` handshake header (never in URL, logs, repr, or exception text).
- ``voice_id`` is taken strictly from the constructor; incoming ``voice``
  argument on ``synthesize_stream`` (which may carry Silero/Edge speaker names)
  is never forwarded as an ElevenLabs voice ID.
- Raw PCM s16le 24 kHz mono streaming (no MP3 decoding, no temporary files).
- Cancellation immediately closes the WebSocket without waiting for network
  timeouts. No retries are ever attempted after the first PCM chunk is yielded.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator, Iterator
import json
import logging
import math
import re
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from ..contracts import PcmChunk
from ._settings import allow_cloud
from .russian import normalize_russian


log = logging.getLogger(__name__)

# Dedicated non-propagating logger for websockets client so DEBUG mode
# (e.g. `app/main.py --debug`) can never dump `xi-api-key` headers or raw audio frames.
_WS_CLIENT_LOGGER = logging.getLogger(f"{__name__}.ws_transport")
_WS_CLIENT_LOGGER.propagate = False
_WS_CLIENT_LOGGER.setLevel(logging.CRITICAL + 1)
if not _WS_CLIENT_LOGGER.handlers:
    _WS_CLIENT_LOGGER.addHandler(logging.NullHandler())

SAMPLE_RATE_HZ = 24000
BYTES_PER_SAMPLE = 2
MAX_WRITE_PCM_BYTES = SAMPLE_RATE_HZ * BYTES_PER_SAMPLE  # 1 second max per CONTRACTS.md
DEFAULT_EMIT_CHUNK_BYTES = 2 * (SAMPLE_RATE_HZ // 25)  # 40 ms = 1920 bytes mono s16le

DEFAULT_BASE_URL = "wss://api.elevenlabs.io"
DEFAULT_MODEL_ID = "eleven_flash_v2_5"
DEFAULT_LANGUAGE_CODE = "ru"
DEFAULT_OUTPUT_FORMAT = "pcm_24000"

_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SILERO_SPEAKERS = frozenset({"aidar", "baya", "kseniya", "xenia", "eugene"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# Emotion -> ElevenLabs Flash v2.5 voice_settings (all parameters within API bounds)
_EMOTION_VOICE_SETTINGS: dict[str, dict[str, Any]] = {
    "neutral": {
        "stability": 0.50,
        "similarity_boost": 0.78,
        "style": 0.0,
        "use_speaker_boost": True,
        "speed": 1.0,
    },
    "happy": {
        "stability": 0.40,
        "similarity_boost": 0.78,
        "style": 0.25,
        "use_speaker_boost": True,
        "speed": 1.05,
    },
    "sad": {
        "stability": 0.65,
        "similarity_boost": 0.80,
        "style": 0.10,
        "use_speaker_boost": True,
        "speed": 0.92,
    },
    "angry": {
        "stability": 0.35,
        "similarity_boost": 0.80,
        "style": 0.30,
        "use_speaker_boost": True,
        "speed": 1.06,
    },
    "surprised": {
        "stability": 0.38,
        "similarity_boost": 0.78,
        "style": 0.25,
        "use_speaker_boost": True,
        "speed": 1.08,
    },
}

_AUTH_ERROR_MARKERS = (
    "unauthorized",
    "invalid_api_key",
    "invalid api key",
    "authentication",
    "forbidden",
    "missing_permissions",
    "quota_exceeded",
)


class ElevenLabsError(RuntimeError):
    """Base error for ElevenLabs WebSocket streaming failures."""


class ElevenLabsAuthError(ElevenLabsError):
    """Authentication or authorization failure (HTTP 401/403 or auth error frame)."""


class ElevenLabsProtocolError(ElevenLabsError):
    """Malformed, unexpected, or out-of-spec WebSocket frame or PCM payload."""


class ElevenLabsConnectionError(ElevenLabsError):
    """Transport failure or unexpected WebSocket closure before EOS/isFinal."""


class ElevenLabsTimeoutError(ElevenLabsError, TimeoutError):
    """Timeout during connect, first-audio wait, receive, or total synthesis."""


def _validate_positive_timeout(name: str, value: float) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return fval


def _validate_positive_int(name: str, value: int, *, minimum: int = 1) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _validate_ws_base_url(base_url: str) -> tuple[str, bool]:
    """Validate base WebSocket URL and return (normalized_base, is_loopback)."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("base_url must be a non-empty WebSocket URL")
    parsed = urlsplit(base_url.strip())
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid WebSocket base_url")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain query or fragment")
    is_loopback = parsed.hostname in _LOOPBACK_HOSTS
    if is_loopback:
        if parsed.scheme not in {"ws", "wss"}:
            raise ValueError("Loopback base_url must use ws:// or wss://")
    else:
        if parsed.scheme != "wss":
            raise ValueError("External ElevenLabs endpoint requires wss://")
    return base_url.strip().rstrip("/"), is_loopback


def _split_text_chunks(text: str, max_chunk_chars: int = 360) -> Iterator[str]:
    """Split text into bounded chunks suitable for incremental stream-input."""
    for sentence in re.split(r"(?<=[.!?;])\s+", text):
        part = sentence.strip()
        while len(part) > max_chunk_chars:
            cut = part.rfind(" ", 0, max_chunk_chars + 1)
            cut = cut if cut > 0 else max_chunk_chars
            yield part[:cut].strip()
            part = part[cut:].lstrip()
        if part:
            yield part


def _slice_pcm(pcm: bytes, chunk_bytes: int) -> Iterator[PcmChunk]:
    """Slice raw mono s16le 24 kHz PCM into contract-compliant PcmChunk objects."""
    step = min(chunk_bytes, MAX_WRITE_PCM_BYTES)
    step -= step % BYTES_PER_SAMPLE
    if step < BYTES_PER_SAMPLE:
        step = BYTES_PER_SAMPLE
    for offset in range(0, len(pcm), step):
        piece = pcm[offset:offset + step]
        if piece:
            yield PcmChunk(piece, SAMPLE_RATE_HZ)


def _is_auth_failure(code: Any, error_type: Any, message: Any) -> bool:
    if code in (401, 403):
        return True
    combined = f"{error_type or ''} {message or ''}".lower()
    if any(marker in combined for marker in _AUTH_ERROR_MARKERS):
        return True
    return False


def _extract_close_info(exc: Any) -> tuple[int | None, str]:
    """Read WebSocket close code and reason without websockets>=13.1 deprecation warnings."""
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is not None:
        return getattr(rcvd, "code", None), getattr(rcvd, "reason", "") or ""
    sent = getattr(exc, "sent", None)
    if sent is not None:
        return getattr(sent, "code", None), getattr(sent, "reason", "") or ""
    return None, ""


def _sanitize_error_detail(detail: str, api_key: str) -> str:
    """Ensure API key can never appear in logs or raised exception messages."""
    cleaned = detail
    if api_key and api_key in cleaned:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    return cleaned[:240]


class ElevenLabsWSProvider:
    """Streaming TTS provider backed by ElevenLabs Flash v2.5 WebSocket API.

    Conforms to ``app.contracts.TTSProvider``.
    """

    def __init__(
        self,
        api_key: str,
        voice_id: str,
        *,
        model_id: str = DEFAULT_MODEL_ID,
        language_code: str = DEFAULT_LANGUAGE_CODE,
        base_url: str = DEFAULT_BASE_URL,
        inactivity_timeout_s: int = 20,
        connect_timeout_s: float = 5.0,
        first_audio_timeout_s: float = 10.0,
        chunk_timeout_s: float = 10.0,
        total_timeout_s: float = 60.0,
        close_timeout_s: float = 1.0,
        max_text_chars: int = 4096,
        max_frame_bytes: int = 2 * 1024 * 1024,
        max_total_pcm_bytes: int = SAMPLE_RATE_HZ * BYTES_PER_SAMPLE * 120,
        max_frames: int = 4000,
        emit_chunk_bytes: int = DEFAULT_EMIT_CHUNK_BYTES,
        normalize_text: bool = True,
        require_cloud_opt_in: bool = True,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key must be a non-empty string provided by caller config")
        if any(ch in api_key for ch in ("\r", "\n", "\x00")):
            raise ValueError("api_key contains invalid control characters")
        if not isinstance(voice_id, str) or not _VOICE_ID_RE.fullmatch(voice_id):
            raise ValueError("voice_id must be a valid ElevenLabs voice identifier [A-Za-z0-9_-]{1,128}")
        if voice_id.lower() in _SILERO_SPEAKERS or voice_id.endswith("Neural"):
            raise ValueError("voice_id must be an ElevenLabs voice ID, not a Silero/Edge speaker name")
        if not isinstance(model_id, str) or not _VOICE_ID_RE.fullmatch(model_id):
            raise ValueError("model_id must be a valid model identifier")
        if not isinstance(language_code, str) or not re.fullmatch(r"[a-z]{2}(?:-[A-Za-z]{2,4})?", language_code):
            raise ValueError("language_code must be a valid ISO language code (e.g. 'ru')")

        normalized_base, is_loopback = _validate_ws_base_url(base_url)
        if not (5 <= _validate_positive_int("inactivity_timeout_s", inactivity_timeout_s, minimum=5) <= 180):
            raise ValueError("inactivity_timeout_s must be in 5..180")

        self._api_key = api_key.strip()
        self._voice_id = voice_id
        self._model_id = model_id
        self._language_code = language_code
        self._base_url = normalized_base
        self._is_loopback = is_loopback
        self._inactivity_timeout_s = inactivity_timeout_s
        self._connect_timeout_s = _validate_positive_timeout("connect_timeout_s", connect_timeout_s)
        self._first_audio_timeout_s = _validate_positive_timeout("first_audio_timeout_s", first_audio_timeout_s)
        self._chunk_timeout_s = _validate_positive_timeout("chunk_timeout_s", chunk_timeout_s)
        self._total_timeout_s = _validate_positive_timeout("total_timeout_s", total_timeout_s)
        self._close_timeout_s = _validate_positive_timeout("close_timeout_s", close_timeout_s)
        self._max_text_chars = _validate_positive_int("max_text_chars", max_text_chars)
        self._max_frame_bytes = _validate_positive_int("max_frame_bytes", max_frame_bytes, minimum=1024)
        self._max_total_pcm_bytes = _validate_positive_int(
            "max_total_pcm_bytes", max_total_pcm_bytes, minimum=BYTES_PER_SAMPLE
        )
        self._max_frames = _validate_positive_int("max_frames", max_frames)
        emit_bytes = _validate_positive_int("emit_chunk_bytes", emit_chunk_bytes, minimum=BYTES_PER_SAMPLE)
        if emit_bytes % BYTES_PER_SAMPLE != 0 or emit_bytes > MAX_WRITE_PCM_BYTES:
            raise ValueError(
                f"emit_chunk_bytes must be an even integer in {BYTES_PER_SAMPLE}..{MAX_WRITE_PCM_BYTES}"
            )
        self._emit_chunk_bytes = emit_bytes
        self._normalize_text = bool(normalize_text)
        self._require_cloud_opt_in = bool(require_cloud_opt_in)

    def __repr__(self) -> str:
        return (
            f"ElevenLabsWSProvider(voice_id={self._voice_id!r}, "
            f"model_id={self._model_id!r}, language_code={self._language_code!r}, "
            f"base_url={self._base_url!r}, api_key='***')"
        )

    @property
    def voice_id(self) -> str:
        return self._voice_id

    @property
    def model_id(self) -> str:
        return self._model_id

    def _build_ws_url(self) -> str:
        query = urlencode({
            "model_id": self._model_id,
            "output_format": DEFAULT_OUTPUT_FORMAT,
            "language_code": self._language_code,
            "inactivity_timeout": str(self._inactivity_timeout_s),
            "sync_alignment": "false",
        })
        return f"{self._base_url}/v1/text-to-speech/{self._voice_id}/stream-input?{query}"

    async def _close_ws_bounded(self, ws: Any) -> None:
        """Close WebSocket within a short bounded deadline; abort transport if stuck."""
        if ws is None:
            return
        try:
            await asyncio.wait_for(ws.close(), timeout=self._close_timeout_s)
        except BaseException:
            transport = getattr(ws, "transport", None)
            if transport is not None:
                try:
                    transport.abort()
                except Exception:
                    pass

    async def synthesize_stream(
        self,
        text: str,
        emotion: str = "neutral",
        voice: str = "",
    ) -> AsyncIterator[PcmChunk]:
        """Stream 24 kHz mono s16le PCM chunks from ElevenLabs Flash v2.5 WS.

        Note: ``voice`` is accepted for ``TTSProvider`` protocol compatibility
        and intentionally ignored; ``self._voice_id`` from the constructor is
        always used so Silero/Edge speaker names are never sent as voice IDs.
        """
        _ = voice  # Explicitly ignored per contract: voice_id comes from constructor.
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        cleaned = text.strip()
        if not cleaned:
            return
        if len(cleaned) > self._max_text_chars:
            raise ValueError(f"text exceeds max_text_chars ({self._max_text_chars})")

        if not self._is_loopback and self._require_cloud_opt_in and not allow_cloud():
            raise ElevenLabsError("ElevenLabs cloud TTS requires ASTRA_ALLOW_CLOUD=1")

        prepared = normalize_russian(cleaned, silero=False) if self._normalize_text else cleaned
        prepared = prepared.strip()
        if not prepared:
            return

        voice_settings = dict(_EMOTION_VOICE_SETTINGS.get(emotion, _EMOTION_VOICE_SETTINGS["neutral"]))
        url = self._build_ws_url()

        from websockets.asyncio.client import connect

        class ws_connect(connect):
            def process_redirect(self, exc):
                # Authentication headers must never follow a server-supplied URL.
                return exc

        from websockets.exceptions import (
            ConnectionClosed,
            ConnectionClosedError,
            ConnectionClosedOK,
            InvalidStatus,
            PayloadTooBig,
            WebSocketException,
        )

        deadline = time.monotonic() + self._total_timeout_s
        ws: Any = None
        sender_task: asyncio.Task[None] | None = None
        emitted_pcm_bytes = 0
        pending_odd_byte = b""

        def _remaining(cap: float) -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                raise ElevenLabsTimeoutError("ElevenLabs synthesis exceeded total_timeout_s")
            return min(cap, left)

        try:
            try:
                ws = await asyncio.wait_for(
                    ws_connect(
                        url,
                        additional_headers={"xi-api-key": self._api_key},
                        open_timeout=self._connect_timeout_s,
                        close_timeout=self._close_timeout_s,
                        max_size=self._max_frame_bytes,
                        proxy=None,
                        logger=_WS_CLIENT_LOGGER,
                    ),
                    timeout=_remaining(self._connect_timeout_s),
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError as exc:
                raise ElevenLabsTimeoutError("Timed out connecting to ElevenLabs WebSocket") from exc
            except InvalidStatus as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403):
                    raise ElevenLabsAuthError(
                        f"ElevenLabs WebSocket authentication failed (HTTP {status})"
                    ) from None
                raise ElevenLabsConnectionError(
                    f"ElevenLabs WebSocket handshake rejected (HTTP {status})"
                ) from None
            except (WebSocketException, OSError) as exc:
                raise ElevenLabsConnectionError(
                    f"Failed to connect to ElevenLabs WebSocket: "
                    f"{_sanitize_error_detail(str(exc), self._api_key)}"
                ) from None

            async def _send_sequence() -> None:
                bos_payload = {
                    "text": " ",
                    "voice_settings": voice_settings,
                    "generation_config": {"chunk_length_schedule": [50, 120, 160, 250]},
                }
                await ws.send(json.dumps(bos_payload, ensure_ascii=False))

                chunks = list(_split_text_chunks(prepared))
                last_idx = len(chunks) - 1
                for idx, part in enumerate(chunks):
                    frame: dict[str, Any] = {
                        "text": f"{part} ",
                        "try_trigger_generation": True,
                    }
                    if idx == last_idx:
                        frame["flush"] = True
                    await ws.send(json.dumps(frame, ensure_ascii=False))

                # Official ElevenLabs stream-input EOS signal.
                await ws.send(json.dumps({"text": ""}))

            sender_task = asyncio.create_task(_send_sequence(), name="elevenlabs_ws_sender")

            frame_count = 0
            received_final = False

            while True:
                if frame_count >= self._max_frames:
                    raise ElevenLabsProtocolError(
                        f"ElevenLabs stream exceeded max_frames ({self._max_frames}) without isFinal"
                    )

                wait_cap = self._first_audio_timeout_s if emitted_pcm_bytes == 0 else self._chunk_timeout_s
                recv_timeout = _remaining(wait_cap)

                try:
                    raw_frame = await asyncio.wait_for(ws.recv(), timeout=recv_timeout)
                except asyncio.CancelledError:
                    raise
                except TimeoutError as exc:
                    stage = "first PCM chunk" if emitted_pcm_bytes == 0 else "next audio frame"
                    raise ElevenLabsTimeoutError(f"Timed out waiting for ElevenLabs {stage}") from exc
                except PayloadTooBig as exc:
                    raise ElevenLabsProtocolError("ElevenLabs frame exceeded max_frame_bytes") from exc
                except ConnectionClosedOK as exc:
                    # Clean close without isFinal is treated as premature termination unless
                    # isFinal was already observed (loop breaks immediately on isFinal).
                    code, raw_reason = _extract_close_info(exc)
                    reason = _sanitize_error_detail(raw_reason, self._api_key)
                    if _is_auth_failure(code, None, reason):
                        raise ElevenLabsAuthError(
                            f"ElevenLabs authentication closed connection (code {code})"
                        ) from None
                    raise ElevenLabsConnectionError(
                        f"ElevenLabs WebSocket closed before isFinal (code {code})"
                    ) from None
                except ConnectionClosedError as exc:
                    code, raw_reason = _extract_close_info(exc)
                    reason = _sanitize_error_detail(raw_reason, self._api_key)
                    if _is_auth_failure(code, None, reason) or (code == 1008 and not reason):
                        raise ElevenLabsAuthError(
                            f"ElevenLabs WebSocket rejected/unauthorized (code {code})"
                        ) from None
                    raise ElevenLabsConnectionError(
                        f"ElevenLabs WebSocket disconnected unexpectedly (code {code})"
                    ) from None
                except ConnectionClosed as exc:
                    code, _ = _extract_close_info(exc)
                    raise ElevenLabsConnectionError(
                        f"ElevenLabs WebSocket closed unexpectedly (code {code})"
                    ) from None
                except (WebSocketException, OSError) as exc:
                    raise ElevenLabsConnectionError(
                        f"ElevenLabs WebSocket receive error: "
                        f"{_sanitize_error_detail(str(exc), self._api_key)}"
                    ) from None

                frame_count += 1

                if not isinstance(raw_frame, str):
                    raise ElevenLabsProtocolError(
                        "Expected JSON text frame from ElevenLabs WebSocket, got binary frame"
                    )
                if len(raw_frame.encode("utf-8")) > self._max_frame_bytes:
                    raise ElevenLabsProtocolError("ElevenLabs JSON frame exceeded max_frame_bytes")

                try:
                    payload = json.loads(raw_frame)
                except json.JSONDecodeError as exc:
                    raise ElevenLabsProtocolError("Invalid JSON frame from ElevenLabs WebSocket") from exc

                if not isinstance(payload, dict):
                    raise ElevenLabsProtocolError("Expected JSON object frame from ElevenLabs WebSocket")

                # Surface protocol/auth error payloads before reading audio.
                err_val = payload.get("error")
                detail_val = payload.get("detail")
                if err_val is not None or detail_val is not None:
                    err_code = payload.get("code")
                    err_msg = payload.get("message")
                    if isinstance(detail_val, dict):
                        err_code = err_code or detail_val.get("status") or detail_val.get("code")
                        err_msg = err_msg or detail_val.get("message")
                        err_val = err_val or detail_val.get("type")
                    safe_msg = _sanitize_error_detail(
                        f"{err_val or ''} {err_msg or detail_val or ''}".strip(),
                        self._api_key,
                    )
                    if _is_auth_failure(err_code, err_val, err_msg or detail_val):
                        raise ElevenLabsAuthError(
                            f"ElevenLabs authentication error (code={err_code}): {safe_msg}"
                        )
                    raise ElevenLabsProtocolError(
                        f"ElevenLabs stream error (code={err_code}): {safe_msg}"
                    )

                audio_b64 = payload.get("audio")
                if audio_b64 is not None and audio_b64 != "":
                    if not isinstance(audio_b64, str):
                        raise ElevenLabsProtocolError("Expected base64 string in ElevenLabs 'audio' field")
                    try:
                        decoded = base64.b64decode(audio_b64, validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise ElevenLabsProtocolError("Invalid base64 audio payload from ElevenLabs") from exc

                    if decoded:
                        combined = pending_odd_byte + decoded
                        if len(combined) % BYTES_PER_SAMPLE:
                            pending_odd_byte = combined[-1:]
                            combined = combined[:-1]
                        else:
                            pending_odd_byte = b""

                        if combined:
                            if emitted_pcm_bytes + len(combined) > self._max_total_pcm_bytes:
                                raise ElevenLabsProtocolError(
                                    f"ElevenLabs PCM stream exceeded max_total_pcm_bytes ({self._max_total_pcm_bytes})"
                                )
                            for chunk in _slice_pcm(combined, self._emit_chunk_bytes):
                                emitted_pcm_bytes += len(chunk.pcm)
                                yield chunk

                is_final = payload.get("isFinal")
                if is_final is None and "is_final" in payload:
                    is_final = payload.get("is_final")
                if is_final is not None and not isinstance(is_final, bool):
                    raise ElevenLabsProtocolError("Invalid 'isFinal' flag type in ElevenLabs frame")
                if is_final is True:
                    received_final = True
                    break

            # Ensure sender finished cleanly without swallowing send errors.
            if sender_task is not None:
                try:
                    await asyncio.wait_for(sender_task, timeout=_remaining(self._close_timeout_s))
                except asyncio.CancelledError:
                    raise
                except TimeoutError as exc:
                    raise ElevenLabsTimeoutError("Timed out finishing ElevenLabs WS send sequence") from exc
                except (WebSocketException, OSError) as exc:
                    raise ElevenLabsConnectionError(
                        f"ElevenLabs send failed: {_sanitize_error_detail(str(exc), self._api_key)}"
                    ) from None

            if pending_odd_byte:
                raise ElevenLabsProtocolError("ElevenLabs PCM stream ended with an odd trailing byte")
            if not received_final or emitted_pcm_bytes == 0:
                raise ElevenLabsProtocolError("ElevenLabs stream completed without yielding PCM audio")
        finally:
            if sender_task is not None:
                if not sender_task.done():
                    sender_task.cancel()
                    try:
                        await asyncio.wait_for(
                            asyncio.gather(sender_task, return_exceptions=True),
                            timeout=self._close_timeout_s,
                        )
                    except BaseException:
                        pass
                elif not sender_task.cancelled():
                    # Retrieve any unhandled exception so asyncio does not emit warnings.
                    _ = sender_task.exception()
            if ws is not None:
                await self._close_ws_bounded(ws)

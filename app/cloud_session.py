"""Cancellable single-turn cloud LLM session manager.

Owns turn serialization, generation-safe cancellation, HTTP stream teardown,
separate first-delta vs inter-delta timeouts, bounded secret-free turn stats,
and strict thread isolation. Designed to wrap ``cloud_ai.stream`` cleanly
without background polling loops or duplicate conversation history.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
import inspect
import json
import logging
import math
import os
import re
from time import perf_counter
from typing import Any

from . import cloud_ai
from .cloud_ai import CloudAIError

log = logging.getLogger("astra.cloud_session")

PROVIDERS: tuple[str, ...] = (
    "openai",
    "deepseek",
    "openrouter",
    "xai",
    "anthropic",
    "qwen",
    "gemini",
)
_PROVIDERS_SET = frozenset(PROVIDERS)

_MAX_TURN_ID_CHARS = 256
_MAX_MESSAGES = 128
_MAX_MESSAGE_BYTES = 192 * 1024
_DEFAULT_MAX_STATS = 64

_KEY_RE = re.compile(r"[!-~]{1,2048}")
_MODEL_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,199}")
_GEMINI_MODEL_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_SAFE_CODE_RE = re.compile(r"[a-z0-9_]{1,32}")

_ITEM = object()
_DONE = object()
_ERROR = object()
_CANCELLED = object()


class CloudSessionError(CloudAIError):
    """Secret-free session error carrying only a stable error code and optional HTTP status."""


def _validate_timeout(name: str, value: float | None, *, allow_none: bool = False) -> float | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive finite number")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return fval


def _validate_id(name: str, value: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > _MAX_TURN_ID_CHARS
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        raise CloudSessionError(name)
    return value


def _is_offline() -> bool:
    return os.getenv("ASTRA_OFFLINE", "").strip().lower() in {"1", "true", "on", "yes"}


def _validate_model(provider: str, model: str) -> str:
    if not isinstance(model, str):
        raise CloudSessionError("model")
    if provider == "gemini":
        trimmed = model.removeprefix("models/")
        if not _GEMINI_MODEL_RE.fullmatch(trimmed):
            raise CloudSessionError("model")
        return model
    if not _MODEL_RE.fullmatch(model):
        raise CloudSessionError("model")
    return model


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise CloudSessionError("key")
    return key


def _sanitize_messages(messages: list[dict]) -> list[dict]:
    if not isinstance(messages, list) or not 1 <= len(messages) <= _MAX_MESSAGES:
        raise CloudSessionError("messages")
    cleaned: list[dict] = []
    total_bytes = 0
    has_user = False
    for item in messages:
        if not isinstance(item, dict):
            raise CloudSessionError("messages")
        role = item.get("role")
        content = item.get("content")
        if role not in ("system", "user", "assistant") or not isinstance(content, str):
            raise CloudSessionError("messages")
        if not content.strip():
            raise CloudSessionError("messages")
        try:
            encoded_len = len(content.encode("utf-8"))
        except UnicodeError:
            raise CloudSessionError("encoding") from None
        total_bytes += encoded_len
        if total_bytes > _MAX_MESSAGE_BYTES:
            raise CloudSessionError("too_large")
        if role == "user":
            has_user = True
        cleaned.append({"role": role, "content": content})
        if "images" in item:
            if item is not messages[-1]:
                raise CloudSessionError("messages")
            cleaned[-1]["images"] = cloud_ai._images(item)
    if not has_user:
        raise CloudSessionError("messages")
    return cleaned


def _sanitize_error(exc: Exception) -> CloudAIError:
    """Convert any upstream exception into a safe CloudAIError with zero secrets or URLs."""
    if isinstance(exc, CloudAIError):
        raw_code = exc.code if isinstance(exc.code, str) else ""
        code = raw_code if _SAFE_CODE_RE.fullmatch(raw_code) else "error"
        status = exc.status if type(exc.status) is int and 100 <= exc.status <= 599 else None
        return CloudAIError(code, status)
    if isinstance(exc, TimeoutError):
        return CloudSessionError("timeout")
    if isinstance(exc, OSError) or type(exc).__module__.startswith("aiohttp"):
        return CloudSessionError("connection")
    return CloudSessionError("stream_error")


def _ms_since(started: float) -> float:
    return max(0.0, round((perf_counter() - started) * 1000, 3))


@dataclass(slots=True)
class _PendingTurn:
    turn_id: str
    generation: int
    started_at: float
    cancelled: bool = False
    cancel_started_at: float | None = None


@dataclass(slots=True)
class _Turn:
    turn_id: str
    thread_id: str
    provider: str
    generation: int
    started_at: float
    stats_entry: dict[str, Any]
    queue: asyncio.Queue[tuple[object, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    cancelled: bool = False
    cancel_started_at: float | None = None
    pump_task: asyncio.Task[None] | None = None
    close_task: asyncio.Task[None] | None = None
    finalized: bool = False


class CloudSession:
    """Single-flight streaming coordinator for cloud LLM responses.

    Guarantees at most one active cloud HTTP stream at a time:
    starting a new turn cancels any previous turn and waits until its HTTP
    stream is closed before initiating the next request.
    """

    def __init__(
        self,
        stream_fn: Callable[..., Any] = cloud_ai.stream,
        *,
        first_delta_timeout_s: float = 15.0,
        delta_timeout_s: float = 15.0,
        total_timeout_s: float | None = 180.0,
        max_stats: int = _DEFAULT_MAX_STATS,
    ) -> None:
        if not callable(stream_fn):
            raise ValueError("stream_fn must be callable")
        if isinstance(max_stats, bool) or not isinstance(max_stats, int) or max_stats < 1:
            raise ValueError("max_stats must be a positive integer")
        self._stream_fn = stream_fn
        self._first_delta_timeout_s = float(_validate_timeout("first_delta_timeout_s", first_delta_timeout_s))
        self._delta_timeout_s = float(_validate_timeout("delta_timeout_s", delta_timeout_s))
        self._total_timeout_s = _validate_timeout("total_timeout_s", total_timeout_s, allow_none=True)
        self._max_stats = max_stats

        self._generation = 0
        self._active: _Turn | None = None
        self._pending: dict[int, _PendingTurn] = {}
        self._closing_tasks: set[asyncio.Task[None]] = set()
        self._stats: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._closed = False

        self._transition_lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    @property
    def active_turn_id(self) -> str | None:
        return self._active.turn_id if self._active is not None else None

    @property
    def active_thread_id(self) -> str | None:
        return self._active.thread_id if self._active is not None else None

    def _get_transition_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._transition_lock is None or self._lock_loop is not loop:
            if self._active is not None or self._closing_tasks:
                raise CloudSessionError("wrong_loop")
            self._transition_lock = asyncio.Lock()
            self._lock_loop = loop
        return self._transition_lock

    def _init_stats(self, turn_id: str, *, status: str = "starting") -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ttft_ms": None,
            "elapsed_ms": None,
            "chunks": 0,
            "status": status,
            "cancel_ms": None,
        }
        self._stats[turn_id] = entry
        self._stats.move_to_end(turn_id)
        while len(self._stats) > self._max_stats:
            self._stats.popitem(last=False)
        return entry

    def _finalize_turn(
        self,
        turn: _Turn,
        *,
        status: str,
        code: str | None = None,
        http_status: int | None = None,
        cancel_ms: float | None = None,
    ) -> None:
        if turn.finalized:
            return
        turn.finalized = True
        entry = turn.stats_entry
        entry["status"] = status
        entry["elapsed_ms"] = _ms_since(turn.started_at)
        if cancel_ms is not None:
            entry["cancel_ms"] = cancel_ms
        self._log_turn(
            turn_id=turn.turn_id,
            provider=turn.provider,
            entry=entry,
            code=code,
            http_status=http_status,
        )

    def _log_turn(
        self,
        *,
        turn_id: str,
        provider: str,
        entry: dict[str, Any],
        code: str | None = None,
        http_status: int | None = None,
    ) -> None:
        payload = {
            "turn_id": turn_id,
            "provider": provider if provider in _PROVIDERS_SET or provider == "none" else "invalid",
            "status": entry["status"],
            "code": code,
            "http_status": http_status,
            "ttft_ms": entry["ttft_ms"],
            "elapsed_ms": entry["elapsed_ms"],
            "chunks": entry["chunks"],
            "cancel_ms": entry["cancel_ms"],
        }
        log.info("cloud_turn %s", json.dumps(payload, separators=(",", ":")))

    async def _close_turn_impl(
        self,
        turn: _Turn,
        status: str,
        record_cancel: bool,
        code: str | None = None,
    ) -> None:
        cancel_t0 = turn.cancel_started_at or perf_counter()
        turn.cancelled = True
        if turn.pump_task is not None and not turn.pump_task.done():
            turn.pump_task.cancel()
        if turn.pump_task is not None:
            await asyncio.gather(turn.pump_task, return_exceptions=True)

        # Drain any unconsumed buffered delta so the consumer immediately observes cancellation.
        while not turn.queue.empty():
            try:
                turn.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            turn.queue.put_nowait((_CANCELLED, None))
        except asyncio.QueueFull:
            pass

        if self._active is turn:
            self._active = None
        if not turn.finalized:
            cancel_ms = _ms_since(cancel_t0) if record_cancel else None
            self._finalize_turn(turn, status=status, code=code, cancel_ms=cancel_ms)

    async def _close_turn(
        self,
        turn: _Turn,
        *,
        status: str = "cancelled",
        record_cancel: bool = True,
        code: str | None = None,
    ) -> None:
        if turn.close_task is None:
            if turn.cancel_started_at is None:
                turn.cancel_started_at = perf_counter()
            turn.cancelled = True
            task = asyncio.create_task(
                self._close_turn_impl(turn, status, record_cancel, code),
                name=f"cloud_session_close:{turn.generation}",
            )
            turn.close_task = task
            self._closing_tasks.add(task)
            task.add_done_callback(self._closing_tasks.discard)
        await asyncio.shield(turn.close_task)

    async def _ensure_turn_settled(self, turn: _Turn) -> None:
        if turn.close_task is not None:
            await asyncio.shield(turn.close_task)
        elif turn.pump_task is not None and not turn.pump_task.done():
            await asyncio.gather(turn.pump_task, return_exceptions=True)

    async def _await_closing_tasks(self) -> None:
        while self._closing_tasks:
            tasks = list(self._closing_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _pump(
        self,
        turn: _Turn,
        provider: str,
        model: str,
        key: str,
        clean_messages: list[dict],
        pc_mode: bool = False,
        chat_images: bool = False,
    ) -> None:
        raw_stream: Any = None
        loop = asyncio.get_running_loop()
        total_deadline = None if self._total_timeout_s is None else (loop.time() + self._total_timeout_s)
        got_first_delta = False
        phase_deadline = loop.time() + self._first_delta_timeout_s

        try:
            if turn.cancelled:
                return
            if _is_offline():
                raise CloudSessionError("offline")
            options = {"pc_mode": True} if pc_mode else {}
            if chat_images:
                options["chat_images"] = True
            candidate = self._stream_fn(provider, model, key, clean_messages, **options)
            if inspect.isawaitable(candidate):
                candidate = await candidate
            raw_stream = candidate

            while True:
                if turn.cancelled:
                    return
                now = loop.time()
                step_deadline = phase_deadline
                if total_deadline is not None:
                    step_deadline = min(step_deadline, total_deadline)
                remaining = step_deadline - now
                if remaining <= 0:
                    raise CloudSessionError("timeout")
                try:
                    async with asyncio.timeout(remaining):
                        item = await anext(raw_stream)
                except StopAsyncIteration:
                    break

                if turn.cancelled:
                    return
                if _is_offline():
                    raise CloudSessionError("offline")
                if not isinstance(item, str):
                    raise CloudSessionError("protocol")
                if not item:
                    # Ignore empty keepalives without resetting the TTFT / inter-delta deadline.
                    continue

                got_first_delta = True
                if total_deadline is not None:
                    put_remaining = total_deadline - loop.time()
                    if put_remaining <= 0:
                        raise CloudSessionError("timeout")
                    async with asyncio.timeout(put_remaining):
                        await turn.queue.put((_ITEM, item))
                else:
                    await turn.queue.put((_ITEM, item))
                # Measure inter-delta timeout strictly across upstream network reads, not consumer backpressure.
                phase_deadline = loop.time() + self._delta_timeout_s

            if not turn.cancelled:
                await turn.queue.put((_DONE, None))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not turn.cancelled:
                safe_exc = _sanitize_error(exc)
                await turn.queue.put((_ERROR, safe_exc))
        finally:
            if raw_stream is not None and hasattr(raw_stream, "aclose"):
                try:
                    await raw_stream.aclose()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

    async def stream(
        self,
        *,
        turn_id: str,
        thread_id: str,
        provider: str,
        model: str,
        key: str,
        messages: list[dict],
        pc_mode: bool = False,
        chat_images: bool = False,
    ) -> AsyncIterator[str]:
        """Stream non-empty answer deltas for one turn, cancelling any prior turn first."""
        if self._closed:
            raise CloudSessionError("closed")
        turn_id = _validate_id("turn_id", turn_id)
        thread_id = _validate_id("thread_id", thread_id)

        self._generation += 1
        my_gen = self._generation
        started_at = perf_counter()
        pending = _PendingTurn(turn_id=turn_id, generation=my_gen, started_at=started_at)
        self._pending[my_gen] = pending
        stats_entry = self._init_stats(turn_id, status="starting")
        turn: _Turn | None = None
        provider_label = provider if isinstance(provider, str) else "invalid"

        try:
            async with self._get_transition_lock():
                if self._active is not None:
                    await self._close_turn(self._active, status="cancelled", record_cancel=True)
                await self._await_closing_tasks()

                if self._closed:
                    stats_entry["status"] = "cancelled"
                    stats_entry["elapsed_ms"] = _ms_since(started_at)
                    stats_entry["cancel_ms"] = _ms_since(started_at)
                    self._log_turn(turn_id=turn_id, provider=provider_label, entry=stats_entry, code="closed")
                    raise CloudSessionError("closed")

                if pending.cancelled or my_gen != self._generation:
                    cancel_t0 = pending.cancel_started_at or perf_counter()
                    stats_entry["status"] = "cancelled"
                    stats_entry["elapsed_ms"] = _ms_since(started_at)
                    stats_entry["cancel_ms"] = _ms_since(cancel_t0)
                    self._log_turn(turn_id=turn_id, provider=provider_label, entry=stats_entry)
                    raise asyncio.CancelledError

                if _is_offline():
                    stats_entry["status"] = "offline"
                    stats_entry["elapsed_ms"] = _ms_since(started_at)
                    self._log_turn(turn_id=turn_id, provider=provider_label, entry=stats_entry, code="offline")
                    raise CloudSessionError("offline")

                if provider == "none":
                    stats_entry["status"] = "disabled"
                    stats_entry["elapsed_ms"] = _ms_since(started_at)
                    self._log_turn(turn_id=turn_id, provider=provider_label, entry=stats_entry, code="disabled")
                    raise CloudSessionError("disabled")

                if not isinstance(provider, str) or provider not in _PROVIDERS_SET:
                    stats_entry["status"] = "error"
                    stats_entry["elapsed_ms"] = _ms_since(started_at)
                    self._log_turn(turn_id=turn_id, provider=provider_label, entry=stats_entry, code="provider")
                    raise CloudSessionError("provider")

                try:
                    valid_model = _validate_model(provider, model)
                    valid_key = _validate_key(key)
                    clean_messages = _sanitize_messages(messages)
                except CloudAIError as val_exc:
                    stats_entry["status"] = "error"
                    stats_entry["elapsed_ms"] = _ms_since(started_at)
                    self._log_turn(turn_id=turn_id, provider=provider, entry=stats_entry, code=val_exc.code)
                    raise val_exc from None

                turn = _Turn(
                    turn_id=turn_id,
                    thread_id=thread_id,
                    provider=provider,
                    generation=my_gen,
                    started_at=started_at,
                    stats_entry=stats_entry,
                )
                self._active = turn
                self._pending.pop(my_gen, None)
                turn.pump_task = asyncio.create_task(
                    self._pump(turn, provider, valid_model, valid_key, clean_messages, pc_mode, chat_images),
                    name=f"cloud_session_pump:{my_gen}",
                )

            # Stream items outside _transition_lock so a newer turn or cancel() can preempt immediately.
            while True:
                if turn.cancelled or turn.generation != self._generation:
                    raise asyncio.CancelledError
                kind, payload = await turn.queue.get()
                if turn.cancelled or kind is _CANCELLED or turn.generation != self._generation:
                    raise asyncio.CancelledError
                if kind is _DONE:
                    self._finalize_turn(turn, status="ok")
                    return
                if kind is _ERROR:
                    safe_err: CloudAIError = payload
                    err_status = (
                        "offline"
                        if safe_err.code == "offline"
                        else "timeout"
                        if safe_err.code == "timeout"
                        else "error"
                    )
                    self._finalize_turn(
                        turn,
                        status=err_status,
                        code=safe_err.code,
                        http_status=safe_err.status,
                    )
                    raise safe_err from None

                if _is_offline():
                    await self._close_turn(turn, status="offline", record_cancel=False, code="offline")
                    raise CloudSessionError("offline")

                delta: str = payload
                if stats_entry["ttft_ms"] is None:
                    stats_entry["ttft_ms"] = _ms_since(started_at)
                    stats_entry["status"] = "streaming"
                stats_entry["chunks"] += 1
                yield delta
        except asyncio.CancelledError:
            if turn is not None:
                if not turn.finalized:
                    await self._close_turn(turn, status="cancelled", record_cancel=True)
            elif stats_entry["status"] == "starting":
                cancel_t0 = pending.cancel_started_at or perf_counter()
                stats_entry["status"] = "cancelled"
                stats_entry["elapsed_ms"] = _ms_since(started_at)
                stats_entry["cancel_ms"] = _ms_since(cancel_t0)
                self._log_turn(turn_id=turn_id, provider=provider_label, entry=stats_entry)
            raise
        finally:
            self._pending.pop(my_gen, None)
            if turn is not None:
                if not turn.finalized and stats_entry["status"] in ("starting", "streaming"):
                    # Consumer closed early (e.g. aclosing / break). Close HTTP stream immediately.
                    await self._close_turn(turn, status="cancelled", record_cancel=True)
                else:
                    await self._ensure_turn_settled(turn)
                if self._active is turn:
                    self._active = None

    async def cancel(self, turn_id: str) -> bool:
        """Cancel the active or queued turn matching ``turn_id``. Stale IDs are no-ops."""
        if not isinstance(turn_id, str) or not turn_id:
            return False

        active = self._active
        if active is not None and active.turn_id == turn_id and active.generation == self._generation:
            await self._close_turn(active, status="cancelled", record_cancel=True)
            return True

        pending = self._pending.get(self._generation)
        if pending is not None and pending.turn_id == turn_id:
            if not pending.cancelled:
                pending.cancelled = True
                pending.cancel_started_at = perf_counter()
            return True

        return False

    async def aclose(self) -> None:
        """Cancel any active turn, close its HTTP stream, and reject future streams. Idempotent."""
        self._closed = True
        for pending in self._pending.values():
            if not pending.cancelled:
                pending.cancelled = True
                pending.cancel_started_at = perf_counter()

        active = self._active
        if active is not None:
            await self._close_turn(active, status="cancelled", record_cancel=True)
        await self._await_closing_tasks()

    def stats(self, turn_id: str) -> dict[str, Any]:
        """Return a copy of bounded stats for ``turn_id``, or ``{}`` if unknown/evicted."""
        if not isinstance(turn_id, str):
            return {}
        entry = self._stats.get(turn_id)
        return dict(entry) if entry is not None else {}

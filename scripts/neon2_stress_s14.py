"""Sprint 1.4 deterministic 100-series A->B->C stress test through full Runtime.

Pipeline under test:
    Runtime(None) -> PortableCore (mocked _wasapi) -> Pipeline
        -> AssistantServices -> CloudSession -> cloud_ai -> 127.0.0.1 SSE server

Zero external network access, zero real API keys, zero audio hardware,
zero user config/profile contamination.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
import gc
import json
import logging
import math
import os
from pathlib import Path
import random
import statistics
import sys
from tempfile import TemporaryDirectory
import threading
import time
from typing import Any
from unittest.mock import patch

import psutil
from websockets.asyncio.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (  # noqa: E402
    cloud_ai,
    portable_core,
    voice_access,
)
from astra_assistant.app.assistant_services import DEFAULT, PROVIDERS  # noqa: E402
from astra_assistant.app.desktop_api import DesktopAPI  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402

_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]

SEED = 20261214
SERIES_COUNT = 100
ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
TEST_KEY = "sk-stress-s14-never-real-secret-key"
PROMPT_TEXTS = ("Привет!", "Это Астра.", "Готово.", "Слушаю.", "Привет, я Астра.")


def _loopback_only_audit(event: str, args: tuple[Any, ...]) -> None:
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        addr = args[1]
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} -> {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup -> {host!r}")


def _summarize(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    n = len(ordered)
    return {
        "n": n,
        "min_ms": round(ordered[0], 3),
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[max(0, math.ceil(n * 0.95) - 1)], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
    }


def _sse_event(payload: Any) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if isinstance(payload, dict) else str(payload).encode("utf-8")
    return b"data: " + raw + b"\r\n\r\n"


def _provider_sse(provider: str, text: str, *, include_end: bool = True) -> list[bytes]:
    if provider == "anthropic":
        out = [_sse_event({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})]
        if include_end:
            out.append(_sse_event({"type": "message_stop"}))
        return out
    if provider == "gemini":
        out = [_sse_event({"candidates": [{"content": {"parts": [{"text": text}]}}]})]
        if include_end:
            out.append(_sse_event({"candidates": [{"finishReason": "STOP"}]}))
        return out
    out = [_sse_event({"choices": [{"index": 0, "delta": {"content": text}}]})]
    if include_end:
        out.append(_sse_event("[DONE]"))
    return out


@dataclass
class ServerRequest:
    path: str
    headers: dict[str, str]
    body: dict[str, Any]
    chat_epoch: int
    turn_id: str | None = None


class StressSSEServer:
    """Thread-isolated local SSE server that enforces/tracks concurrency and turn plans."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="StressSSEServer", daemon=True)
        self.base_url = ""
        self.lock = threading.Lock()
        self.active_connections = 0
        self.max_concurrent_connections = 0
        self.total_requests = 0
        self.requests: list[ServerRequest] = []
        self.turn_plans: dict[str, dict[str, Any]] = {}
        self.turn_events: dict[str, threading.Event] = {}
        self.current_chat_epoch = 0

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(timeout=5.0)

    def close(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stop_on_loop)
        self._thread.join(timeout=5.0)

    def _stop_on_loop(self) -> None:
        if self._server is not None:
            self._server.close()
        for t in asyncio.all_tasks(self._loop):
            if t is not asyncio.current_task(self._loop):
                t.cancel()
        if self._loop is not None:
            self._loop.stop()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        loop.run_until_complete(self._start())
        try:
            loop.run_forever()
        finally:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            if self._server is not None:
                self._server.close()
                loop.run_until_complete(self._server.wait_closed())
            loop.close()

    async def _start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._ready.set()

    def set_plan(self, marker: str, plan: dict[str, Any]) -> threading.Event:
        ev = threading.Event()
        with self.lock:
            self.turn_plans[marker] = plan
            self.turn_events[marker] = ev
        return ev

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with self.lock:
            self.active_connections += 1
            if self.active_connections > self.max_concurrent_connections:
                self.max_concurrent_connections = self.active_connections
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("ascii").splitlines()
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ": " in line:
                    k, v = line.split(": ", 1)
                    headers[k] = v
            length = int(headers.get("Content-Length", "0"))
            raw_body = await reader.readexactly(length) if length else b""
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            if "messages" in body and body["messages"]:
                last_msg = body["messages"][-1].get("content", "")
            elif "contents" in body and body["contents"]:
                last_parts = body["contents"][-1].get("parts", [])
                last_msg = last_parts[-1].get("text", "") if last_parts else ""
            else:
                last_msg = ""

            plan: dict[str, Any] = {"kind": "ok", "provider": "openai", "text": "Готово."}
            ev: threading.Event | None = None
            with self.lock:
                self.total_requests += 1
                for marker, candidate in self.turn_plans.items():
                    if marker in last_msg:
                        plan = candidate
                        ev = self.turn_events.get(marker)
                        break
                self.requests.append(
                    ServerRequest(
                        path=lines[0].split(" ", 2)[1],
                        headers=headers,
                        body=body,
                        chat_epoch=self.current_chat_epoch,
                        turn_id=plan.get("turn_id"),
                    )
                )

            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            await writer.drain()

            kind = plan.get("kind", "ok")
            provider = plan.get("provider", "openai")
            text = plan.get("text", "Готово.")

            if kind == "hang_before_first":
                if ev is not None:
                    ev.set()
                await reader.read(1024)
                return

            if kind == "hang_after_first":
                for chunk in _provider_sse(provider, text, include_end=False):
                    writer.write(chunk)
                await writer.drain()
                if ev is not None:
                    ev.set()
                await reader.read(1024)
                return

            # Complete normally (used for C and PCM-phase interruption of A)
            for chunk in _provider_sse(provider, text, include_end=True):
                writer.write(chunk)
            await writer.drain()
            if ev is not None:
                ev.set()
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            with self.lock:
                self.active_connections -= 1


class StressWasapi:
    lock = threading.Lock()
    pcm_writes: list[tuple[int, int]] = []  # (epoch, byte_len)
    total_pcm_bytes = 0
    on_write_cb = None

    def __init__(self, direction: str, rate: int, device_name: str = "") -> None:
        self.direction = direction
        self.samplerate = rate
        self.closed = False

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        cb = StressWasapi.on_write_cb
        if cb is not None:
            cb(len(pcm))

    def close(self) -> None:
        self.closed = True


class _MemoryLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


async def _run_stress() -> dict[str, Any]:
    rng = random.Random(SEED)
    proc = psutil.Process()
    baseline_children = proc.children(recursive=True)
    rss_start_mib = round(proc.memory_info().rss / (1024 * 1024), 3)

    log_capture = _MemoryLogHandler()
    root_logger = logging.getLogger("astra")
    prev_level = root_logger.level
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(log_capture)

    saved_cfg = (_APP_CONFIG_MOD.config.mode, _APP_CONFIG_MOD.config.theme, _APP_CONFIG_MOD.config.voice_id)

    with TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        cfg_file = tmp_path / "config.json"
        _APP_CONFIG_MOD.USER_CONFIG_FILE = cfg_file
        voice_access.USER_CONFIG_FILE = cfg_file
        _APP_CONFIG_MOD.config.mode = "chat"
        _APP_CONFIG_MOD.config.theme = "obsidian"
        _APP_CONFIG_MOD.config.voice_id = "xenia"

        os.environ.update(
            ASTRA_MEMORY_DB=str(tmp_path / "memory.sqlite"),
            ASTRA_PRELOAD_CHAT="0",
            ASTRA_PRELOAD_VOICE="0",
            ASTRA_IDLE_SECONDS="2",
            ASTRA_TTS="silero",
            ASTRA_STT="vosk",
            ASTRA_DEVICE="cpu",
            ASTRA_ALLOW_CLOUD="0",
        )
        os.environ.pop("ASTRA_OFFLINE", None)
        os.environ.pop("ASTRA_SILERO_MODEL", None)

        sse = StressSSEServer()
        sse.start()

        # Instrument client-side stream_fn concurrency passively
        client_active_streams = 0
        max_client_active_streams = 0
        orig_stream = cloud_ai.stream

        async def tracked_stream(provider: str, model: str, key: str, messages: list[dict]):
            nonlocal client_active_streams, max_client_active_streams
            client_active_streams += 1
            if client_active_streams > max_client_active_streams:
                max_client_active_streams = client_active_streams
            try:
                async for item in orig_stream(provider, model, key, messages):
                    yield item
            finally:
                client_active_streams -= 1

        with (
            patch.object(portable_core, "_wasapi", StressWasapi),
            patch.dict(cloud_ai._BASE, {p: sse.base_url for p in PROVIDERS}),
            patch.object(cloud_ai, "stream", tracked_stream),
        ):
            rt = Runtime(None, lambda *_: None)
            rt.start()
            api = DesktopAPI()
            api._runtime = rt

            # Save DPAPI test keys for all 7 providers and set initial provider
            for prov in PROVIDERS:
                assert api.set_ai_key(prov, TEST_KEY)["keys"][prov] is True
            assert api.save_profile(dict(DEFAULT, provider="openai", model="gpt-4.1", memory=True)) == {"ok": True}

            # Observe real PortableCore.write_pcm to ensure no stale epoch ever writes PCM after next turn starts
            min_allowed_epoch = 0
            pcm_events: list[tuple[str, int, int]] = []  # (kind, epoch, nbytes)
            orig_write_pcm = rt.core.write_pcm

            def checked_write_pcm(epoch: int, pcm: bytes, sample_rate: int) -> bool:
                ok = orig_write_pcm(epoch, pcm, sample_rate)
                if ok:
                    with StressWasapi.lock:
                        assert epoch >= min_allowed_epoch, f"Stale PCM write epoch={epoch} < {min_allowed_epoch}"
                        StressWasapi.pcm_writes.append((epoch, len(pcm)))
                        StressWasapi.total_pcm_bytes += len(pcm)
                        pcm_events.append(("write", epoch, len(pcm)))
                return ok

            rt.core.write_pcm = checked_write_pcm

            all_ws_events: list[dict[str, Any]] = []
            c_ttft_ms: list[float] = []
            c_elapsed_ms: list[float] = []
            ab_cancel_ms: list[float] = []
            pattern_counts: Counter[str] = Counter()
            chat_epoch_prompts: dict[int, set[str]] = {0: set()}
            active_provider = "openai"
            current_chat_epoch = 0

            pcm_write_seen = threading.Event()

            def on_pcm_write(nbytes: int) -> None:
                pcm_write_seen.set()

            StressWasapi.on_write_cb = on_pcm_write

            t_wall_0 = time.perf_counter()

            async with ws_connect(rt.url) as ws:
                await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                ready = json.loads(await asyncio.wait_for(ws.recv(), 5.0))
                assert ready["type"] == "ready"

                async def wait_for_ws(predicate, timeout_s: float = 5.0) -> dict[str, Any]:
                    deadline = time.monotonic() + timeout_s
                    while True:
                        rem = deadline - time.monotonic()
                        assert rem > 0, f"Timed out waiting WS predicate; recent={all_ws_events[-10:]}"
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                        if msg.get("type") == "telemetry":
                            continue
                        all_ws_events.append(msg)
                        if predicate(msg):
                            return msg

                for idx in range(SERIES_COUNT):
                    # Periodically switch chat thread & provider deterministically
                    if idx > 0 and idx % 10 == 0:
                        current_chat_epoch += 1
                        with sse.lock:
                            sse.current_chat_epoch = current_chat_epoch
                        chat_epoch_prompts[current_chat_epoch] = set()
                        if (idx // 10) % 2 == 1:
                            active_provider = PROVIDERS[(idx // 10) % len(PROVIDERS)]
                            model = "models/gemini-2.5-flash" if active_provider == "gemini" else f"model-{active_provider}"
                            assert api.save_profile(
                                dict(DEFAULT, provider=active_provider, model=model, memory=True)
                            ) == {"ok": True}
                        else:
                            assert api.new_conversation() is True

                    pattern = rng.choice(["pre_ttft", "post_first_delta", "during_pcm", "rapid_burst"])
                    pattern_counts[pattern] += 1

                    turn_a = f"s{idx:03d}-A"
                    turn_b = f"s{idx:03d}-B"
                    turn_c = f"s{idx:03d}-C"

                    marker_a = f"ep{current_chat_epoch}a{idx:03d}"
                    marker_b = f"ep{current_chat_epoch}b{idx:03d}"
                    marker_c = f"ep{current_chat_epoch}c{idx:03d}"
                    chat_epoch_prompts[current_chat_epoch].add(marker_c)

                    text_c = PROMPT_TEXTS[idx % len(PROMPT_TEXTS)]

                    ev_a = sse.set_plan(
                        marker_a,
                        {
                            "turn_id": turn_a,
                            "provider": active_provider,
                            "kind": "ok"
                            if pattern == "during_pcm"
                            else ("hang_before_first" if pattern == "pre_ttft" else "hang_after_first"),
                            "text": "Привет! Это Астра.",
                        },
                    )
                    ev_b = sse.set_plan(
                        marker_b,
                        {
                            "turn_id": turn_b,
                            "provider": active_provider,
                            "kind": "hang_before_first" if pattern in ("pre_ttft", "rapid_burst") else "hang_after_first",
                            "text": "Слушаю.",
                        },
                    )
                    sse.set_plan(
                        marker_c,
                        {
                            "turn_id": turn_c,
                            "provider": active_provider,
                            "kind": "ok",
                            "text": text_c,
                        },
                    )

                    # --- Send A ---
                    pcm_write_seen.clear()
                    await ws.send(
                        json.dumps({"v": 1, "type": "chat.send", "id": turn_a, "mode": "chat", "text": marker_a})
                    )
                    if pattern == "pre_ttft":
                        assert await asyncio.to_thread(ev_a.wait, 5.0)
                    elif pattern == "during_pcm":
                        assert await asyncio.to_thread(pcm_write_seen.wait, 5.0)
                    else:
                        await wait_for_ws(lambda m, tid=turn_a: m.get("id") == tid and m.get("type") == "chat.delta")

                    # --- Send B (interrupts A) ---
                    with StressWasapi.lock:
                        min_allowed_epoch = rt.core._epoch + 1
                    await ws.send(
                        json.dumps({"v": 1, "type": "chat.send", "id": turn_b, "mode": "chat", "text": marker_b})
                    )
                    if pattern == "pre_ttft":
                        assert await asyncio.to_thread(ev_b.wait, 5.0)
                    elif pattern == "rapid_burst":
                        await asyncio.sleep(0)
                    else:
                        await wait_for_ws(lambda m, tid=turn_b: m.get("id") == tid and m.get("type") == "chat.delta")

                    # --- Send C (interrupts B and completes) ---
                    with StressWasapi.lock:
                        min_allowed_epoch = rt.core._epoch + 1
                    await ws.send(
                        json.dumps({"v": 1, "type": "chat.send", "id": turn_c, "mode": "chat", "text": marker_c})
                    )

                    seen_c_delta = False
                    while True:
                        ev = await wait_for_ws(
                            lambda m: m.get("type") in ("chat.delta", "chat.done", "error")
                        )
                        eid = ev.get("id")
                        etype = ev.get("type")
                        if etype == "error":
                            raise AssertionError(f"Unexpected WS error during series {idx}: {ev}")
                        if eid == turn_c and etype == "chat.delta":
                            seen_c_delta = True
                        if seen_c_delta and eid in (turn_a, turn_b) and etype == "chat.delta":
                            raise AssertionError(f"Cancelled turn delta arrived after C started: {ev}")
                        if eid in (turn_a, turn_b) and etype == "chat.done":
                            assert ev["cancelled"] is True, f"Cancelled turn completed without cancelled=True: {ev}"
                        if eid == turn_c and etype == "chat.done":
                            assert ev["cancelled"] is False
                            assert ev["text"] == text_c
                            break

                    # Record CloudSession metrics immediately (before 64-entry eviction)
                    for cancelled_id in (turn_a, turn_b):
                        st_x = rt.services.cloud.stats(cancelled_id)
                        if st_x:
                            if cancelled_id == turn_a and pattern == "during_pcm":
                                assert st_x["status"] in ("cancelled", "ok"), (
                                    f"Unexpected stats for {cancelled_id}: {st_x}"
                                )
                            else:
                                assert st_x["status"] == "cancelled", (
                                    f"Unexpected stats for {cancelled_id}: {st_x}"
                                )
                            if st_x["cancel_ms"] is not None:
                                ab_cancel_ms.append(float(st_x["cancel_ms"]))

                    st_c = rt.services.cloud.stats(turn_c)
                    assert st_c["status"] == "ok", f"Unexpected C stats: {st_c}"
                    c_ttft_ms.append(float(st_c["ttft_ms"]))
                    c_elapsed_ms.append(float(st_c["elapsed_ms"]))

                    # Verify server never saw cancelled A/B prompts/replies in C's request body
                    with sse.lock:
                        last_req = sse.requests[-1]
                    req_dump = json.dumps(last_req.body, ensure_ascii=False)
                    assert marker_a not in req_dump, f"Cancelled A prompt leaked into C request: {last_req.body}"
                    assert marker_b not in req_dump, f"Cancelled B prompt leaked into C request: {last_req.body}"
                    for prev_ep, prev_markers in chat_epoch_prompts.items():
                        if prev_ep != current_chat_epoch:
                            for old_mk in prev_markers:
                                assert old_mk not in req_dump, (
                                    f"Stale thread context {old_mk} leaked into chat epoch {current_chat_epoch}"
                                )

                # Spawn a real non-cached Silero TTS child process turn before shutdown if model exists
                silero_present = (ROOT / "resources" / "models" / "v5_6_ru.pt").is_file() or (
                    ROOT / "resources" / "models" / "v5_ru.pt"
                ).is_file()
                spawned_child_observed = False
                if silero_present:
                    turn_silero = "s-silero-child-check"
                    sse.set_plan(
                        "SILERO_CHILD_CHECK",
                        {"turn_id": turn_silero, "provider": active_provider, "kind": "ok", "text": "Сигнал принят."},
                    )
                    await ws.send(
                        json.dumps({"v": 1, "type": "chat.send", "id": turn_silero, "mode": "chat", "text": "SILERO_CHILD_CHECK"})
                    )
                    await wait_for_ws(lambda m: m.get("id") == turn_silero and m.get("type") == "chat.done", timeout_s=20.0)
                    spawned_child_observed = len(proc.children(recursive=True)) >= 1

            total_wall_ms = round((time.perf_counter() - t_wall_0) * 1000, 3)

            # Verify bounded CloudSession stats <= 64
            assert len(rt.services.cloud._stats) <= 64

            # Verify zero secret leakage across WS events, logs, and profile
            ws_dump = json.dumps(all_ws_events, ensure_ascii=False)
            profile_dump = json.dumps(api.get_profile(), ensure_ascii=False)
            logs_dump = "\n".join(log_capture.lines)
            assert TEST_KEY not in ws_dump
            assert TEST_KEY not in profile_dump
            assert TEST_KEY not in logs_dump

            # Verify single active HTTP stream invariant
            assert max_client_active_streams == 1, f"Client active streams exceeded 1: {max_client_active_streams}"

            # Close runtime and verify 0 remaining tasks and 0 child processes
            rt_loop = rt.loop
            rt.close()
            assert not rt.thread.is_alive()
            assert rt_loop.is_closed()
            assert len(rt.tasks) == 0
            assert rt.services.cloud.active_turn_id is None
            assert len(rt.services.cloud._closing_tasks) == 0

            # Allow brief settle for OS process handle teardown
            deadline = time.perf_counter() + 2.0
            while len(proc.children(recursive=True)) > len(baseline_children) and time.perf_counter() < deadline:
                await asyncio.sleep(0.02)
            remaining_children = proc.children(recursive=True)
            assert len(remaining_children) == len(baseline_children), f"Orphan child processes: {remaining_children}"

        sse.close()
        assert sse.active_connections == 0

    root_logger.removeHandler(log_capture)
    root_logger.setLevel(prev_level)
    _APP_CONFIG_MOD.config.mode, _APP_CONFIG_MOD.config.theme, _APP_CONFIG_MOD.config.voice_id = saved_cfg
    gc.collect()
    await asyncio.sleep(0.05)

    # Idle CPU / RSS check after full close
    t0 = time.perf_counter()
    c0 = proc.cpu_times()
    await asyncio.sleep(0.4)
    dt = max(1e-6, time.perf_counter() - t0)
    c1 = proc.cpu_times()
    idle_cpu_pct = round((((c1.user - c0.user) + (c1.system - c0.system)) / dt) * 100.0, 3)
    rss_end_mib = round(proc.memory_info().rss / (1024 * 1024), 3)

    remaining_asyncio_tasks = len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
    assert remaining_asyncio_tasks == 0

    return {
        "scope": "local_loopback_127_0_0_1_and_mocked_wasapi_not_real_wan",
        "seed": SEED,
        "series_completed": SERIES_COUNT,
        "pattern_counts": dict(pattern_counts),
        "total_wall_ms": total_wall_ms,
        "server_total_requests": sse.total_requests,
        "server_max_concurrent_connections": sse.max_concurrent_connections,
        "client_max_active_streams": max_client_active_streams,
        "pcm_writes_count": len(StressWasapi.pcm_writes),
        "total_pcm_bytes": StressWasapi.total_pcm_bytes,
        "c_ttft_ms": _summarize(c_ttft_ms),
        "c_elapsed_ms": _summarize(c_elapsed_ms),
        "ab_cancel_ms": _summarize(ab_cancel_ms),
        "silero_child_spawned_before_close": spawned_child_observed,
        "remaining_children_after_close": len(remaining_children) - len(baseline_children),
        "remaining_asyncio_tasks_after_close": remaining_asyncio_tasks,
        "rss_start_mib": rss_start_mib,
        "rss_end_mib": rss_end_mib,
        "idle_cpu_pct_after_close": idle_cpu_pct,
    }


def main() -> None:
    sys.addaudithook(_loopback_only_audit)
    result = asyncio.run(_run_stress())
    print(json.dumps(result, indent=2, ensure_ascii=False))
    assert result["client_max_active_streams"] == 1
    assert result["server_max_concurrent_connections"] == 1, (
        f"Server observed concurrent connections > 1: {result['server_max_concurrent_connections']}"
    )
    assert result["remaining_children_after_close"] == 0
    assert result["remaining_asyncio_tasks_after_close"] == 0


if __name__ == "__main__":
    main()

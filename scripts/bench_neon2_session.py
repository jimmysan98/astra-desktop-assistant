"""Benchmark CloudSession across 100 interruptions, TTFT/cancel latency, and idle CPU/RSS.

Uses only fake streams and local 127.0.0.1 loopback sockets (never real network or real keys).
Explicitly separates local loopback metrics from real WAN/TLS/provider inference latency.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
import gc
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import cloud_ai  # noqa: E402
from app.cloud_session import CloudSession  # noqa: E402

ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
TEST_KEY = "fixture-bench-key-never-real"
MESSAGES = [
    {"role": "system", "content": "Отвечай кратко."},
    {"role": "user", "content": "Проверка задержки перебивания."},
]


def _loopback_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        address = args[1]
        host = address[0] if isinstance(address, tuple) and address else address
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} to {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", "ignore")
        if host not in ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup for {host!r}")


def _rss_mib(proc: psutil.Process) -> float:
    return round(proc.memory_info().rss / (1024 * 1024), 3)


def _summarize(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    n = len(ordered)
    p50 = round(statistics.median(ordered), 3)
    p95 = round(ordered[max(0, math.ceil(n * 0.95) - 1)], 3)
    return {
        "n": n,
        "min_ms": round(ordered[0], 3),
        "p50_ms": p50,
        "p95_ms": p95,
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
    }


async def _measure_idle(proc: psutil.Process, duration_s: float = 0.5) -> dict[str, float]:
    t0 = time.perf_counter()
    c0 = proc.cpu_times()
    await asyncio.sleep(duration_s)
    dt = max(1e-6, time.perf_counter() - t0)
    c1 = proc.cpu_times()
    cpu_used = (c1.user - c0.user) + (c1.system - c0.system)
    return {
        "window_s": round(dt, 3),
        "cpu_pct_single_core": round((cpu_used / dt) * 100.0, 3),
        "rss_mib": _rss_mib(proc),
        "asyncio_tasks": len(asyncio.all_tasks()),
    }


async def _run_fake_interruptions(count: int = 100) -> dict[str, Any]:
    async def fake_stream(provider: str, model: str, key: str, messages: list[dict[str, str]]):
        if messages[-1]["content"] == "final":
            yield "Готово"
            return
        yield "Первый токен"
        await asyncio.sleep(30.0)

    session = CloudSession(stream_fn=fake_stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
    cancel_ms: list[float] = []
    ttft_ms: list[float] = []

    t_start = time.perf_counter()
    try:
        prev_task = None
        prev_id = None
        for i in range(count):
            tid = f"fake-{i:03d}"
            first_seen = asyncio.Event()

            async def _consume(cur_tid: str = tid, ev: asyncio.Event = first_seen) -> None:
                async with aclosing(
                    session.stream(
                        turn_id=cur_tid,
                        thread_id=f"chat-{i % 4}",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=MESSAGES,
                    )
                ) as s:
                    async for _tok in s:
                        ev.set()

            cur_task = asyncio.create_task(_consume())
            await first_seen.wait()
            if prev_task is not None and prev_id is not None:
                try:
                    await prev_task
                except asyncio.CancelledError:
                    pass
                st_prev = session.stats(prev_id)
                assert st_prev["status"] == "cancelled"
                cancel_ms.append(float(st_prev["cancel_ms"]))
            st_cur = session.stats(tid)
            assert st_cur["ttft_ms"] is not None
            ttft_ms.append(float(st_cur["ttft_ms"]))
            prev_task = cur_task
            prev_id = tid

        # Final turn interrupts turn 99 and finishes cleanly
        final_id = "fake-final"
        chunks = []
        async with aclosing(
            session.stream(
                turn_id=final_id,
                thread_id="chat-final",
                provider="openai",
                model="gpt-4.1",
                key=TEST_KEY,
                messages=[{"role": "user", "content": "final"}],
            )
        ) as s:
            async for tok in s:
                chunks.append(tok)
        assert chunks == ["Готово"]
        if prev_task is not None and prev_id is not None:
            try:
                await prev_task
            except asyncio.CancelledError:
                pass
            st_prev = session.stats(prev_id)
            assert st_prev["status"] == "cancelled"
            cancel_ms.append(float(st_prev["cancel_ms"]))
        st_final = session.stats(final_id)
        assert st_final["status"] == "ok"
        ttft_ms.append(float(st_final["ttft_ms"]))
        assert len(session._stats) == 64
    finally:
        await session.aclose()

    total_ms = round((time.perf_counter() - t_start) * 1000, 3)
    return {
        "interruptions": len(cancel_ms),
        "total_wall_ms": total_ms,
        "cancel_ms": _summarize(cancel_ms),
        "ttft_ms": _summarize(ttft_ms),
        "retained_stats": len(session._stats),
    }


async def _run_loopback_interruptions(count: int = 100, *, pre_ttft: bool = False) -> dict[str, Any]:
    active_conns = 0
    total_conns = 0
    waiting_event: asyncio.Event | None = None
    sse_first = b'data: {"choices":[{"index":0,"delta":{"content":"\xd0\x94\xd0\xb0"}}]}\r\n\r\n'
    sse_done = b"data: [DONE]\r\n\r\n"

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal active_conns, total_conns
        active_conns += 1
        total_conns += 1
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("ascii").splitlines()
            headers = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
            body = await reader.readexactly(int(headers["Content-Length"]))
            is_final = b'"final-complete"' in body
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            if is_final:
                writer.write(sse_first + sse_done)
                await writer.drain()
                return
            if not pre_ttft:
                writer.write(sse_first)
                await writer.drain()
            elif waiting_event is not None:
                waiting_event.set()
            await reader.read(1024)
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            active_conns -= 1

    server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"

    cancel_ms: list[float] = []
    ttft_ms: list[float] = []
    cold_ttft_ms = None
    proc = psutil.Process()
    rss_after_warmup_mib = None

    with patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}), patch.dict(cloud_ai._BASE, {"openai": base_url}):
        async with server:
            session = CloudSession(
                stream_fn=cloud_ai.stream,
                first_delta_timeout_s=5.0,
                delta_timeout_s=5.0,
            )
            try:
                # Cold turn (measures first aiohttp import + first loopback connect)
                cold_chunks = []
                async with aclosing(
                    session.stream(
                        turn_id="lb-cold-0",
                        thread_id="warmup",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=[{"role": "user", "content": "final-complete"}],
                    )
                ) as s:
                    async for tok in s:
                        cold_chunks.append(tok)
                assert cold_chunks == ["Да"]
                cold_ttft_ms = session.stats("lb-cold-0")["ttft_ms"]
                rss_after_warmup_mib = _rss_mib(proc)

                t_start = time.perf_counter()
                prev_task = None
                prev_id = None
                for i in range(count):
                    tid = f"lb-{i:03d}"
                    ready = asyncio.Event()
                    if pre_ttft:
                        waiting_event = ready

                    async def _consume(cur_tid: str = tid, ev: asyncio.Event = ready) -> None:
                        async with aclosing(
                            session.stream(
                                turn_id=cur_tid,
                                thread_id=f"chat-{i % 4}",
                                provider="openai",
                                model="gpt-4.1",
                                key=TEST_KEY,
                                messages=MESSAGES,
                            )
                        ) as s:
                            if pre_ttft:
                                await anext(s)
                            else:
                                async for _tok in s:
                                    ev.set()

                    cur_task = asyncio.create_task(_consume())
                    await ready.wait()

                    if prev_task is not None and prev_id is not None:
                        try:
                            await prev_task
                        except asyncio.CancelledError:
                            pass
                        st_prev = session.stats(prev_id)
                        assert st_prev["status"] == "cancelled"
                        cancel_ms.append(float(st_prev["cancel_ms"]))

                    if not pre_ttft:
                        st_cur = session.stats(tid)
                        assert st_cur["ttft_ms"] is not None
                        ttft_ms.append(float(st_cur["ttft_ms"]))

                    prev_task = cur_task
                    prev_id = tid

                waiting_event = None
                # Final turn preempts turn 99 and finishes cleanly
                final_id = "lb-final"
                final_chunks = []
                async with aclosing(
                    session.stream(
                        turn_id=final_id,
                        thread_id="chat-final",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=[{"role": "user", "content": "final-complete"}],
                    )
                ) as s:
                    async for tok in s:
                        final_chunks.append(tok)
                assert final_chunks == ["Да"]

                if prev_task is not None and prev_id is not None:
                    try:
                        await prev_task
                    except asyncio.CancelledError:
                        pass
                    st_prev = session.stats(prev_id)
                    assert st_prev["status"] == "cancelled"
                    cancel_ms.append(float(st_prev["cancel_ms"]))

                st_final = session.stats(final_id)
                assert st_final["status"] == "ok"
                ttft_ms.append(float(st_final["ttft_ms"]))
                total_wall_ms = round((time.perf_counter() - t_start) * 1000, 3)

                # Wait briefly for server handler tasks to observe EOF and close
                deadline = time.perf_counter() + 1.0
                while active_conns > 0 and time.perf_counter() < deadline:
                    await asyncio.sleep(0.005)
                assert active_conns == 0
                assert len(session._stats) == 64
            finally:
                await session.aclose()

    result: dict[str, Any] = {
        "mode": "pre_ttft_loopback" if pre_ttft else "post_first_delta_loopback",
        "interruptions": len(cancel_ms),
        "total_connections": total_conns,
        "remaining_active_connections": active_conns,
        "total_wall_ms": total_wall_ms,
        "cold_first_ttft_ms": cold_ttft_ms,
        "rss_after_warmup_mib": rss_after_warmup_mib,
        "cancel_ms": _summarize(cancel_ms),
    }
    if not pre_ttft:
        result["ttft_ms"] = _summarize(ttft_ms)
    else:
        result["final_ok_ttft_ms"] = ttft_ms[-1]
    return result


async def main() -> None:
    proc = psutil.Process()
    idle_session = CloudSession()
    idle_before = await _measure_idle(proc, duration_s=0.5)
    await idle_session.aclose()

    fake_res = await _run_fake_interruptions(100)
    loopback_post = await _run_loopback_interruptions(100, pre_ttft=False)
    loopback_pre = await _run_loopback_interruptions(100, pre_ttft=True)

    gc.collect()
    idle_after = await _measure_idle(proc, duration_s=0.5)

    report = {
        "environment": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "scope": "local_only_loopback_127_0_0_1_no_wan_no_tls_no_remote_llm",
        },
        "idle_before": idle_before,
        "fake_100_interruptions": fake_res,
        "loopback_100_post_first_delta": loopback_post,
        "loopback_100_pre_ttft": loopback_pre,
        "idle_after": idle_after,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    sys.addaudithook(_loopback_audit_hook)
    asyncio.run(main())

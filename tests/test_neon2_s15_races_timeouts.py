"""Sprint 1.5 targeted repros, timeout verification, and p50/p95 benchmarks (NEON 2).

Scope (strictly local & isolated):
1. Race: Runtime.cancel_dialogue() vs Runtime.submit() (idle, active-turn, new_conversation).
2. Race: MCPManager._get_session() vs MCPManager.aclose() (mocked stdio + dummy Python subprocess).
3. Separate timeouts: CloudSession first_delta_timeout_s vs delta_timeout_s on loopback SSE,
   plus defaults, environment and explicit overrides in AssistantServices.
4. p50 / p95 latency benchmarks (N >= 20..30) and resource leak counters (tasks, sockets, children).

Safety & isolation invariants:
- Loopback-only sys.addaudithook scoped strictly via _HOOK_ENABLED (reset in fixture finally).
- Isolated tmp_path for config.USER_CONFIG_FILE, voice_access.USER_CONFIG_FILE, desktop.json,
  DPAPI fixture keys, and ASTRA_MEMORY_DB.
- Mocked portable_core._wasapi (zero audio hardware access).
- Dummy fixture API key and loopback 127.0.0.1 SSE server (zero external network / real keys).
- Zero cmd.exe / powershell.exe invocations.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
import gc
import json
import math
import os
from pathlib import Path
import socket
import statistics
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import mcp
import mcp.client.stdio as mcp_stdio
import psutil
import pytest
from websockets.asyncio.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (  # noqa: E402
    cloud_ai,
    portable_core,
    voice_access,
)
from astra_assistant.app.assistant_services import DEFAULT, PROVIDERS, AssistantServices  # noqa: E402
from astra_assistant.app.cloud_ai import CloudAIError  # noqa: E402
from astra_assistant.app.cloud_session import CloudSession  # noqa: E402
from astra_assistant.app.desktop_api import DesktopAPI  # noqa: E402
from astra_assistant.app.mcp_manager import (  # noqa: E402
    MCPManager,
    MCPServerConfig,
    MCPTransportError,
)
from astra_assistant.app.runtime import Runtime  # noqa: E402

_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]

TEST_KEY = "sk-fixture-s15-never-real-12345"
ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}

_HOOK_INSTALLED = False
_HOOK_ENABLED = False


def _loopback_only_audit(event: str, args: tuple[Any, ...]) -> None:
    if not _HOOK_ENABLED:
        return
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


@pytest.fixture(scope="module", autouse=True)
def _scoped_loopback_audit_hook():
    global _HOOK_INSTALLED, _HOOK_ENABLED
    if not _HOOK_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _HOOK_INSTALLED = True
    _HOOK_ENABLED = True
    try:
        yield
    finally:
        _HOOK_ENABLED = False


def _summarize_ms(values: list[float]) -> dict[str, float]:
    assert values, "Expected non-empty timing samples"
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


def _sse_data(payload: Any) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if isinstance(payload, dict) else str(payload).encode("utf-8")
    return b"data: " + raw + b"\r\n\r\n"


def _openai_delta(text: str) -> bytes:
    return _sse_data({"choices": [{"index": 0, "delta": {"content": text}}]})


@dataclass
class RecordedSSERequest:
    path: str
    headers: dict[str, str]
    body: dict[str, Any]


class LoopbackSSEServer:
    """Thread-isolated local HTTP/SSE server on 127.0.0.1 for timeout & cancel tests."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="S15LoopbackSSEServer", daemon=True)
        self.base_url = ""
        self.port = 0
        self.lock = threading.Lock()
        self.requests: list[RecordedSSERequest] = []
        self.active_connections = 0
        self.max_concurrent_connections = 0
        self.closed_events: list[threading.Event] = []
        self.request_seen = threading.Event()
        self.mode_fn = None  # Callable[[RecordedSSERequest, int], dict[str, Any]]

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(timeout=5.0), "LoopbackSSEServer failed to start"

    def close(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stop_on_loop)
        self._thread.join(timeout=5.0)

    def _stop_on_loop(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in asyncio.all_tasks(self._loop):
            if task is not asyncio.current_task(self._loop):
                task.cancel()
        if self._loop is not None:
            self._loop.stop()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        loop.run_until_complete(self._start_server())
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

    async def _start_server(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._ready.set()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        closed_ev = threading.Event()
        with self.lock:
            self.active_connections += 1
            if self.active_connections > self.max_concurrent_connections:
                self.max_concurrent_connections = self.active_connections
            self.closed_events.append(closed_ev)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("ascii").splitlines()
            _, path, _ = lines[0].split(" ", 2)
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ": " in line:
                    k, v = line.split(": ", 1)
                    headers[k] = v
            length = int(headers.get("Content-Length", "0"))
            raw_body = await reader.readexactly(length) if length else b""
            body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            req = RecordedSSERequest(path=path, headers=headers, body=body)
            with self.lock:
                self.requests.append(req)
                idx = len(self.requests)
            self.request_seen.set()

            spec = self.mode_fn(req, idx) if self.mode_fn is not None else {"kind": "ok", "chunks": ["Привет!"]}
            kind = spec.get("kind", "ok")

            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
            await writer.drain()

            if kind == "hang_before_first":
                if spec.get("keepalives"):
                    for _ in range(int(spec["keepalives"])):
                        writer.write(b": keepalive\r\n\r\n")
                        writer.write(_openai_delta(""))
                        await writer.drain()
                        await asyncio.sleep(float(spec.get("keepalive_interval_s", 0.015)))
                await reader.read(1024)
                return

            if kind == "chunks_then_hang":
                first_delay = float(spec.get("first_delay_s", 0.0))
                if first_delay > 0:
                    await asyncio.sleep(first_delay)
                chunks: list[str] = list(spec.get("chunks", ["Привет!"]))
                inter_delay = float(spec.get("inter_delay_s", 0.0))
                for i, text in enumerate(chunks):
                    if i > 0 and inter_delay > 0:
                        await asyncio.sleep(inter_delay)
                    writer.write(_openai_delta(text))
                    await writer.drain()
                await reader.read(1024)
                return

            # Default "ok": stream chunks with optional delays and finish with [DONE]
            first_delay = float(spec.get("first_delay_s", 0.0))
            if first_delay > 0:
                await asyncio.sleep(first_delay)
            inter_delay = float(spec.get("inter_delay_s", 0.0))
            chunks = list(spec.get("chunks", ["Привет!"]))
            for i, text in enumerate(chunks):
                if i > 0 and inter_delay > 0:
                    await asyncio.sleep(inter_delay)
                writer.write(_openai_delta(text))
                await writer.drain()
            writer.write(_sse_data("[DONE]"))
            await writer.drain()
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
            closed_ev.set()


class _SilentWasapiOutput:
    def __init__(self, direction: str, rate: int, device_name: str = "") -> None:
        assert direction == "output", f"Unexpected WASAPI direction: {direction}"
        self.direction = direction
        self.samplerate = rate
        self.device_name = device_name
        self.closed = False

    def start(self) -> None:
        pass

    def write(self, _pcm: bytes) -> None:
        pass

    def close(self) -> None:
        self.closed = True


@dataclass
class RuntimeHarness:
    rt: Runtime
    api: DesktopAPI
    sse: LoopbackSSEServer
    tmp_path: Path


@pytest.fixture
def sse_server(monkeypatch: pytest.MonkeyPatch):
    # Keep the cold HTTP library import outside the 50–70 ms network timers.
    import aiohttp  # noqa: F401

    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    sse = LoopbackSSEServer()
    sse.start()
    for prov in PROVIDERS:
        monkeypatch.setitem(cloud_ai._BASE, prov, sse.base_url)
    try:
        yield sse
    finally:
        sse.close()
        assert sse.active_connections == 0


@pytest.fixture
def runtime_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sse_server: LoopbackSSEServer):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(_APP_CONFIG_MOD, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(voice_access, "USER_CONFIG_FILE", cfg_file)
    saved_cfg = (_APP_CONFIG_MOD.config.mode, _APP_CONFIG_MOD.config.theme, _APP_CONFIG_MOD.config.voice_id)
    _APP_CONFIG_MOD.config.mode = "chat"
    _APP_CONFIG_MOD.config.theme = "obsidian"
    _APP_CONFIG_MOD.config.voice_id = "xenia"

    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)
    monkeypatch.setattr(portable_core, "_wasapi", _SilentWasapiOutput)

    rt = Runtime(None, lambda *_: None)
    rt.start()
    api = DesktopAPI()
    api._runtime = rt
    assert api.set_ai_key("openai", TEST_KEY)["keys"]["openai"] is True
    # volume=0 keeps TTS out of the hot path so measurements isolate Runtime/CloudSession/SSE cleanly.
    assert api.save_profile(dict(DEFAULT, provider="openai", model="gpt-4.1", volume=0, memory=True)) == {"ok": True}

    try:
        yield RuntimeHarness(rt=rt, api=api, sse=sse_server, tmp_path=tmp_path)
    finally:
        rt.close()
        assert not rt.thread.is_alive()
        assert psutil.Process().children(recursive=True) == []
        _APP_CONFIG_MOD.config.mode, _APP_CONFIG_MOD.config.theme, _APP_CONFIG_MOD.config.voice_id = saved_cfg
        gc.collect()


def _wait_no_active_sockets_for_port(port: int, *, include_listen: bool, timeout_s: float = 1.0) -> list[Any]:
    proc = psutil.Process()
    deadline = time.monotonic() + timeout_s
    while True:
        conns = proc.net_connections(kind="inet")
        matching = [
            c
            for c in conns
            if (include_listen or c.status != psutil.CONN_LISTEN)
            and ((c.laddr and c.laddr.port == port) or (c.raddr and c.raddr.port == port))
        ]
        if not matching or time.monotonic() >= deadline:
            return matching
        time.sleep(0.01)


def _hold_event_loop(loop: asyncio.AbstractEventLoop) -> tuple[threading.Event, threading.Event]:
    """Pause rt.loop in a queued callback so external submit() + cancel_dialogue() queue deterministically."""
    entered = threading.Event()
    release = threading.Event()

    def _gate() -> None:
        entered.set()
        release.wait(timeout=2.0)

    loop.call_soon_threadsafe(_gate)
    assert entered.wait(timeout=2.0), "Failed to pause Runtime event loop"
    return entered, release


def _install_mock_mcp_stdio(
    monkeypatch: pytest.MonkeyPatch,
    *,
    init_entered: asyncio.Event | None = None,
    init_release: asyncio.Event | None = None,
    spawn_dummy_child: bool = False,
) -> dict[str, Any]:
    """Mock mcp.client.stdio.stdio_client and mcp.ClientSession without network or shell."""
    state: dict[str, Any] = {
        "active_transports": 0,
        "entered_transports": 0,
        "exited_transports": 0,
        "spawned_pids": [],
        "procs": [],
    }

    @asynccontextmanager
    async def fake_stdio_client(_params: Any, errlog: Any = None):
        proc: asyncio.subprocess.Process | None = None
        state["active_transports"] += 1
        state["entered_transports"] += 1
        try:
            if spawn_dummy_child:
                # Pure Python dummy sleeper (never cmd.exe / powershell.exe); DEVNULL prevents pipe ResourceWarning.
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    "import time; time.sleep(30)",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                state["spawned_pids"].append(proc.pid)
                state["procs"].append(proc)
            yield (object(), object())
        finally:
            if proc is not None:
                if proc.returncode is None:
                    proc.terminate()
                await proc.wait()
            state["active_transports"] -= 1
            state["exited_transports"] += 1

    class FakeClientSession:
        def __init__(self, _read: Any, _write: Any) -> None:
            self.initialized = False

        async def __aenter__(self) -> "FakeClientSession":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def initialize(self) -> None:
            if init_entered is not None:
                init_entered.set()
            if init_release is not None:
                await init_release.wait()
            self.initialized = True

    monkeypatch.setattr(mcp_stdio, "stdio_client", fake_stdio_client)
    monkeypatch.setattr(mcp, "ClientSession", FakeClientSession)
    return state


# ---------------------------------------------------------------------------
# 0. Isolation guard verification
# ---------------------------------------------------------------------------


def test_loopback_audit_hook_blocks_external_hosts() -> None:
    with pytest.raises(AssertionError):
        socket.getaddrinfo("example.com", 443)


# ---------------------------------------------------------------------------
# 4a. Race: Runtime.cancel_dialogue() vs Runtime.submit()
# ---------------------------------------------------------------------------


def test_runtime_submit_vs_cancel_dialogue_modes_and_new_conversation_isolation(
    runtime_harness: RuntimeHarness,
) -> None:
    """Check idle, active and stale requests with a deterministic loop barrier."""
    rt = runtime_harness.rt
    api = runtime_harness.api
    sse = runtime_harness.sse

    async def collect_turn_done(ws: Any, turn_id: str, timeout_s: float = 3.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            rem = deadline - time.monotonic()
            assert rem > 0, f"Timed out waiting chat.done for {turn_id}"
            ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
            if ev.get("id") == turn_id and ev.get("type") in ("chat.done", "error"):
                return ev

    async def run_modes() -> dict[str, Any]:
        async with ws_connect(rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"

            # Mode 1: Idle runtime (rt.turn is None), submit() then immediate cancel_dialogue() before handle() runs
            sse.mode_fn = lambda req, idx: {"kind": "ok", "chunks": ["Репро 1."]}
            _, release1 = _hold_event_loop(rt.loop)
            try:
                queued1 = rt.submit("Вопрос 1 до отмены")
                rt.cancel_dialogue()
            finally:
                release1.set()
            done1 = await collect_turn_done(ws, queued1["id"])

            # Mode 2: Turn A is actively running; submit(B) then cancel_dialogue() before handle(B) runs.
            # Both A and B must terminate, including B before its first pipeline step.
            sse.mode_fn = lambda req, idx: (
                {"kind": "chunks_then_hang", "chunks": ["Ответ A"]}
                if "TURN_A_ACTIVE" in json.dumps(req.body, ensure_ascii=False)
                else {"kind": "ok", "chunks": ["Ответ B проскочил."]}
            )
            queued_a = rt.submit("TURN_A_ACTIVE")
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if ev.get("id") == queued_a["id"] and ev.get("type") == "chat.delta":
                    break
            assert rt.turn is not None and not rt.turn.done()

            _, release2 = _hold_event_loop(rt.loop)
            try:
                queued_b = rt.submit("TURN_B_ESCAPES")
                rt.cancel_dialogue()
            finally:
                release2.set()

            done_a = None
            done_b = None
            deadline = time.monotonic() + 3.0
            while done_a is None or done_b is None:
                rem = deadline - time.monotonic()
                assert rem > 0, f"Timed out waiting A/B completion: done_a={done_a}, done_b={done_b}"
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                if ev.get("id") == queued_a["id"] and ev.get("type") == "chat.done":
                    done_a = ev
                elif ev.get("id") == queued_b["id"] and ev.get("type") == "chat.done":
                    done_b = ev

            # Mode 3: submit(stale) followed immediately by DesktopAPI.new_conversation()
            # The old prompt must not reach the server or appear in the new conversation.
            sse.mode_fn = lambda req, idx: {"kind": "ok", "chunks": ["Устаревший ответ."]}
            old_thread = rt.services.thread_id
            _, release3 = _hold_event_loop(rt.loop)
            try:
                queued_stale = rt.submit("STALE_PROMPT_BEFORE_NEW_CHAT")
                assert api.new_conversation() is True
                new_thread = rt.services.thread_id
            finally:
                release3.set()
            done_stale = await collect_turn_done(ws, queued_stale["id"])

            return {
                "done1": done1,
                "done_a": done_a,
                "done_b": done_b,
                "old_thread": old_thread,
                "new_thread": new_thread,
                "done_stale": done_stale,
                "recent_after_new_chat": list(rt.services.recent.get("chat", [])),
            }

    res = asyncio.run(run_modes())

    assert res["done1"]["type"] == "chat.done"
    assert res["done1"]["cancelled"] is True
    assert res["done_a"]["cancelled"] is True
    assert res["done_b"]["type"] == "chat.done"
    assert res["done_b"]["cancelled"] is True
    assert res["old_thread"] != res["new_thread"]
    assert res["done_stale"]["type"] == "chat.done"
    assert res["done_stale"]["cancelled"] is True
    assert res["recent_after_new_chat"] == []
    assert len(sse.requests) == 1
    assert "TURN_A_ACTIVE" in json.dumps(sse.requests[0].body)
    assert sse.active_connections == 0


def test_runtime_submit_vs_cancel_dialogue_natural_race_rate_and_timings(
    runtime_harness: RuntimeHarness,
) -> None:
    """Measure unassisted back-to-back submit() -> cancel_dialogue() slip-through rate (N=30)."""
    rt = runtime_harness.rt
    sse = runtime_harness.sse
    sse.mode_fn = lambda req, idx: {"kind": "ok", "chunks": ["Ок."]}

    trials = 30
    slipped = 0
    cancelled = 0
    pair_call_ms: list[float] = []
    slipped_complete_ms: list[float] = []

    async def run_trials() -> None:
        nonlocal slipped, cancelled
        async with ws_connect(rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"

            for i in range(trials):
                t0 = time.perf_counter()
                queued = rt.submit(f"natural-race-{i}")
                rt.cancel_dialogue()
                pair_call_ms.append((time.perf_counter() - t0) * 1000.0)

                deadline = time.monotonic() + 3.0
                while True:
                    rem = deadline - time.monotonic()
                    assert rem > 0, f"Trial {i} timed out waiting terminal event"
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                    if ev.get("id") == queued["id"] and ev.get("type") == "chat.done":
                        if ev["cancelled"]:
                            cancelled += 1
                        else:
                            slipped += 1
                            slipped_complete_ms.append((time.perf_counter() - t0) * 1000.0)
                        break

    asyncio.run(run_trials())

    metrics = {
        "metric": "runtime_submit_vs_cancel_dialogue_natural_race",
        "conditions": "local 127.0.0.1 SSE, mock _wasapi, volume=0, unassisted caller-thread submit()+cancel_dialogue()",
        "n": trials,
        "slipped_errors": slipped,
        "cancelled_ok": cancelled,
        "error_rate_pct": round((slipped / trials) * 100.0, 2),
        "submit_plus_cancel_call_ms": _summarize_ms(pair_call_ms),
        "slipped_complete_ms": _summarize_ms(slipped_complete_ms) if slipped_complete_ms else None,
        "sse_requests_observed": len(sse.requests),
        "sse_active_connections": sse.active_connections,
    }
    print("\nS15_METRICS " + json.dumps(metrics, ensure_ascii=False))

    assert cancelled == trials
    assert slipped == 0
    assert sse.active_connections == 0


def test_runtime_submit_then_cancel_dialogue_must_not_slip_through(
    runtime_harness: RuntimeHarness,
) -> None:
    """Contract guard: queued submit() followed immediately by cancel_dialogue() must NOT execute."""
    rt = runtime_harness.rt
    sse = runtime_harness.sse
    sse.mode_fn = lambda req, idx: {"kind": "ok", "chunks": ["Не должен выполниться."]}
    before_reqs = len(sse.requests)

    async def exercise() -> dict[str, Any]:
        async with ws_connect(rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            _, release = _hold_event_loop(rt.loop)
            try:
                queued = rt.submit("Must be cancelled before running")
                rt.cancel_dialogue()
            finally:
                release.set()
            while True:
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                if ev.get("id") == queued["id"] and ev.get("type") == "chat.done":
                    return ev

    ev = asyncio.run(exercise())
    assert ev["cancelled"] is True
    assert len(sse.requests) == before_reqs


def test_cancelled_voice_and_stale_chat_finish_once_and_next_turn_runs(
    runtime_harness: RuntimeHarness,
) -> None:
    rt, sse = runtime_harness.rt, runtime_harness.sse
    sse.mode_fn = lambda req, idx: {"kind": "ok", "chunks": ["Новый ответ."]}

    async def exercise():
        async with ws_connect(rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"
            _, release = _hold_event_loop(rt.loop)
            try:
                stale = rt.submit("Старый запрос")["id"]
                rt.services.reset_thread()  # verify the stamp independently of cancellation
                voice = rt.submit("Отмени озвучку", speak_only=True)["id"]
                rt.cancel_dialogue()
                fresh = rt.submit("Новый запрос")["id"]
            finally:
                release.set()
            terminal = {}
            while fresh not in terminal:
                event = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                if event["type"] in ("chat.done", "voice.done"):
                    assert event["id"] not in terminal
                    terminal[event["id"]] = event["type"], event["cancelled"]
            assert terminal == {
                stale: ("chat.done", True), voice: ("voice.done", True), fresh: ("chat.done", False),
            }

    asyncio.run(exercise())
    assert len(sse.requests) == 1
    assert rt.services.recent["chat"] == [("Новый запрос", "Новый ответ.")]
    rt.close()
    rt.cancel_dialogue()
    with pytest.raises(RuntimeError, match="остановлено"):
        rt.submit("После закрытия")


# ---------------------------------------------------------------------------
# 4b. Race: MCPManager._get_session() vs MCPManager.aclose()
# ---------------------------------------------------------------------------


def test_mcp_get_session_vs_aclose_repro_leak_rate_and_timings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deterministically reproduce MCPManager._get_session() vs aclose() race across N=25 trials."""
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    trials = 25
    leaked_sessions = 0
    leaked_owner_tasks = 0
    leaked_transports = 0
    aclose_ms: list[float] = []

    async def run_trials() -> int:
        nonlocal leaked_sessions, leaked_owner_tasks, leaked_transports
        cfg = MCPServerConfig(
            allowed_tools=frozenset({"ping"}),
            transport="stdio",
            command=sys.executable,
            args=("-c", "pass"),
            connect_timeout_s=5.0,
            close_timeout_s=1.0,
        )
        for _ in range(trials):
            init_entered = asyncio.Event()
            init_release = asyncio.Event()
            mock_state = _install_mock_mcp_stdio(
                monkeypatch,
                init_entered=init_entered,
                init_release=init_release,
                spawn_dummy_child=False,
            )
            mgr = MCPManager({"slow": cfg})
            try:
                get_task = asyncio.create_task(mgr._get_session("slow"))
                await asyncio.wait_for(init_entered.wait(), timeout=2.0)

                # Close manager while _ManagedSession.start() is still in-flight!
                t0 = time.perf_counter()
                await asyncio.wait_for(mgr.aclose(), timeout=0.8)
                aclose_ms.append((time.perf_counter() - t0) * 1000.0)
                assert mock_state["active_transports"] == 0

                # Now let the slow initialize() finish
                init_release.set()
                with pytest.raises(MCPTransportError, match="closed"):
                    await asyncio.wait_for(get_task, timeout=2.0)
                assert not mgr._in_flight

                # Inspect leaked state right after aclose() + in-flight start() finished
                if mgr._closed and "slow" in mgr._sessions:
                    leaked_sessions += 1
                owner_tasks = [
                    t for t in asyncio.all_tasks() if t.get_name() == "mcp_session_slow" and not t.done()
                ]
                if owner_tasks:
                    leaked_owner_tasks += 1
                if mock_state["active_transports"] > 0:
                    leaked_transports += 1
            finally:
                # Explicit cleanup of leaked session so zero ResourceWarnings / pending tasks escape test
                init_release.set()
                for leaked in list(mgr._sessions.values()):
                    await leaked.close()
                mgr._sessions.clear()
                assert mock_state["active_transports"] == 0

        return len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])

    remaining_tasks = asyncio.run(run_trials())

    metrics = {
        "metric": "mcp_get_session_vs_aclose_race",
        "conditions": "ASTRA_OFFLINE=1, mocked slow stdio_client/ClientSession.initialize(), concurrent aclose()",
        "n": trials,
        "leaked_sessions": leaked_sessions,
        "leaked_owner_tasks": leaked_owner_tasks,
        "leaked_transports": leaked_transports,
        "error_rate_pct": round((leaked_sessions / trials) * 100.0, 2),
        "aclose_ms": _summarize_ms(aclose_ms),
        "remaining_tasks_after_cleanup": remaining_tasks,
    }
    print("\nS15_METRICS " + json.dumps(metrics, ensure_ascii=False))

    assert leaked_sessions == 0
    assert leaked_owner_tasks == 0
    assert leaked_transports == 0
    assert remaining_tasks == 0


def test_mcp_get_session_vs_aclose_reaps_dummy_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manager shutdown during initialization must reap its test child before returning."""
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    proc = psutil.Process()
    baseline_pids = {p.pid for p in proc.children(recursive=True)}

    async def exercise() -> dict[str, Any]:
        init_entered = asyncio.Event()
        init_release = asyncio.Event()
        mock_state = _install_mock_mcp_stdio(
            monkeypatch,
            init_entered=init_entered,
            init_release=init_release,
            spawn_dummy_child=True,
        )
        cfg = MCPServerConfig(
            allowed_tools=frozenset({"ping"}),
            transport="stdio",
            command=sys.executable,
            args=("-c", "pass"),
            connect_timeout_s=5.0,
            close_timeout_s=1.0,
        )
        mgr = MCPManager({"slow_proc": cfg})
        leaked_info: dict[str, Any] = {}
        try:
            get_task = asyncio.create_task(mgr._get_session("slow_proc"))
            await asyncio.wait_for(init_entered.wait(), timeout=5.0)

            await mgr.aclose()
            assert mock_state["procs"][0].returncode is not None
            init_release.set()
            with pytest.raises(MCPTransportError, match="closed"):
                await asyncio.wait_for(get_task, timeout=5.0)

            spawned_pid = mock_state["spawned_pids"][0]
            live_children = {p.pid for p in proc.children(recursive=True)} - baseline_pids
            owner_tasks = [
                t for t in asyncio.all_tasks() if t.get_name() == "mcp_session_slow_proc" and not t.done()
            ]
            leaked_info = {
                "mgr_closed": mgr._closed,
                "sessions_keys": list(mgr._sessions.keys()),
                "owner_task_alive": len(owner_tasks) == 1,
                "active_transports": mock_state["active_transports"],
                "orphan_child_alive": spawned_pid in live_children,
            }
        finally:
            init_release.set()
            for leaked in list(mgr._sessions.values()):
                await leaked.close()
            mgr._sessions.clear()
            for child_proc in mock_state["procs"]:
                if child_proc.returncode is None:
                    child_proc.terminate()
                await child_proc.wait()
            assert mock_state["active_transports"] == 0

        remaining_tasks = len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
        leaked_info["remaining_tasks_after_cleanup"] = remaining_tasks
        return leaked_info

    info = asyncio.run(exercise())
    assert info["mgr_closed"] is True
    assert info["sessions_keys"] == []
    assert info["owner_task_alive"] is False
    assert info["active_transports"] == 0
    assert info["orphan_child_alive"] is False
    assert info["remaining_tasks_after_cleanup"] == 0
    assert ({p.pid for p in proc.children(recursive=True)} - baseline_pids) == set()


def test_mcp_aclose_clean_benchmark_p50_p95(monkeypatch: pytest.MonkeyPatch) -> None:
    """Benchmark clean MCPManager.aclose() latency across N=30 open/close cycles with 0 leaks."""
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    cycles = 30
    aclose_ms: list[float] = []
    mock_state = _install_mock_mcp_stdio(monkeypatch, spawn_dummy_child=False)

    async def run_cycles() -> int:
        cfg = MCPServerConfig(
            allowed_tools=frozenset({"ping"}),
            transport="stdio",
            command=sys.executable,
            args=("-c", "pass"),
            connect_timeout_s=5.0,
            close_timeout_s=1.0,
        )
        for _ in range(cycles):
            mgr = MCPManager({"fast": cfg})
            session = await mgr._get_session("fast")
            assert session is not None
            assert mock_state["active_transports"] == 1

            t0 = time.perf_counter()
            await mgr.aclose()
            aclose_ms.append((time.perf_counter() - t0) * 1000.0)

            assert mgr._sessions == {}
            assert mock_state["active_transports"] == 0
            assert not [t for t in asyncio.all_tasks() if t.get_name().startswith("mcp_session_") and not t.done()]
        return len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])

    remaining_tasks = asyncio.run(run_cycles())
    metrics = {
        "metric": "mcp_aclose_clean_benchmark",
        "conditions": "ASTRA_OFFLINE=1, mocked stdio_client/ClientSession, sequential open->aclose",
        "n": cycles,
        "errors": 0,
        "error_rate_pct": 0.0,
        "aclose_ms": _summarize_ms(aclose_ms),
        "remaining_tasks": remaining_tasks,
        "active_transports": mock_state["active_transports"],
        "remaining_children": len(psutil.Process().children(recursive=True)),
    }
    print("\nS15_METRICS " + json.dumps(metrics, ensure_ascii=False))

    assert remaining_tasks == 0
    assert mock_state["active_transports"] == 0
    assert mock_state["entered_transports"] == cycles
    assert mock_state["exited_transports"] == cycles


def test_mcp_get_session_vs_aclose_must_not_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """Contract guard: in-flight _get_session() intersecting aclose() must close and leave 0 leaks."""
    monkeypatch.setenv("ASTRA_OFFLINE", "1")

    async def exercise() -> tuple[dict[str, Any], int, int]:
        init_entered = asyncio.Event()
        init_release = asyncio.Event()
        mock_state = _install_mock_mcp_stdio(
            monkeypatch,
            init_entered=init_entered,
            init_release=init_release,
            spawn_dummy_child=False,
        )
        cfg = MCPServerConfig(
            allowed_tools=frozenset({"ping"}),
            transport="stdio",
            command=sys.executable,
            args=("-c", "pass"),
            connect_timeout_s=5.0,
            close_timeout_s=1.0,
        )
        mgr = MCPManager({"slow": cfg})
        try:
            get_task = asyncio.create_task(mgr._get_session("slow"))
            await asyncio.wait_for(init_entered.wait(), timeout=2.0)

            aclose_task = asyncio.create_task(mgr.aclose())
            await asyncio.sleep(0.01)
            init_release.set()
            await asyncio.wait_for(aclose_task, timeout=2.0)
            with pytest.raises(MCPTransportError, match="closed"):
                await asyncio.wait_for(get_task, timeout=2.0)

            owner_tasks = [t for t in asyncio.all_tasks() if t.get_name() == "mcp_session_slow" and not t.done()]
            return dict(mgr._sessions), len(owner_tasks), mock_state["active_transports"]
        finally:
            init_release.set()
            for leaked in list(mgr._sessions.values()):
                await leaked.close()
            mgr._sessions.clear()

    sessions_after, owner_tasks_after, active_transports_after = asyncio.run(exercise())
    assert sessions_after == {}
    assert owner_tasks_after == 0
    assert active_transports_after == 0


def test_mcp_concurrent_close_with_anyio_and_waiting_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the real SDK ClientSession with memory streams, without an MCP server or shell."""
    import anyio

    async def exercise():
        entered = asyncio.Event()
        exited = asyncio.Event()

        @asynccontextmanager
        async def local_streams(_params, errlog=None):
            to_server, receive = anyio.create_memory_object_stream(1)
            send, from_server = anyio.create_memory_object_stream(1)
            async with to_server, receive, send, from_server, anyio.create_task_group() as group:
                async def consume_init():
                    await receive.receive()
                    entered.set()
                    await anyio.sleep_forever()
                group.start_soon(consume_init)
                try:
                    yield from_server, to_server
                finally:
                    group.cancel_scope.cancel()
                    exited.set()

        monkeypatch.setattr(mcp_stdio, "stdio_client", local_streams)
        cfg = MCPServerConfig(allowed_tools=frozenset({"ping"}), transport="stdio",
                              command=sys.executable, connect_timeout_s=5, close_timeout_s=2)
        manager = MCPManager({"memory": cfg})
        requests = [asyncio.create_task(manager._get_session("memory")) for _ in range(2)]
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(asyncio.gather(manager.aclose(), manager.aclose()), 1)
        results = await asyncio.gather(*requests, return_exceptions=True)
        assert all(isinstance(exc, MCPTransportError) for exc in results)
        assert exited.is_set()
        assert not manager._in_flight and not manager._sessions
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# 4c. Separate timeouts: CloudSession direct & AssistantServices fact check
# ---------------------------------------------------------------------------


def test_cloud_session_first_delta_timeout_ignores_large_delta_timeout_and_keepalives(
    sse_server: LoopbackSSEServer,
) -> None:
    """Delay before 1st non-empty token > first_delta_timeout_s triggers even with large delta_timeout_s."""
    sse_server.mode_fn = lambda req, idx: {
        "kind": "hang_before_first",
        "keepalives": 3,
        "keepalive_interval_s": 0.015,
    }

    async def exercise() -> tuple[float, dict[str, Any], int]:
        cloud = CloudSession(
            stream_fn=cloud_ai.stream,
            first_delta_timeout_s=0.07,
            delta_timeout_s=0.60,
        )
        try:
            t0 = time.perf_counter()
            with pytest.raises(CloudAIError) as exc_info:
                async with aclosing(
                    cloud.stream(
                        turn_id="s15-first-to",
                        thread_id="th-1",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=[{"role": "user", "content": "Жди первый токен"}],
                    )
                ) as stream:
                    async for _ in stream:
                        raise AssertionError("No non-empty delta should have been yielded")
            dt_ms = (time.perf_counter() - t0) * 1000.0
            assert exc_info.value.code == "timeout"
            st = cloud.stats("s15-first-to")
            assert cloud.active_turn_id is None
            assert len(cloud._closing_tasks) == 0
            await cloud.aclose()
        finally:
            await cloud.aclose()
        rem = len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
        return dt_ms, st, rem

    dt_ms, st, rem_tasks = asyncio.run(exercise())
    assert 50.0 <= dt_ms <= 350.0, f"Expected first_delta_timeout (~70ms), got {dt_ms:.1f}ms"
    assert st["status"] == "timeout"
    assert st["ttft_ms"] is None
    assert st["chunks"] == 0
    assert sse_server.closed_events[-1].wait(timeout=1.0)
    assert sse_server.active_connections == 0
    assert rem_tasks == 0
    assert _wait_no_active_sockets_for_port(sse_server.port, include_listen=False) == []


def test_cloud_session_inter_delta_timeout_after_slow_first_and_fast_second_delta(
    sse_server: LoopbackSSEServer,
) -> None:
    """Slow 1st delta (> delta_timeout_s, < first_delta_timeout_s) passes; stall before 3rd trips delta_timeout_s."""
    sse_server.mode_fn = lambda req, idx: {
        "kind": "chunks_then_hang",
        "first_delay_s": 0.13,
        "inter_delay_s": 0.01,
        "chunks": ["Привет, ", "это Астра."],
    }

    async def exercise() -> tuple[list[str], float, dict[str, Any], int]:
        cloud = CloudSession(
            stream_fn=cloud_ai.stream,
            first_delta_timeout_s=0.45,
            delta_timeout_s=0.06,
        )
        received: list[str] = []
        last_chunk_at = 0.0
        try:
            with pytest.raises(CloudAIError) as exc_info:
                async with aclosing(
                    cloud.stream(
                        turn_id="s15-inter-to",
                        thread_id="th-2",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=[{"role": "user", "content": "Стрим с паузой перед 3-й дельтой"}],
                    )
                ) as stream:
                    async for delta in stream:
                        received.append(delta)
                        last_chunk_at = time.perf_counter()
            stall_detect_ms = (time.perf_counter() - last_chunk_at) * 1000.0
            assert exc_info.value.code == "timeout"
            st = cloud.stats("s15-inter-to")
            assert cloud.active_turn_id is None
            assert len(cloud._closing_tasks) == 0
            await cloud.aclose()
        finally:
            await cloud.aclose()
        rem = len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
        return received, stall_detect_ms, st, rem

    received, stall_detect_ms, st, rem_tasks = asyncio.run(exercise())
    assert received == ["Привет, ", "это Астра."]
    assert 45.0 <= stall_detect_ms <= 300.0, f"Expected delta_timeout (~60ms), got {stall_detect_ms:.1f}ms"
    assert st["status"] == "timeout"
    assert st["ttft_ms"] is not None and st["ttft_ms"] >= 110.0
    assert st["chunks"] == 2
    assert sse_server.closed_events[-1].wait(timeout=1.0)
    assert sse_server.active_connections == 0
    assert rem_tasks == 0
    assert _wait_no_active_sockets_for_port(sse_server.port, include_listen=False) == []


@pytest.mark.parametrize("bad", [None, "", "nan", "inf", "0", "-1", "abc"])
def test_assistant_services_default_timeouts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad: str | None,
) -> None:
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    for key in ("ASTRA_CLOUD_FIRST_DELTA_TIMEOUT_S", "ASTRA_CLOUD_DELTA_TIMEOUT_S"):
        if bad is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, bad)

    services = AssistantServices(root=tmp_path)
    assert services.cloud._first_delta_timeout_s == 15.0
    assert services.cloud._delta_timeout_s == 8.0
    assert services.cloud._total_timeout_s == 180.0


def test_assistant_services_separates_first_and_inter_delta_timeouts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contract guard: AssistantServices should allow separate first_delta vs inter_delta timeouts."""
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_CLOUD_FIRST_DELTA_TIMEOUT_S", "12")
    monkeypatch.setenv("ASTRA_CLOUD_DELTA_TIMEOUT_S", "4")
    services = AssistantServices(root=tmp_path)
    assert services.cloud._first_delta_timeout_s == 12.0
    assert services.cloud._delta_timeout_s == 4.0
    override = AssistantServices(root=tmp_path, first_delta_timeout_s=2.5)
    assert override.cloud._first_delta_timeout_s == 2.5
    assert override.cloud._delta_timeout_s == 4.0
    override = AssistantServices(root=tmp_path, delta_timeout_s=0.75)
    assert override.cloud._first_delta_timeout_s == 12.0
    assert override.cloud._delta_timeout_s == 0.75
    for invalid in (False, 0, -1, math.nan, math.inf):
        with pytest.raises(ValueError):
            AssistantServices(root=tmp_path, delta_timeout_s=invalid)


# ---------------------------------------------------------------------------
# 4d. p50 / p95 latency benchmarks (N >= 20..30) and resource leak counters
# ---------------------------------------------------------------------------


def test_benchmark_cloud_ttft_inter_delta_cancel_and_timeouts_p50_p95(
    sse_server: LoopbackSSEServer,
) -> None:
    """Measure p50/p95 for TTFT (N=30), inter-delta (N=60), CloudSession.cancel (N=30),
    first_delta_timeout_s (N=20), and delta_timeout_s (N=20) on local loopback SSE.
    """
    n_stream = 30
    n_cancel = 30
    n_timeout = 20

    async def run_benchmarks() -> dict[str, Any]:
        # 1. TTFT (N=30) + inter-delta latency (N=60 across 30 3-chunk turns)
        sse_server.mode_fn = lambda req, idx: {
            "kind": "ok",
            "chunks": ["Привет! ", "Это Астра. ", "Готово."],
        }
        ttft_samples: list[float] = []
        inter_delta_samples: list[float] = []
        cloud_ok = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
        try:
            for i in range(n_stream):
                tid = f"bench-ok-{i}"
                prev_at: float | None = None
                chunks_seen: list[str] = []
                async with aclosing(
                    cloud_ok.stream(
                        turn_id=tid,
                        thread_id="bench-th",
                        provider="openai",
                        model="gpt-4.1",
                        key=TEST_KEY,
                        messages=[{"role": "user", "content": f"Вопрос {i}"}],
                    )
                ) as stream:
                    async for delta in stream:
                        now = time.perf_counter()
                        if prev_at is not None:
                            inter_delta_samples.append((now - prev_at) * 1000.0)
                        prev_at = now
                        chunks_seen.append(delta)
                assert "".join(chunks_seen) == "Привет! Это Астра. Готово."
                st = cloud_ok.stats(tid)
                assert st["status"] == "ok"
                assert st["ttft_ms"] is not None
                ttft_samples.append(float(st["ttft_ms"]))
        finally:
            await cloud_ok.aclose()

        # 2. CloudSession.cancel() latency on live loopback SSE stream (N=30)
        sse_server.mode_fn = lambda req, idx: (
            {"kind": "hang_before_first"} if idx % 2 == 0 else {"kind": "chunks_then_hang", "chunks": ["Начало"]}
        )
        cancel_wall_samples: list[float] = []
        cancel_stat_samples: list[float] = []
        cloud_cancel = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=5.0, delta_timeout_s=5.0)
        try:
            for i in range(n_cancel):
                tid = f"bench-cancel-{i}"
                sse_server.request_seen.clear()

                async def _consume(turn_id: str) -> None:
                    async with aclosing(
                        cloud_cancel.stream(
                            turn_id=turn_id,
                            thread_id="bench-th",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=[{"role": "user", "content": f"Отмени {turn_id}"}],
                        )
                    ) as stream:
                        async for _ in stream:
                            pass

                consumer = asyncio.create_task(_consume(tid))
                assert await asyncio.to_thread(sse_server.request_seen.wait, 2.0)
                t0 = time.perf_counter()
                cancelled_ok = await cloud_cancel.cancel(tid)
                cancel_wall_samples.append((time.perf_counter() - t0) * 1000.0)
                assert cancelled_ok is True
                with pytest.raises(asyncio.CancelledError):
                    await consumer
                assert await asyncio.to_thread(sse_server.closed_events[-1].wait, 1.0)
                st = cloud_cancel.stats(tid)
                assert st["status"] == "cancelled"
                assert st["cancel_ms"] is not None
                cancel_stat_samples.append(float(st["cancel_ms"]))
        finally:
            await cloud_cancel.aclose()

        # 3. first_delta_timeout_s = 50 ms trigger latency (N=20)
        sse_server.mode_fn = lambda req, idx: {"kind": "hang_before_first"}
        first_to_samples: list[float] = []
        cloud_fto = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=0.05, delta_timeout_s=0.50)
        try:
            for i in range(n_timeout):
                tid = f"bench-fto-{i}"
                t0 = time.perf_counter()
                with pytest.raises(CloudAIError) as exc_info:
                    async with aclosing(
                        cloud_fto.stream(
                            turn_id=tid,
                            thread_id="bench-th",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=[{"role": "user", "content": f"Таймаут1 {i}"}],
                        )
                    ) as stream:
                        async for _ in stream:
                            pass
                first_to_samples.append((time.perf_counter() - t0) * 1000.0)
                assert exc_info.value.code == "timeout"
                assert await asyncio.to_thread(sse_server.closed_events[-1].wait, 1.0)
                st = cloud_fto.stats(tid)
                assert st["status"] == "timeout" and st["ttft_ms"] is None and st["chunks"] == 0
        finally:
            await cloud_fto.aclose()

        # 4. delta_timeout_s = 50 ms trigger latency after fast 1st delta (N=20)
        sse_server.mode_fn = lambda req, idx: {"kind": "chunks_then_hang", "chunks": ["Первая"]}
        delta_to_samples: list[float] = []
        cloud_dto = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=0.50, delta_timeout_s=0.05)
        try:
            for i in range(n_timeout):
                tid = f"bench-dto-{i}"
                first_at = 0.0
                with pytest.raises(CloudAIError) as exc_info:
                    async with aclosing(
                        cloud_dto.stream(
                            turn_id=tid,
                            thread_id="bench-th",
                            provider="openai",
                            model="gpt-4.1",
                            key=TEST_KEY,
                            messages=[{"role": "user", "content": f"Таймаут2 {i}"}],
                        )
                    ) as stream:
                        async for _ in stream:
                            first_at = time.perf_counter()
                delta_to_samples.append((time.perf_counter() - first_at) * 1000.0)
                assert exc_info.value.code == "timeout"
                assert await asyncio.to_thread(sse_server.closed_events[-1].wait, 1.0)
                st = cloud_dto.stats(tid)
                assert st["status"] == "timeout" and st["ttft_ms"] is not None and st["chunks"] == 1
        finally:
            await cloud_dto.aclose()

        remaining_tasks = len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])
        return {
            "metric": "cloud_session_benchmarks",
            "conditions": "local 127.0.0.1 HTTP/SSE (no TLS/WAN), CloudSession->cloud_ai->aiohttp, fixture key",
            "errors": 0,
            "error_rate_pct": 0.0,
            "ttft_ms": _summarize_ms(ttft_samples),
            "inter_delta_ms": _summarize_ms(inter_delta_samples),
            "cloud_cancel_wall_ms": _summarize_ms(cancel_wall_samples),
            "cloud_cancel_stat_ms": _summarize_ms(cancel_stat_samples),
            "first_delta_timeout_50ms_trigger_ms": _summarize_ms(first_to_samples),
            "delta_timeout_50ms_trigger_ms": _summarize_ms(delta_to_samples),
            "remaining_tasks": remaining_tasks,
            "sse_active_connections": sse_server.active_connections,
            "sse_max_concurrent_connections": sse_server.max_concurrent_connections,
        }

    metrics = asyncio.run(run_benchmarks())
    leaked_sse_sockets = _wait_no_active_sockets_for_port(sse_server.port, include_listen=False)
    metrics["leaked_sse_sockets"] = len(leaked_sse_sockets)
    metrics["remaining_children"] = len(psutil.Process().children(recursive=True))
    print("\nS15_METRICS " + json.dumps(metrics, ensure_ascii=False))

    assert metrics["remaining_tasks"] == 0
    assert metrics["sse_active_connections"] == 0
    assert metrics["sse_max_concurrent_connections"] == 1
    assert metrics["leaked_sse_sockets"] == 0
    assert metrics["remaining_children"] == 0
    assert 40.0 <= metrics["first_delta_timeout_50ms_trigger_ms"]["p50_ms"] <= 200.0
    assert 40.0 <= metrics["delta_timeout_50ms_trigger_ms"]["p50_ms"] <= 200.0


def test_benchmark_runtime_cancel_dialogue_p50_p95(runtime_harness: RuntimeHarness) -> None:
    """Measure end-to-end Runtime.cancel_dialogue() latency on active cloud SSE turns (N=25)."""
    rt = runtime_harness.rt
    sse = runtime_harness.sse
    sse.mode_fn = lambda req, idx: {"kind": "chunks_then_hang", "chunks": ["Начало"]}

    trials = 25
    ws_cancel_ms: list[float] = []
    cloud_cancel_ms: list[float] = []

    async def run_cancels() -> int:
        async with ws_connect(rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 3.0))["type"] == "ready"

            for i in range(trials):
                tid = f"rt-cancel-{i}"
                await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": tid, "mode": "chat", "text": f"Отмена {i}"}))
                # Wait for first delta so rt.turn is guaranteed active on loop before cancel_dialogue()
                while True:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                    if ev.get("id") == tid and ev.get("type") == "chat.delta":
                        break

                t0 = time.perf_counter()
                rt.cancel_dialogue()
                while True:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), 3.0))
                    if ev.get("id") == tid and ev.get("type") == "chat.done":
                        assert ev["cancelled"] is True
                        ws_cancel_ms.append((time.perf_counter() - t0) * 1000.0)
                        break

                st = rt.services.cloud.stats(tid)
                assert st["status"] == "cancelled"
                assert await asyncio.to_thread(sse.closed_events[-1].wait, 1.0)
                if st["cancel_ms"] is not None:
                    cloud_cancel_ms.append(float(st["cancel_ms"]))

        return len([t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()])

    rem_client_tasks = asyncio.run(run_cancels())
    rt_port = int(urlsplit(rt.url).port or 0)
    rt_loop = rt.loop
    rt.close()
    gc.collect()

    rt_leaked_conns = _wait_no_active_sockets_for_port(rt_port, include_listen=True)
    sse_leaked_conns = _wait_no_active_sockets_for_port(sse.port, include_listen=False)
    rem_children = psutil.Process().children(recursive=True)

    metrics = {
        "metric": "runtime_cancel_dialogue_benchmark",
        "conditions": "local 127.0.0.1 SSE, full Runtime+Pipeline+CloudSession, mock _wasapi, volume=0, active turn on loop",
        "n": trials,
        "errors": 0,
        "error_rate_pct": 0.0,
        "ws_cancel_to_done_ms": _summarize_ms(ws_cancel_ms),
        "cloud_session_cancel_ms": _summarize_ms(cloud_cancel_ms),
        "remaining_client_tasks": rem_client_tasks,
        "remaining_rt_tasks": len(rt.tasks),
        "remaining_cloud_closing_tasks": len(rt.services.cloud._closing_tasks),
        "sse_active_connections": sse.active_connections,
        "leaked_rt_sockets": len(rt_leaked_conns),
        "leaked_sse_sockets": len(sse_leaked_conns),
        "remaining_children": len(rem_children),
    }
    print("\nS15_METRICS " + json.dumps(metrics, ensure_ascii=False))

    assert not rt.thread.is_alive()
    assert rt_loop.is_closed()
    assert rem_client_tasks == 0
    assert len(rt.tasks) == 0
    assert len(rt.services.cloud._closing_tasks) == 0
    assert sse.active_connections == 0
    assert rt_leaked_conns == []
    assert sse_leaked_conns == []
    assert rem_children == []

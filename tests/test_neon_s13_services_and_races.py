"""Sprint 1.3 QA suite: services, provider switching, MCP bridge, memory/volume/mic, and races.

Strict QA invariants:
- Loopback-only sys.addaudithook (127.0.0.1 / ::1 / localhost only).
- Isolated tmp_path for config, desktop.json, DPAPI keys, SQLite memory, and search folders.
- Mocked portable_core._wasapi, sounddevice, and os.startfile (never touches host devices/apps/files).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time
from typing import Any
from unittest.mock import Mock, patch

from aiohttp import web
from mcp import types as mcp_types
from mcp.server.lowlevel import Server
import psutil
import pytest
import uvicorn
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import cloud_ai, desktop_api, portable_core, voice_access
from astra_assistant.app.assistant_services import AssistantError, AssistantServices, EXAMPLE
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.providers.memory import SQLiteMemory
from astra_assistant.app.runtime import Runtime

_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden in S1.3 QA: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden in S1.3 QA: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True


@pytest.fixture(autouse=True)
def _isolate_env_and_profile(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(_APP_CONFIG_MOD, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(voice_access, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    monkeypatch.delenv("ASTRA_ALLOW_CLOUD", raising=False)
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)


class _DualMockWasapi:
    fail_input_for_device: str | None = None
    opened: list[tuple[str, int, str]] = []
    outputs: list["_DualMockWasapi"] = []

    def __init__(self, direction: str, rate: int, device_name: str = ""):
        self.direction = direction
        self.samplerate = rate
        self.device_name = device_name
        self.pcm = bytearray()
        self.closed = False
        _DualMockWasapi.opened.append((direction, rate, device_name))
        if direction == "output":
            _DualMockWasapi.outputs.append(self)
        elif direction == "input":
            if _DualMockWasapi.fail_input_for_device and device_name == _DualMockWasapi.fail_input_for_device:
                raise OSError(f"Simulated WASAPI open failure for {device_name}")

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        self.pcm.extend(pcm)

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        self.closed = True

    def read(self, frames: int):
        time.sleep(0.01)
        return b"\x00" * (frames * 2), False


@contextmanager
def _threaded_loopback_mcp_server():
    """Run real MCP streamable_http server on a dedicated background thread so sync DesktopAPI.mcp_request runs safely."""
    call_counter: dict[str, int] = {}
    ready_evt = threading.Event()
    holder: dict[str, Any] = {}

    async def _on_list_tools(_ctx: Any, _params: mcp_types.PaginatedRequestParams | None) -> mcp_types.ListToolsResult:
        return mcp_types.ListToolsResult(
            tools=[
                mcp_types.Tool(
                    name="add",
                    description="Add two ints",
                    input_schema={
                        "type": "object",
                        "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                        "required": ["a", "b"],
                        "additionalProperties": False,
                    },
                ),
                mcp_types.Tool(
                    name="ping",
                    description="Zero-arg healthcheck",
                    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                ),
                mcp_types.Tool(
                    name="blocked_tool",
                    description="Not in allowlist",
                    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                ),
            ]
        )

    async def _on_call_tool(_ctx: Any, params: mcp_types.CallToolRequestParams) -> mcp_types.CallToolResult:
        name = params.name
        args = params.arguments or {}
        call_counter[name] = call_counter.get(name, 0) + 1
        if name == "add":
            val = str(int(args["a"]) + int(args["b"]))
            return mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text=val)], is_error=False)
        if name == "ping":
            return mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text="pong")], is_error=False)
        return mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text="bad")], is_error=True)

    def _serve_thread():
        async def _main():
            srv = Server("neon-s13-mcp", version="1.0.0", on_list_tools=_on_list_tools, on_call_tool=_on_call_tool)
            asgi = srv.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(32)
            sock.setblocking(False)
            port = sock.getsockname()[1]
            cfg = uvicorn.Config(asgi, host="127.0.0.1", port=port, log_level="critical", lifespan="on")
            uv = uvicorn.Server(cfg)
            uv.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            holder["loop"] = asyncio.get_running_loop()
            holder["uv"] = uv
            holder["url"] = f"http://127.0.0.1:{port}/mcp"
            task = asyncio.create_task(uv.serve(sockets=[sock]))
            deadline = time.monotonic() + 5.0
            while not uv.started:
                if task.done():
                    task.result()
                if time.monotonic() > deadline:
                    raise TimeoutError("MCP server did not start")
                await asyncio.sleep(0.02)
            ready_evt.set()
            try:
                await task
            finally:
                try:
                    sock.close()
                except OSError:
                    pass

        asyncio.run(_main())

    th = threading.Thread(target=_serve_thread, daemon=True)
    th.start()
    assert ready_evt.wait(timeout=8.0), "Threaded loopback MCP server timed out on startup"
    try:
        yield {"url": holder["url"], "calls": call_counter}
    finally:
        uv = holder.get("uv")
        loop = holder.get("loop")
        if uv and loop and loop.is_running():
            loop.call_soon_threadsafe(setattr, uv, "should_exit", True)
        th.join(timeout=5.0)


# ---------------------------------------------------------------------------
# 1. Local (provider='none') <-> Cloud switching, legacy migration, avatar & mic rollback
# ---------------------------------------------------------------------------

def test_provider_switching_legacy_migration_and_avatar_api(tmp_path, monkeypatch):
    # Legacy desktop.json with provider="local" must gracefully reset to provider="none", model=""
    (tmp_path / "desktop.json").write_text(
        json.dumps({
            "profile": {
                "name": "Михаил", "city": "Москва", "persona": "", "provider": "local",
                "model": "qwen3-0.6b", "volume": 90, "microphone": "", "memory": True,
                "web": False, "auto_city": False, "mcp_url": "", "mcp_tools": "", "folder": "",
            },
            "commands": [EXAMPLE],
            "avatar": "2d",
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    with patch.object(portable_core, "_wasapi", _DualMockWasapi):
        rt = Runtime(None, lambda *_: None)
        api = desktop_api.DesktopAPI()
        api._runtime = rt
        rt.start()
        try:
            prof = api.get_profile()
            assert prof["provider"] == "none" and prof["model"] == ""
            assert api.get_avatar()["model"] == "kujira"

            # Selecting cloud provider WITHOUT key must fail
            bad = api.save_profile(dict(rt.services.profile, provider="openai", model="gpt-4o-mini"))
            assert "error" in bad

            # Adding key allows switching to cloud, clearing/preserving recent properly on new_conversation()
            assert api.set_ai_key("openai", "sk_test_s13_switch_001")["keys"]["openai"] is True
            ok = api.save_profile(dict(rt.services.profile, provider="openai", model="gpt-4o-mini"))
            assert ok == {"ok": True}
            rt.services.remember_turn("chat", "hi", "hello")
            assert "chat" in rt.services.recent
            assert api.new_conversation() is True
            assert rt.services.recent == {}

            # Switching back to provider='none' clears recent and works locally offline/online
            back = api.save_profile(dict(rt.services.profile, provider="none", model=""))
            assert back == {"ok": True}
            assert rt.services.profile["provider"] == "none"

            # Avatar get & gesture validation (set_avatar has DEF-S13-06 tested separately)
            assert api.get_avatar()["model"] == "kujira"
            api.avatar_gesture("happy", "wave")
            with pytest.raises(ValueError):
                api.avatar_gesture("invalid_mood", "wave")
        finally:
            rt.close()


def test_microphone_switch_failure_rolls_back_cleanly(tmp_path, monkeypatch):
    import sounddevice as sd

    _DualMockWasapi.fail_input_for_device = "BrokenUSB"
    _DualMockWasapi.opened.clear()

    with (
        patch.object(sd, "query_hostapis", return_value=[{"name": "Windows WASAPI", "devices": [0, 1]}]),
        patch.object(sd, "query_devices", return_value=[
            {"name": "GoodMic", "max_input_channels": 1},
            {"name": "BrokenUSB", "max_input_channels": 1},
        ]),
        patch.object(portable_core, "_wasapi", _DualMockWasapi),
    ):
        rt = Runtime(None, lambda *_: None)
        api = desktop_api.DesktopAPI()
        api._runtime = rt
        rt.services.save(profile=dict(rt.services.profile, microphone="GoodMic"))
        rt.core.microphone = "GoodMic"
        rt.start()
        try:
            assert rt.capture(True) is True
            assert rt.core.capture_running() is True

            # Selecting BrokenUSB stops GoodMic, fails opening BrokenUSB, and rolls back to GoodMic
            res = api.save_profile(dict(rt.services.profile, microphone="BrokenUSB"))
            assert "error" in res
            assert rt.services.profile["microphone"] == "GoodMic"
            assert rt.core.microphone == "GoodMic"
            assert rt.core.capture_running() is True
        finally:
            _DualMockWasapi.fail_input_for_device = None
            rt.capture(False)
            rt.close()


# ---------------------------------------------------------------------------
# 2. memory=False skips SQLite, volume=0 / 50 PCM gain, AssistantServices.tools & open_source
# ---------------------------------------------------------------------------

def test_memory_disabled_skips_sqlite_and_volume_controls_pcm(tmp_path):
    called_cloud = []

    async def fake_stream(provider, model, key, messages):
        called_cloud.append(messages)
        yield "Тест ответа памяти и громкости."

    # Probe memory directly first to seed one prior row that MUST NOT be recalled when memory=False
    async def _run():
        mem = SQLiteMemory(tmp_path / "memory.sqlite")
        await mem.add("Секретный факт 7788", "user")

        with patch.object(portable_core, "_wasapi", _DualMockWasapi), patch.object(cloud_ai, "stream", fake_stream):
            rt = Runtime(None, lambda *_: None)
            rt.services.keys.change("openai", True, "sk_test_s13_volmem", False)

            async def fixed_tts(text, emotion, voice):
                yield PcmChunk(struct.pack("<40h", *([20000] * 40)), 24000)

            rt.pipeline.tts.synthesize_stream = fixed_tts
            rt.start()
            try:
                async def _send_and_wait(msg: dict):
                    async def _do():
                        prev = rt.turn
                        rt.handle(msg, b"")
                        assert rt.turn is not None and rt.turn is not prev
                        return await rt.turn

                    return await asyncio.wait_for(
                        asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_do(), rt.loop)),
                        timeout=15.0,
                    )

                # 1) memory=False, volume=0 -> no SQLite context passed (seeded '7788' absent), no SQLite write, no PCM emitted
                rt.services.save(profile=dict(rt.services.profile, provider="openai", model="gpt-4o-mini", memory=False, volume=0))
                t0 = await _send_and_wait({"type": "chat.send", "id": "m0", "mode": "chat", "text": "Что ты знаешь про Секретный факт"})
                assert t0.status == "text_only"
                assert "7788" not in json.dumps(called_cloud[-1], ensure_ascii=False)
                assert rt.services.recent == {}
                assert await mem.search("ответа", "user") == []

                # 2) volume=50 -> PCM scaled by 50% (20000 -> 10000)
                _DualMockWasapi.outputs.clear()
                rt.services.save(profile=dict(rt.services.profile, volume=50))
                t1 = await _send_and_wait({"type": "speak", "id": "v50", "text": "Громкость"})
                assert t1.status == "ok"
                samples = struct.unpack(f"<{len(_DualMockWasapi.outputs[-1].pcm)//2}h", bytes(_DualMockWasapi.outputs[-1].pcm))
                assert all(s == 10000 for s in samples)
            finally:
                rt.close()

    asyncio.run(_run())


def test_assistant_services_tools_and_open_source_guardrails(tmp_path, monkeypatch):
    svc = AssistantServices(root=tmp_path)
    search_dir = tmp_path / "docs"
    search_dir.mkdir()
    (search_dir / "отчёт_астры.txt").write_text("ok", encoding="utf-8")
    svc.save(profile=dict(svc.profile, folder=str(search_dir), web=True))

    async def wiki_handler(request: web.Request) -> web.Response:
        return web.json_response({"query": {"search": [{"title": "Омск", "pageid": 10, "snippet": "<b>Город</b>"}]}})

    async def _run():
        mem = SQLiteMemory(tmp_path / "tools_mem.sqlite")
        emitted = []

        def emit(kind, **data):
            emitted.append((kind, data))

        # 1) find_files within folder
        r_file = await svc.tools("Астра, найди файл отчёт", emit, mem, "user")
        assert r_file and "отчёт_астры.txt" in r_file[1]

        # 2) "запомни ..." writes when memory=True and refuses when memory=False
        r_mem = await svc.tools("Астра, запомни мой проект называется Астра", emit, mem, "user")
        assert r_mem == ("Запомнила.", "")
        assert await mem.search("проект", "user")

        svc.save(profile=dict(svc.profile, memory=False))
        assert await svc.tools("Астра, запомни пароль 1234", emit, mem, "user") == ("Память отключена.", "")

        # 3) "найди в интернете ..." via loopback Wiki emits chat.sources
        app = web.Application()
        app.router.add_get("/w/api.php", wiki_handler)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            monkeypatch.setattr(cloud_ai, "_WIKI", f"http://127.0.0.1:{port}/w/api.php")
            r_web = await svc.tools("Астра, найди в интернете Омск", emit, mem, "user")
            assert r_web == ("Город", "")
            assert any(k == "chat.sources" and d["items"][0]["title"] == "Омск" for k, d in emitted)
        finally:
            await runner.cleanup()

        # 4) Offline blocks web search
        monkeypatch.setenv("ASTRA_OFFLINE", "1")
        with pytest.raises(AssistantError):
            await svc.tools("Астра, загугли Python", emit, mem, "user")

    asyncio.run(_run())

    # Restore online env after checking offline search gate inside _run()
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)

    # DesktopAPI.open_source mocks os.startfile, allows http(s) online & web=True, rejects file:// & offline
    opened = []
    api = desktop_api.DesktopAPI()
    api._runtime = Mock(services=svc)
    with patch.object(os, "startfile", lambda u: opened.append(u), create=True):
        assert api.open_source("https://127.0.0.1/help") is True
        assert api.open_source("file:///C:/Windows/System32/calc.exe") is False
        assert api.open_source("javascript:alert(1)") is False
        monkeypatch.setenv("ASTRA_OFFLINE", "1")
        assert api.open_source("https://127.0.0.1/blocked") is False
    assert opened == ["https://127.0.0.1/help"]


# ---------------------------------------------------------------------------
# 3. DesktopAPI.mcp_request over real loopback streamable_http + mic burst cleanup
# ---------------------------------------------------------------------------

def test_desktop_api_mcp_request_loopback_allowlist_and_offline_guard(tmp_path, monkeypatch):
    with _threaded_loopback_mcp_server() as srv, patch.object(portable_core, "_wasapi", _DualMockWasapi):
        rt = Runtime(None, lambda *_: None)
        api = desktop_api.DesktopAPI()
        api._runtime = rt
        rt.services.save(profile=dict(rt.services.profile, mcp_url=srv["url"], mcp_tools="add, ping", web=False))

        # 1) Loopback MCP list_tools works even with web=False
        listed = api.mcp_request()
        assert "result" in listed and "add" in listed["result"] and "blocked_tool" not in listed["result"]

        # 2) Allowlisted tool with explicit dict works
        added = api.mcp_request("add", {"a": 20, "b": 22})
        assert "42" in json.loads(added["result"])["content"][0]["text"]

        # 3) Non-allowlisted tool & schema violation rejected cleanly without crashing bridge
        assert "error" in api.mcp_request("blocked_tool", {})
        assert "error" in api.mcp_request("add", {"a": 1})

        # 4) Remote MCP refused when web=False or ASTRA_OFFLINE=1
        rt.services.save(profile=dict(rt.services.profile, mcp_url="https://example.invalid/mcp", web=False))
        rem = api.mcp_request("add", {"a": 1, "b": 2})
        assert rem == {"error": "Для удалённого MCP разрешите интернет."}


def test_rapid_microphone_toggle_burst_and_close_leaves_zero_children():
    proc = psutil.Process()
    before = {c.pid for c in proc.children(recursive=True)}

    with patch.object(portable_core, "_wasapi", _DualMockWasapi):
        rt = Runtime(None, lambda *_: None)
        rt.start()
        try:
            for _ in range(5):
                assert rt.capture(True) is True, f"capture(True) failed: {rt.capture_error!r}"
                assert rt.capture(False) is True, f"capture(False) failed: {rt.capture_error!r}"
            assert rt.capture(True) is True, f"final capture(True) failed: {rt.capture_error!r}"
        finally:
            rt.close()
        assert not rt.core.capture_running()
        assert rt.local.process is None
        after = [c for c in proc.children(recursive=True) if c.pid not in before]
        assert after == []


# ---------------------------------------------------------------------------
# 4. Sprint 1.3 Defects (DEF-S13-01, DEF-S13-03, DEF-S13-04)
# ---------------------------------------------------------------------------

def test_s13_defect_shutdown_microphone_race_must_not_leave_orphan_capture_thread():
    """DEF-S13-01 [P1] (app/runtime.py:195-228): capture(True) during/after close() leaks live capture thread."""
    with patch.object(portable_core, "_wasapi", _DualMockWasapi):
        rt = Runtime(None, lambda *_: None)
        rt.start()
        rt.close()
        try:
            started = rt.capture(True)
            assert started is False
            assert rt.core.capture_running() is False, (
                f"DEF-S13-01: capture(True) returned False (error={rt.capture_error!r}) "
                "yet left PortableCore capture thread running!"
            )
        finally:
            rt.core.stop_audio_capture()


def test_s13_defect_mcp_request_zero_arg_tool_with_default_arguments_none():
    """DEF-S13-03 [P2] (app/desktop_api.py:122-144): mcp_request('ping') sends arguments=None -> MCPValidationError."""
    with _threaded_loopback_mcp_server() as srv, patch.object(portable_core, "_wasapi", _DualMockWasapi):
        rt = Runtime(None, lambda *_: None)
        api = desktop_api.DesktopAPI()
        api._runtime = rt
        rt.services.save(profile=dict(rt.services.profile, mcp_url=srv["url"], mcp_tools="ping", web=False))

        res = api.mcp_request("ping")
        assert "result" in res and "pong" in res["result"], (
            f"DEF-S13-03: zero-arg mcp_request('ping') failed due to arguments=None: {res!r}"
        )


def test_s13_defect_deleted_search_folder_on_restart_must_not_wipe_commands(tmp_path):
    """DEF-S13-04 [P2] (app/assistant_services.py:168-177,191-192): deleting configured search folder wipes all commands on restart."""
    missing_dir = tmp_path / "external_drive_folder"
    missing_dir.mkdir()
    svc = AssistantServices(root=tmp_path)
    custom_cmd = {"phrase": "старт тест", "action": "say", "target": "Команда сохранена", "enabled": True}
    svc.save(profile=dict(svc.profile, folder=str(missing_dir)), commands=[custom_cmd])
    assert "старт тест" in svc.commands

    # Folder disappears externally (unmounted USB/deleted dir) before next app startup
    missing_dir.rmdir()
    restarted = AssistantServices(root=tmp_path)
    assert "старт тест" in restarted.commands, (
        f"DEF-S13-04: disappearing folder wiped saved desktop.json commands on restart: commands={restarted.commands!r}"
    )


def test_s13_defect_set_avatar_crashes_on_duplicate_kind_kwarg():
    """DEF-S13-06 [P1] (app/desktop_api.py:17-21): set_avatar passes **{'kind': ...} to Pipeline.emit(kind, **payload)."""
    with patch.object(portable_core, "_wasapi", _DualMockWasapi):
        rt = Runtime(None, lambda *_: None)
        api = desktop_api.DesktopAPI()
        api._runtime = rt
        rt.start()
        try:
            res = api.set_avatar("2d")
            assert res["kind"] == "2.5d" and res["model"] == "kujira"
        finally:
            rt.close()

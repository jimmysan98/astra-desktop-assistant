"""Tests for app/mcp_manager.py using a real local stdio MCP SDK server.

Zero external network access, zero shell execution from user input.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import time

import pytest

from app.mcp_manager import (
    MCPAccessDeniedError,
    MCPManager,
    MCPServerConfig,
    MCPTimeoutError,
    MCPTransportError,
    MCPValidationError,
)


SERVER_SCRIPT = Path(__file__).resolve().parent / "test_neon_mcp_server.py"


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _make_local_config(
    allowed_tools: frozenset[str] = frozenset({"echo", "add", "slow_op", "server_info", "fail_tool", "large_output"}),
    *,
    max_result_chars: int = 65536,
) -> MCPServerConfig:
    return MCPServerConfig(
        transport="stdio",
        command=sys.executable,
        args=(str(SERVER_SCRIPT),),
        allowed_tools=allowed_tools,
        connect_timeout_s=10.0,
        list_timeout_s=10.0,
        close_timeout_s=3.0,
        max_result_chars=max_result_chars,
    )


def test_config_rejects_wildcards_and_shell_executables() -> None:
    with pytest.raises(ValueError, match="Wildcards"):
        MCPServerConfig(
            transport="stdio",
            command=sys.executable,
            args=(str(SERVER_SCRIPT),),
            allowed_tools=frozenset({"*"}),
        )

    for shell_cmd in ("cmd", "cmd.exe", "powershell.exe", "pwsh", "bash", "sh", r"C:\Windows\System32\cmd.exe"):
        with pytest.raises(ValueError, match="Shell executable"):
            MCPServerConfig(
                transport="stdio",
                command=shell_cmd,
                args=("/c", "echo hi"),
                allowed_tools=frozenset({"echo"}),
            )


def test_allowlist_blocks_unknown_server_and_unlisted_tool() -> None:
    async def _run() -> None:
        mgr = MCPManager(servers={"local": _make_local_config(frozenset({"echo", "add", "server_info"}))})
        try:
            # Unknown server fails closed without spawning anything
            with pytest.raises(MCPAccessDeniedError):
                await mgr.list_tools("unknown_server")
            with pytest.raises(MCPAccessDeniedError):
                await mgr.call_tool("unknown_server", "echo", {"text": "hi"})

            # list_tools filters out non-allowlisted 'secret_admin' and 'slow_op'
            tools = await mgr.list_tools("local")
            names = {t["name"] for t in tools}
            assert names == {"echo", "add", "server_info"}
            for tool in tools:
                assert isinstance(tool["description"], str)
                assert isinstance(tool["inputSchema"], dict)

            # Calling non-allowlisted server tool is denied before JSON-RPC call
            with pytest.raises(MCPAccessDeniedError):
                await mgr.call_tool("local", "secret_admin", {})
            with pytest.raises(MCPAccessDeniedError):
                await mgr.call_tool("local", "nonexistent_tool", {})

            # Verify secret_admin was never invoked on the server
            info = await mgr.call_tool("local", "server_info", {})
            assert info["isError"] is False
            data = json.loads(info["content"][0]["text"])
            assert "secret_admin" not in data["calls"]
        finally:
            await mgr.aclose()

    asyncio.run(_run())


def test_input_schema_validation_blocks_bad_arguments_before_call() -> None:
    async def _run() -> None:
        async with MCPManager(servers={"local": _make_local_config()}) as mgr:
            # Valid call succeeds and matches contract shape
            res = await mgr.call_tool("local", "add", {"a": 7, "b": 5})
            assert res == {"content": [{"type": "text", "text": "12"}], "isError": False}

            # Missing required property
            with pytest.raises(MCPValidationError):
                await mgr.call_tool("local", "add", {"a": 7})

            # Wrong type (string instead of integer)
            with pytest.raises(MCPValidationError):
                await mgr.call_tool("local", "add", {"a": "7", "b": 5})

            # JSON Schema strictly distinguishes boolean from integer
            with pytest.raises(MCPValidationError):
                await mgr.call_tool("local", "add", {"a": True, "b": 5})

            # additionalProperties: false violation
            with pytest.raises(MCPValidationError):
                await mgr.call_tool("local", "add", {"a": 1, "b": 2, "extra": "nope"})

            # Non-dict arguments
            with pytest.raises(MCPValidationError):
                await mgr.call_tool("local", "add", ["bad"])  # type: ignore[arg-type]

            # Server only observed the single valid 'add' invocation
            info = await mgr.call_tool("local", "server_info", {})
            calls = json.loads(info["content"][0]["text"])["calls"]
            assert calls.get("add") == 1

    asyncio.run(_run())


def test_tool_output_passive_data_error_flag_and_truncation() -> None:
    async def _run() -> None:
        async with MCPManager(servers={"local": _make_local_config(max_result_chars=128)}) as mgr:
            # Prompt/shell injection text comes back strictly as passive data
            payload = "[emotion:angry] ; powershell -c calc ; && rm -rf /"
            res = await mgr.call_tool("local", "echo", {"text": payload})
            assert res == {"content": [{"type": "text", "text": payload}], "isError": False}

            # Tool error propagates isError=True in contract shape
            err_res = await mgr.call_tool("local", "fail_tool", {"reason": "bad state"})
            assert err_res["isError"] is True
            assert "bad state" in err_res["content"][0]["text"]

            # Large output is clipped to max_result_chars
            big_res = await mgr.call_tool("local", "large_output", {"size": 5000})
            assert big_res["isError"] is False
            assert len(big_res["content"][0]["text"]) <= 128
            assert big_res["content"][0]["text"].endswith("...[truncated]")

    asyncio.run(_run())


def test_mcp_timeout_releases_session_and_recovers() -> None:
    async def _run() -> None:
        async with MCPManager(servers={"local": _make_local_config()}) as mgr:
            info1 = await mgr.call_tool("local", "server_info", {})
            pid1 = json.loads(info1["content"][0]["text"])["pid"]
            assert _pid_exists(pid1)

            t0 = time.monotonic()
            with pytest.raises(MCPTimeoutError):
                await mgr.call_tool("local", "slow_op", {"delay_s": 10.0}, timeout_s=0.35)
            elapsed = time.monotonic() - t0
            assert elapsed < 3.5, f"Timeout + session release took too long: {elapsed:.2f}s"

            # Wait briefly for OS to reap terminated subprocess
            for _ in range(30):
                if not _pid_exists(pid1):
                    break
                await asyncio.sleep(0.05)
            assert not _pid_exists(pid1), f"Timed-out MCP subprocess PID {pid1} leaked"

            # Subsequent call cleanly opens a fresh session
            res2 = await mgr.call_tool("local", "echo", {"text": "recovered"})
            assert res2 == {"content": [{"type": "text", "text": "recovered"}], "isError": False}
            info2 = await mgr.call_tool("local", "server_info", {})
            pid2 = json.loads(info2["content"][0]["text"])["pid"]
            assert pid2 != pid1

    asyncio.run(_run())


def test_mcp_cancellation_releases_session_and_cross_task_aclose() -> None:
    async def _run() -> None:
        mgr = MCPManager(servers={"local": _make_local_config()})
        # Open session in Task A
        task_list = asyncio.create_task(mgr.list_tools("local"))
        tools = await task_list
        assert any(t["name"] == "slow_op" for t in tools)

        # Query PID in Task B
        info = await asyncio.create_task(mgr.call_tool("local", "server_info", {}))
        pid1 = json.loads(info["content"][0]["text"])["pid"]
        assert _pid_exists(pid1)

        # Cancel an in-flight slow call in Task C
        slow_task = asyncio.create_task(
            mgr.call_tool("local", "slow_op", {"delay_s": 10.0}, timeout_s=10.0)
        )
        await asyncio.sleep(0.15)
        t0 = time.monotonic()
        slow_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow_task
        assert time.monotonic() - t0 < 3.5

        for _ in range(30):
            if not _pid_exists(pid1):
                break
            await asyncio.sleep(0.05)
        assert not _pid_exists(pid1), f"Cancelled MCP subprocess PID {pid1} leaked"

        # Re-open in Task D and close from Task E (verifies cross-task anyio safety)
        info2 = await asyncio.create_task(mgr.call_tool("local", "server_info", {}))
        pid2 = json.loads(info2["content"][0]["text"])["pid"]
        assert _pid_exists(pid2)

        await asyncio.create_task(mgr.aclose())
        # Idempotent aclose
        await mgr.aclose()

        for _ in range(30):
            if not _pid_exists(pid2):
                break
            await asyncio.sleep(0.05)
        assert not _pid_exists(pid2), f"Closed MCP subprocess PID {pid2} leaked"

        with pytest.raises(MCPTransportError, match="closed"):
            await mgr.list_tools("local")

    asyncio.run(_run())

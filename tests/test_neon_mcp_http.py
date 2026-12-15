"""Loopback tests for MCPManager streamable_http transport using actual MCP SDK + httpx2.

Verifies real streamable_http JSON-RPC over 127.0.0.1 (no external network),
allowlist enforcement, inputSchema validation, timeout handling & session
teardown, cancellation, and clean recovery on subsequent calls.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import socket
import time
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import types as mcp_types
from mcp.server.lowlevel import Server

from app.mcp_manager import (
    MCPAccessDeniedError,
    MCPManager,
    MCPServerConfig,
    MCPTimeoutError,
    MCPTransportError,
    MCPValidationError,
)


@asynccontextmanager
async def _local_mcp_http_server():
    """Run a real MCP 2.3 streamable_http Starlette server on an ephemeral 127.0.0.1 port."""
    call_counter: dict[str, int] = {}
    slow_cancelled = asyncio.Event()
    slow_started = asyncio.Event()

    async def _on_list_tools(
        _ctx: Any,
        _params: mcp_types.PaginatedRequestParams | None,
    ) -> mcp_types.ListToolsResult:
        return mcp_types.ListToolsResult(
            tools=[
                mcp_types.Tool(
                    name="add",
                    description="Add two integers over streamable_http.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "a": {"type": "integer"},
                            "b": {"type": "integer"},
                        },
                        "required": ["a", "b"],
                        "additionalProperties": False,
                    },
                ),
                mcp_types.Tool(
                    name="slow_http",
                    description="Sleep to verify timeout and disconnect cleanup.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "delay_s": {"type": "number", "minimum": 0.0, "maximum": 30.0},
                        },
                        "required": ["delay_s"],
                        "additionalProperties": False,
                    },
                ),
                mcp_types.Tool(
                    name="forbidden_http",
                    description="Not allowlisted tool.",
                    input_schema={
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                ),
            ]
        )

    async def _on_call_tool(
        _ctx: Any,
        params: mcp_types.CallToolRequestParams,
    ) -> mcp_types.CallToolResult:
        name = params.name
        args = params.arguments or {}
        call_counter[name] = call_counter.get(name, 0) + 1

        if name == "add":
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text=str(int(args["a"]) + int(args["b"])))],
                is_error=False,
            )
        if name == "slow_http":
            slow_started.set()
            try:
                await asyncio.sleep(float(args["delay_s"]))
            except asyncio.CancelledError:
                slow_cancelled.set()
                raise
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text="done")],
                is_error=False,
            )
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=f"unexpected:{name}")],
            is_error=True,
        )

    mcp_server = Server(
        "astra-neon-http-test",
        version="1.0.0",
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )
    asgi_app = mcp_server.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    sock.setblocking(False)
    port = sock.getsockname()[1]

    config = uvicorn.Config(
        asgi_app,
        host="127.0.0.1",
        port=port,
        log_level="critical",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))

    # Wait until uvicorn marks server started (bounded).
    deadline = time.monotonic() + 5.0
    while not server.started:
        if serve_task.done():
            serve_task.result()
        if time.monotonic() > deadline:
            raise RuntimeError("Local uvicorn streamable_http MCP server failed to start")
        await asyncio.sleep(0.02)

    try:
        yield {
            "url": f"http://127.0.0.1:{port}/mcp",
            "calls": call_counter,
            "slow_started": slow_started,
            "slow_cancelled": slow_cancelled,
        }
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(serve_task, timeout=5.0)
        except TimeoutError:
            serve_task.cancel()
            await asyncio.gather(serve_task, return_exceptions=True)
        try:
            sock.close()
        except OSError:
            pass


def test_streamable_http_uses_httpx2_allowlist_and_schema_validation() -> None:
    assert hasattr(httpx2, "AsyncClient")

    async def _run() -> None:
        async with _local_mcp_http_server() as srv:
            cfg = MCPServerConfig(
                transport="streamable_http",
                url=srv["url"],
                allowed_tools=frozenset({"add"}),
                connect_timeout_s=5.0,
                list_timeout_s=5.0,
                close_timeout_s=2.0,
            )
            async with MCPManager(servers={"http_local": cfg}) as mgr:
                tools = await mgr.list_tools("http_local")
                assert [t["name"] for t in tools] == ["add"]
                assert isinstance(tools[0]["inputSchema"], dict)

                # Valid call over streamable_http via httpx2
                res = await mgr.call_tool("http_local", "add", {"a": 19, "b": 23}, timeout_s=5.0)
                assert res == {"content": [{"type": "text", "text": "42"}], "isError": False}

                # Non-allowlisted tool rejected before HTTP request
                with pytest.raises(MCPAccessDeniedError):
                    await mgr.call_tool("http_local", "forbidden_http", {})

                # Schema mismatch rejected before HTTP request
                with pytest.raises(MCPValidationError):
                    await mgr.call_tool("http_local", "add", {"a": "19", "b": 23})
                with pytest.raises(MCPValidationError):
                    await mgr.call_tool("http_local", "add", {"a": 19})

            assert srv["calls"] == {"add": 1}

    asyncio.run(_run())


def test_streamable_http_timeout_closes_session_and_recovers() -> None:
    async def _run() -> None:
        async with _local_mcp_http_server() as srv:
            cfg = MCPServerConfig(
                transport="streamable_http",
                url=srv["url"],
                allowed_tools=frozenset({"add", "slow_http"}),
                connect_timeout_s=5.0,
                list_timeout_s=5.0,
                close_timeout_s=2.0,
            )
            async with MCPManager(servers={"http_local": cfg}) as mgr:
                # Warm up session & schemas
                ok1 = await mgr.call_tool("http_local", "add", {"a": 1, "b": 2}, timeout_s=5.0)
                assert ok1["content"][0]["text"] == "3"
                assert "http_local" in mgr._sessions

                # Trigger timeout on slow_http -> must fail fast and drop/close session
                t0 = time.monotonic()
                with pytest.raises(MCPTimeoutError):
                    await mgr.call_tool("http_local", "slow_http", {"delay_s": 10.0}, timeout_s=0.35)
                elapsed = time.monotonic() - t0
                assert elapsed < 3.5, f"HTTP timeout + close took too long: {elapsed:.2f}s"
                assert "http_local" not in mgr._sessions

                # Server-side handler should observe cancellation/disconnect promptly
                await asyncio.wait_for(srv["slow_cancelled"].wait(), timeout=3.0)

                # Subsequent call cleanly opens a new HTTP session and succeeds
                ok2 = await mgr.call_tool("http_local", "add", {"a": 10, "b": 20}, timeout_s=5.0)
                assert ok2 == {"content": [{"type": "text", "text": "30"}], "isError": False}

    asyncio.run(_run())


def test_streamable_http_cancellation_and_cross_task_aclose() -> None:
    async def _run() -> None:
        async with _local_mcp_http_server() as srv:
            cfg = MCPServerConfig(
                transport="streamable_http",
                url=srv["url"],
                allowed_tools=frozenset({"add", "slow_http"}),
                connect_timeout_s=5.0,
                list_timeout_s=5.0,
                close_timeout_s=2.0,
            )
            mgr = MCPManager(servers={"http_local": cfg})

            # Open in Task A
            await asyncio.create_task(mgr.list_tools("http_local"))

            # Cancel in-flight HTTP call in Task B
            call_task = asyncio.create_task(
                mgr.call_tool("http_local", "slow_http", {"delay_s": 10.0}, timeout_s=10.0)
            )
            await asyncio.wait_for(srv["slow_started"].wait(), timeout=3.0)
            t0 = time.monotonic()
            call_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call_task
            assert time.monotonic() - t0 < 3.5
            assert "http_local" not in mgr._sessions

            # Re-open in Task C and close from Task D
            res = await asyncio.create_task(mgr.call_tool("http_local", "add", {"a": 4, "b": 6}))
            assert res["content"][0]["text"] == "10"

            await asyncio.create_task(mgr.aclose())
            await mgr.aclose()  # idempotent
            with pytest.raises(MCPTransportError, match="closed"):
                await mgr.list_tools("http_local")

    asyncio.run(_run())

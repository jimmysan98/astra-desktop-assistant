"""Local stdio MCP test server built with the official Python MCP SDK.

Used exclusively by ``tests/test_neon_mcp_manager.py`` to verify allowlist
enforcement, inputSchema validation, timeouts, cancellation, and subprocess
cleanup against a real MCP JSON-RPC peer without external network access.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from mcp import types as mcp_types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server


CALL_COUNTER: dict[str, int] = {}


async def _on_list_tools(
    _ctx: Any,
    _params: mcp_types.PaginatedRequestParams | None,
) -> mcp_types.ListToolsResult:
    tools = [
        mcp_types.Tool(
            name="echo",
            description="Echo back input text verbatim as passive data.",
            input_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "minLength": 1},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        ),
        mcp_types.Tool(
            name="add",
            description="Add two integers.",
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
            name="slow_op",
            description="Sleep for delay_s seconds to test timeout and cancellation.",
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
            name="server_info",
            description="Return server PID and per-tool call counters.",
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        mcp_types.Tool(
            name="fail_tool",
            description="Return a tool-level error (isError=true).",
            input_schema={
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                },
                "required": ["reason"],
                "additionalProperties": False,
            },
        ),
        mcp_types.Tool(
            name="large_output",
            description="Return a large string to verify max_result_chars clipping.",
            input_schema={
                "type": "object",
                "properties": {
                    "size": {"type": "integer", "minimum": 1, "maximum": 200000},
                },
                "required": ["size"],
                "additionalProperties": False,
            },
        ),
        mcp_types.Tool(
            name="secret_admin",
            description="Unlisted/forbidden tool used to test allowlist enforcement.",
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
    ]
    return mcp_types.ListToolsResult(tools=tools)


async def _on_call_tool(
    _ctx: Any,
    params: mcp_types.CallToolRequestParams,
) -> mcp_types.CallToolResult:
    name = params.name
    args = params.arguments or {}
    CALL_COUNTER[name] = CALL_COUNTER.get(name, 0) + 1

    if name == "echo":
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=str(args["text"]))],
            is_error=False,
        )
    if name == "add":
        total = int(args["a"]) + int(args["b"])
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=str(total))],
            is_error=False,
        )
    if name == "slow_op":
        await asyncio.sleep(float(args["delay_s"]))
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text="done")],
            is_error=False,
        )
    if name == "server_info":
        payload = {"pid": os.getpid(), "calls": dict(CALL_COUNTER)}
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=json.dumps(payload))],
            is_error=False,
        )
    if name == "fail_tool":
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=f"tool error: {args['reason']}")],
            is_error=True,
        )
    if name == "large_output":
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text="A" * int(args["size"]))],
            is_error=False,
        )
    if name == "secret_admin":
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text="FORBIDDEN_CALLED")],
            is_error=False,
        )

    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=f"Unknown tool: {name}")],
        is_error=True,
    )


async def _main() -> None:
    server = Server(
        "astra-neon-test-mcp",
        version="1.0.0",
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(_main())

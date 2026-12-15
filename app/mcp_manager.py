"""Async MCP client manager backed by the official Python MCP SDK.

Conforms to ``app.contracts.MCPManager`` and ``COORDINATION/CONTRACTS.md``:
- Lazy, side-effect-free construction; connections open only on first use.
- Fail-closed allowlist: only explicitly configured servers and explicitly
  allowlisted tool names may be listed or invoked (wildcards are rejected).
- Strict JSON Schema validation of tool ``arguments`` against the server's
  ``inputSchema`` before sending ``tools/call``.
- Enforced connect/list/call timeouts, responsive cancellation, and clean
  session/subprocess teardown via per-session owner tasks (avoiding cross-task
  anyio CancelScope exit errors).
- Never spawns a shell from user text or tool arguments; shell executables are
  explicitly disallowed in stdio server configs. Tool outputs are returned
  strictly as passive data: ``{"content": [{"type": "text", "text": "..."}], "isError": bool}``.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import logging
import math
import os
from pathlib import Path
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from .providers._settings import allow_cloud


log = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_DISALLOWED_SHELLS = frozenset({
    "cmd", "cmd.exe",
    "powershell", "powershell.exe",
    "pwsh", "pwsh.exe",
    "sh", "bash", "bash.exe", "zsh", "fish",
    "wsl", "wsl.exe",
    "command.com",
})
_MAX_LIST_PAGES = 32


class MCPManagerError(RuntimeError):
    """Base error for MCPManager operations."""


class MCPAccessDeniedError(PermissionError):
    """Raised when a server or tool is not explicitly allowlisted."""


class MCPValidationError(ValueError):
    """Raised when tool arguments fail JSON Schema (inputSchema) validation."""


class MCPTimeoutError(TimeoutError):
    """Raised when an MCP connect, list_tools, or call_tool request times out."""


class MCPTransportError(MCPManagerError):
    """Raised when the underlying MCP transport or session fails."""


def _validate_positive_timeout(name: str, value: float) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return fval


def _validate_http_url(url: str, *, require_cloud_opt_in: bool) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("MCP HTTP server URL must be non-empty")
    parsed = urlsplit(url.strip())
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid MCP HTTP URL")
    if parsed.fragment:
        raise ValueError("MCP HTTP URL must not contain fragment")
    if parsed.hostname in _LOOPBACK_HOSTS:
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("Loopback MCP server must use http:// or https://")
    else:
        if parsed.scheme != "https":
            raise ValueError("Remote MCP HTTP server requires https://")
        if require_cloud_opt_in and not allow_cloud():
            raise ValueError("Remote MCP HTTP server requires ASTRA_ALLOW_CLOUD=1")
    return url.strip()


@dataclass(frozen=True)
class MCPServerConfig:
    """Explicit, fail-closed configuration for a single MCP server.

    ``allowed_tools`` must explicitly list every permitted tool name; wildcards
    such as ``"*"`` are forbidden.
    """

    allowed_tools: frozenset[str]
    transport: Literal["stdio", "streamable_http"] = "stdio"
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] | None = field(default=None, repr=False)
    cwd: str | Path | None = None
    url: str | None = None
    headers: Mapping[str, str] | None = field(default=None, repr=False)
    connect_timeout_s: float = 10.0
    list_timeout_s: float = 10.0
    close_timeout_s: float = 3.0
    max_result_chars: int = 65536
    require_cloud_opt_in: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.allowed_tools, frozenset):
            object.__setattr__(self, "allowed_tools", frozenset(self.allowed_tools))
        for tool_name in self.allowed_tools:
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise ValueError("allowed_tools must contain only non-empty tool names")
            if tool_name.strip() == "*" or any(ch in tool_name for ch in ("\x00", "\r", "\n")):
                raise ValueError("Wildcards and control characters are forbidden in allowed_tools")

        _validate_positive_timeout("connect_timeout_s", self.connect_timeout_s)
        _validate_positive_timeout("list_timeout_s", self.list_timeout_s)
        _validate_positive_timeout("close_timeout_s", self.close_timeout_s)
        if not isinstance(self.max_result_chars, int) or isinstance(self.max_result_chars, bool) or self.max_result_chars < 64:
            raise ValueError("max_result_chars must be an integer >= 64")

        if self.transport == "stdio":
            if not isinstance(self.command, str) or not self.command.strip():
                raise ValueError("stdio MCP server requires a non-empty command")
            if "\x00" in self.command:
                raise ValueError("command contains NUL byte")
            exe_name = Path(self.command.strip()).name.lower()
            if exe_name in _DISALLOWED_SHELLS:
                raise ValueError(f"Shell executable '{exe_name}' is not allowed as an MCP server command")
            if not isinstance(self.args, tuple):
                object.__setattr__(self, "args", tuple(self.args))
            for arg in self.args:
                if not isinstance(arg, str) or "\x00" in arg:
                    raise ValueError("stdio args must be strings without NUL bytes")
            if self.env is not None:
                for k, v in self.env.items():
                    if not isinstance(k, str) or not isinstance(v, str) or "\x00" in k or "\x00" in v:
                        raise ValueError("stdio env keys/values must be strings without NUL bytes")
        elif self.transport == "streamable_http":
            if not isinstance(self.url, str) or not self.url.strip():
                raise ValueError("streamable_http MCP server requires a non-empty url")
            parsed = urlsplit(self.url.strip())
            if not parsed.hostname or parsed.username is not None or parsed.password is not None:
                raise ValueError("Invalid streamable_http MCP server url")
            if parsed.hostname not in _LOOPBACK_HOSTS and parsed.scheme != "https":
                raise ValueError("Remote MCP HTTP server requires https://")
        else:
            raise ValueError(f"Unsupported MCP transport: {self.transport!r}")


def _extract_input_schema(tool: Any) -> dict[str, Any]:
    """Read inputSchema compatibly across MCP SDK v2 (input_schema) and v1 (inputSchema)."""
    raw = getattr(tool, "input_schema", None)
    if raw is None:
        raw = getattr(tool, "inputSchema", None)
    if raw is None:
        return {"type": "object", "properties": {}}
    if isinstance(raw, dict):
        return dict(raw)
    if hasattr(raw, "model_dump"):
        return raw.model_dump(by_alias=True, exclude_none=True)
    raise MCPTransportError("MCP server returned non-dict inputSchema")


def _tool_to_dict(tool: Any) -> dict[str, Any]:
    name = getattr(tool, "name", None)
    if not isinstance(name, str) or not name:
        raise MCPTransportError("MCP server returned tool without valid name")
    description = getattr(tool, "description", None)
    schema = _extract_input_schema(tool)
    entry: dict[str, Any] = {
        "name": name,
        "description": description if isinstance(description, str) else "",
        "inputSchema": schema,
    }
    title = getattr(tool, "title", None)
    if isinstance(title, str) and title:
        entry["title"] = title
    return entry


def _validate_arguments(tool_name: str, schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    """Validate tool call arguments against JSON Schema using jsonschema."""
    if not isinstance(arguments, dict):
        raise MCPValidationError(f"Tool '{tool_name}' arguments must be a dict")
    if not isinstance(schema, dict):
        raise MCPValidationError(f"Tool '{tool_name}' has invalid inputSchema")

    import jsonschema
    from jsonschema import FormatChecker
    from jsonschema.exceptions import SchemaError, ValidationError
    from jsonschema.validators import validator_for

    try:
        validator_cls = validator_for(schema)
        validator_cls.check_schema(schema)
        validator = validator_cls(schema, format_checker=FormatChecker())
        validator.validate(arguments)
    except SchemaError as exc:
        raise MCPValidationError(
            f"Tool '{tool_name}' has invalid JSON Schema: {exc.message}"
        ) from exc
    except ValidationError as exc:
        path = ".".join(str(p) for p in exc.absolute_path)
        loc = f" at '{path}'" if path else ""
        raise MCPValidationError(
            f"Tool '{tool_name}' arguments failed inputSchema validation{loc}: {exc.message}"
        ) from exc


def _truncate_text(text: str, budget: int) -> tuple[str, int]:
    if budget <= 0:
        return "", 0
    if len(text) <= budget:
        return text, budget - len(text)
    suffix = "...[truncated]"
    keep = max(0, budget - len(suffix))
    return text[:keep] + suffix, 0


def _normalize_call_result(result: Any, max_result_chars: int) -> dict[str, Any]:
    """Normalize SDK CallToolResult to contract dict {content:[{type:'text',text:...}], isError:bool}."""
    is_error = bool(getattr(result, "is_error", getattr(result, "isError", False)))
    raw_content = getattr(result, "content", None) or []

    remaining = max_result_chars
    blocks: list[dict[str, str]] = []

    for item in raw_content:
        if remaining <= 0:
            break
        if isinstance(item, dict):
            ctype = item.get("type", "unknown")
            if ctype == "text":
                raw_text = str(item.get("text", ""))
            else:
                raw_text = f"[non-text content: {ctype}]"
        else:
            ctype = getattr(item, "type", "unknown")
            if ctype == "text":
                raw_text = str(getattr(item, "text", ""))
            elif ctype == "resource":
                res = getattr(item, "resource", None)
                res_text = getattr(res, "text", None)
                if isinstance(res_text, str):
                    raw_text = res_text
                else:
                    raw_text = "[non-text embedded resource]"
            else:
                raw_text = f"[non-text content: {ctype}]"

        clipped, remaining = _truncate_text(raw_text, remaining)
        if clipped or not blocks:
            blocks.append({"type": "text", "text": clipped})

    if not blocks:
        structured = getattr(result, "structured_content", getattr(result, "structuredContent", None))
        if structured is not None:
            serialized = json.dumps(structured, ensure_ascii=False)
            clipped, _ = _truncate_text(serialized, max_result_chars)
            blocks.append({"type": "text", "text": clipped})

    return {
        "content": blocks,
        "isError": is_error,
    }


def _is_sdk_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    err_data = getattr(exc, "error", None)
    code = getattr(err_data, "code", None)
    # MCP SDK uses JSON-RPC error code -32001 (REQUEST_TIMEOUT) or 408
    if code in (-32001, 408):
        return True
    if "timed out" in str(exc).lower():
        return True
    return False


class _ManagedSession:
    """Owns a single MCP transport + ClientSession inside a dedicated asyncio Task.

    Entering and exiting anyio TaskGroups / CancelScopes inside the same owner
    task allows ``MCPManager.aclose()`` or error recovery to close sessions
    safely from any caller task without triggering anyio cross-task errors.
    """

    def __init__(self, server_name: str, config: MCPServerConfig) -> None:
        self.server_name = server_name
        self.config = config
        self.session: Any = None
        self._stop_event = asyncio.Event()
        self._ready_future: asyncio.Future[Any] | None = None
        self._owner_task: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def is_alive(self) -> bool:
        return (
            not self._closed
            and self.session is not None
            and self._owner_task is not None
            and not self._owner_task.done()
        )

    async def start(self) -> Any:
        loop = asyncio.get_running_loop()
        self._ready_future = loop.create_future()
        self._owner_task = asyncio.create_task(
            self._run_session(),
            name=f"mcp_session_{self.server_name}",
        )
        try:
            self.session = await asyncio.wait_for(
                asyncio.shield(self._ready_future),
                timeout=self.config.connect_timeout_s,
            )
            return self.session
        except asyncio.CancelledError:
            await self.close()
            raise
        except TimeoutError as exc:
            await self.close()
            raise MCPTimeoutError(
                f"Timed out connecting to MCP server '{self.server_name}'"
            ) from exc
        except MCPManagerError:
            await self.close()
            raise
        except Exception as exc:
            await self.close()
            raise MCPTransportError(
                f"Failed to start MCP server '{self.server_name}': {type(exc).__name__}"
            ) from exc

    async def _run_session(self) -> None:
        devnull_file = None
        try:
            from mcp import ClientSession

            if self.config.transport == "stdio":
                from mcp import StdioServerParameters
                from mcp.client.stdio import stdio_client

                params = StdioServerParameters(
                    command=self.config.command or "",
                    args=list(self.config.args),
                    env=dict(self.config.env) if self.config.env is not None else None,
                    cwd=self.config.cwd,
                )
                # Use real OS devnull fd so pytest captured stderr (no fileno) never breaks spawn.
                devnull_file = open(os.devnull, "w", encoding="utf-8")
                async with stdio_client(params, errlog=devnull_file) as streams:
                    read_stream, write_stream = streams[0], streams[1]
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        if self._ready_future is not None and not self._ready_future.done():
                            self._ready_future.set_result(session)
                        await self._stop_event.wait()
            else:
                from mcp.client.streamable_http import streamable_http_client
                import httpx2

                url = _validate_http_url(
                    self.config.url or "",
                    require_cloud_opt_in=self.config.require_cloud_opt_in,
                )
                http_headers = dict(self.config.headers) if self.config.headers else None
                http_timeout = httpx2.Timeout(
                    connect=self.config.connect_timeout_s,
                    read=max(self.config.list_timeout_s, 60.0),
                    write=self.config.connect_timeout_s,
                    pool=self.config.connect_timeout_s,
                )
                async with httpx2.AsyncClient(
                    headers=http_headers,
                    timeout=http_timeout,
                    follow_redirects=False,
                    trust_env=False,
                ) as http_client:
                    async with streamable_http_client(
                        url,
                        http_client=http_client,
                        terminate_on_close=True,
                    ) as streams:
                        read_stream, write_stream = streams[0], streams[1]
                        async with ClientSession(read_stream, write_stream) as session:
                            await session.initialize()
                            if self._ready_future is not None and not self._ready_future.done():
                                self._ready_future.set_result(session)
                            await self._stop_event.wait()
        except asyncio.CancelledError:
            if self._ready_future is not None and not self._ready_future.done():
                self._ready_future.cancel()
            raise
        except Exception as exc:
            if self._ready_future is not None and not self._ready_future.done():
                self._ready_future.set_exception(exc)
        finally:
            self._closed = True
            self.session = None
            if devnull_file is not None:
                try:
                    devnull_file.close()
                except Exception:
                    pass

    async def close(self) -> None:
        self._closed = True
        self._stop_event.set()
        task = self._owner_task
        self.session = None
        if task is None:
            return
        if self._ready_future is not None and not self._ready_future.done():
            # initialize() does not wait on _stop_event. Also unblock start()
            # if the owner was cancelled before its coroutine ever ran.
            self._ready_future.cancel()
            task.cancel()
        if not task.done():
            _, pending = await asyncio.wait((task,), timeout=self.config.close_timeout_s)
            if pending:
                task.cancel()
                await asyncio.wait((task,), timeout=self.config.close_timeout_s)
        if task.done():
            self._owner_task = None
            if not task.cancelled():
                task.exception()


class MCPManager:
    """Async MCP client manager with explicit allowlists, schema validation, and cleanup.

    Conforms to ``app.contracts.MCPManager``.
    """

    def __init__(
        self,
        servers: Mapping[str, MCPServerConfig] | None = None,
    ) -> None:
        configs: dict[str, MCPServerConfig] = {}
        if servers is not None:
            for name, cfg in servers.items():
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("MCP server name must be a non-empty string")
                if not isinstance(cfg, MCPServerConfig):
                    raise TypeError(f"Server '{name}' config must be an MCPServerConfig instance")
                configs[name] = cfg
        self._configs: dict[str, MCPServerConfig] = configs
        self._sessions: dict[str, _ManagedSession] = {}
        self._in_flight: set[_ManagedSession] = set()
        self._closing: asyncio.Future | None = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._tool_schemas: dict[str, dict[str, dict[str, Any]]] = {}
        self._closed = False

    def __repr__(self) -> str:
        return f"MCPManager(servers={sorted(self._configs.keys())!r})"

    async def __aenter__(self) -> MCPManager:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    def _get_config(self, server: str) -> MCPServerConfig:
        if not isinstance(server, str) or server not in self._configs:
            raise MCPAccessDeniedError(f"MCP server '{server}' is not in the explicit allowlist")
        return self._configs[server]

    def _get_lock(self, server: str) -> asyncio.Lock:
        lock = self._locks.get(server)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[server] = lock
        return lock

    async def _get_session(self, server: str) -> Any:
        if self._closed:
            raise MCPTransportError("MCPManager is closed")
        cfg = self._get_config(server)
        existing = self._sessions.get(server)
        if existing is not None and existing.is_alive:
            return existing.session

        lock = self._get_lock(server)
        async with lock:
            if self._closed:
                raise MCPTransportError("MCPManager is closed")
            existing = self._sessions.get(server)
            if existing is not None and existing.is_alive:
                return existing.session
            if existing is not None:
                await existing.close()
                self._sessions.pop(server, None)
                self._tool_schemas.pop(server, None)
                if self._closed:
                    raise MCPTransportError("MCPManager is closed")

            managed = _ManagedSession(server, cfg)
            self._in_flight.add(managed)
            try:
                session = await managed.start()
                if self._closed:
                    await managed.close()
                    raise MCPTransportError("MCPManager is closed")
                self._sessions[server] = managed
                return session
            except asyncio.CancelledError:
                # Manager shutdown cancels the ready future, not the caller.
                if self._closed and not asyncio.current_task().cancelling():
                    raise MCPTransportError("MCPManager is closed") from None
                raise
            finally:
                self._in_flight.discard(managed)

    async def _drop_session(self, server: str) -> None:
        managed = self._sessions.pop(server, None)
        self._tool_schemas.pop(server, None)
        if managed is not None:
            self._in_flight.add(managed)
            try:
                await managed.close()
            finally:
                self._in_flight.discard(managed)

    async def list_tools(self, server: str) -> list[dict[str, Any]]:
        """List allowlisted tools and their JSON Schemas for an allowlisted server."""
        if self._closed:
            raise MCPTransportError("MCPManager is closed")
        cfg = self._get_config(server)
        session = await self._get_session(server)

        from mcp import types as mcp_types

        deadline = time.monotonic() + cfg.list_timeout_s
        collected: list[dict[str, Any]] = []
        schemas_by_name: dict[str, dict[str, Any]] = {}
        cursor: str | None = None

        try:
            for _ in range(_MAX_LIST_PAGES):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MCPTimeoutError(f"list_tools timed out for MCP server '{server}'")

                if cursor is None:
                    coro = session.list_tools()
                else:
                    params = mcp_types.PaginatedRequestParams(cursor=cursor)
                    coro = session.list_tools(params=params)

                response = await asyncio.wait_for(coro, timeout=remaining)
                raw_tools = getattr(response, "tools", None) or []
                for tool in raw_tools:
                    tname = getattr(tool, "name", None)
                    if isinstance(tname, str) and tname in cfg.allowed_tools:
                        info = _tool_to_dict(tool)
                        collected.append(info)
                        schemas_by_name[tname] = info["inputSchema"]

                next_cursor = getattr(response, "next_cursor", getattr(response, "nextCursor", None))
                if not next_cursor:
                    break
                cursor = str(next_cursor)
        except asyncio.CancelledError:
            await self._drop_session(server)
            raise
        except MCPTimeoutError:
            await self._drop_session(server)
            raise
        except TimeoutError as exc:
            await self._drop_session(server)
            raise MCPTimeoutError(f"list_tools timed out for MCP server '{server}'") from exc
        except Exception as exc:
            await self._drop_session(server)
            if _is_sdk_timeout_error(exc):
                raise MCPTimeoutError(f"list_tools timed out for MCP server '{server}'") from exc
            raise MCPTransportError(
                f"list_tools failed for MCP server '{server}': {type(exc).__name__}"
            ) from exc

        if self._closed:
            raise MCPTransportError("MCPManager is closed")
        self._tool_schemas[server] = schemas_by_name
        return collected

    async def call_tool(
        self,
        server: str,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout_s: float = 15.0,
    ) -> dict[str, Any]:
        """Validate allowlist + inputSchema and execute a tool on an allowlisted MCP server."""
        if self._closed:
            raise MCPTransportError("MCPManager is closed")
        timeout_val = _validate_positive_timeout("timeout_s", timeout_s)
        cfg = self._get_config(server)

        if not isinstance(name, str) or name not in cfg.allowed_tools:
            raise MCPAccessDeniedError(
                f"Tool '{name}' is not in the allowlist for MCP server '{server}'"
            )
        if not isinstance(arguments, dict):
            raise MCPValidationError(f"Tool '{name}' arguments must be a dict")

        deadline = time.monotonic() + timeout_val

        # Populate tool schemas if not yet cached for this server session.
        schemas = self._tool_schemas.get(server)
        if schemas is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPTimeoutError(f"call_tool timed out before listing tools on '{server}'")
            try:
                await asyncio.wait_for(self.list_tools(server), timeout=remaining)
            except asyncio.CancelledError:
                await self._drop_session(server)
                raise
            except TimeoutError as exc:
                await self._drop_session(server)
                raise MCPTimeoutError(
                    f"Timed out fetching inputSchema for '{server}.{name}'"
                ) from exc
            schemas = self._tool_schemas.get(server, {})

        if name not in schemas:
            raise MCPAccessDeniedError(
                f"Allowlisted tool '{name}' is not exposed by MCP server '{server}'"
            )

        # Strict pre-call JSON Schema validation against server's inputSchema.
        _validate_arguments(name, schemas[name], arguments)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MCPTimeoutError(f"call_tool '{server}.{name}' exceeded timeout_s={timeout_val}")

        session = await self._get_session(server)

        try:
            result = await asyncio.wait_for(
                session.call_tool(
                    name=name,
                    arguments=arguments,
                    read_timeout_seconds=remaining,
                ),
                timeout=remaining,
            )
        except asyncio.CancelledError:
            # Drop the potentially busy session so subprocess/stream resources are freed cleanly.
            await self._drop_session(server)
            raise
        except TimeoutError as exc:
            await self._drop_session(server)
            raise MCPTimeoutError(
                f"MCP tool '{server}.{name}' timed out after {timeout_val:.2f}s"
            ) from exc
        except Exception as exc:
            if _is_sdk_timeout_error(exc):
                await self._drop_session(server)
                raise MCPTimeoutError(
                    f"MCP tool '{server}.{name}' timed out after {timeout_val:.2f}s"
                ) from exc
            # Drop session on transport failures so subsequent calls reconnect cleanly.
            if not self._sessions.get(server) or not self._sessions[server].is_alive:
                await self._drop_session(server)
            raise MCPTransportError(
                f"MCP tool '{server}.{name}' failed: {type(exc).__name__}: {str(exc)[:240]}"
            ) from exc

        return _normalize_call_result(result, cfg.max_result_chars)

    async def aclose(self) -> None:
        """Close all open MCP sessions and release underlying transports/subprocesses."""
        if not self._closed:
            self._closed = True
            sessions = set(self._sessions.values()) | self._in_flight
            self._sessions.clear()
            self._tool_schemas.clear()
            if sessions:
                self._closing = asyncio.gather(*(s.close() for s in sessions), return_exceptions=True)
        # Concurrent callers share shutdown. Cancelling one must not strand a transport.
        if self._closing is not None:
            await asyncio.shield(self._closing)

"""MCP connections and active-server routing. The ONLY module that imports mcp (SPEC §5)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client
from mcp.client.streamable_http import streamable_http_client

from . import contract
from .config import HarnessConfig, MCPServerConfig
from .errors import ContractError, MCPError, NoServerError

CONNECT_TIMEOUT_S = 30.0
CALL_TIMEOUT_S = 300.0
RETRY_INTERVAL_S = 60.0
CLOSE_TIMEOUT_S = 5.0


class ServerStatus(StrEnum):
    CONNECTING = "connecting"
    ONLINE = "online"
    OFFLINE = "offline"
    REJECTED = "rejected"  # contract check failed


@dataclass
class ToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ServerState:
    config: MCPServerConfig
    status: ServerStatus = ServerStatus.CONNECTING
    reason: str | None = None
    profile: contract.Profile | None = None
    contract_version: str | None = None
    vtom_version: str | None = None
    tools: list[ToolInfo] = field(default_factory=list)
    """Tools exposed to the LLM. Empty unless the server is online."""
    discovered_tools: list[ToolInfo] = field(default_factory=list)
    """All tools listed by the server, even if it is rejected. For diagnostics only."""

    def tool(self, name: str) -> ToolInfo | None:
        for t in self.tools:
            if t.name == name:
                return t
        return None


@dataclass
class _Connection:
    """One background task per server. The task owns the transport contexts:
    anyio requires that a context is entered and exited in the same task."""

    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    session: ClientSession | None = None


def _error_text(exc: BaseException) -> str:
    """Return a short message. Unwrap exception groups raised by anyio task groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def result_text(content: list[Any]) -> str:
    """Convert MCP content blocks to text for the LLM."""
    parts: list[str] = []
    for block in content:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(str(getattr(block, "text", "")))
        elif kind == "resource":
            resource = getattr(block, "resource", None)
            text = getattr(resource, "text", None)
            parts.append(
                str(text) if text is not None else f"[resource {getattr(resource, 'uri', '')}]"
            )
        else:
            parts.append(f"[{kind or 'unknown'} content omitted]")
    return "\n".join(parts)


def _server_info(result: Any) -> dict[str, Any]:
    """Read the get_server_info JSON object (structured content or JSON text)."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # FastMCP wraps non-object return values in {"result": ...}.
        inner = structured.get("result")
        return inner if "contract" not in structured and isinstance(inner, dict) else structured
    try:
        info = json.loads(result_text(result.content))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ContractError("get_server_info did not return a JSON object") from exc
    if not isinstance(info, dict):
        raise ContractError("get_server_info did not return a JSON object")
    return info


def header_value(header: str, value: str) -> str:
    """Value sent for an HTTP header of headers_env (SPEC §3.3).

    Authorization: a bare token (no space) gets the "Bearer " scheme, so the secret can
    hold the token alone. A value with a scheme ("Bearer x", "Basic x") is kept."""
    value = value.strip()
    if header.lower() == "authorization" and value and " " not in value:
        return f"Bearer {value}"
    return value


class MCPManager:
    def __init__(
        self,
        config: HarnessConfig,
        *,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        call_timeout_s: float = CALL_TIMEOUT_S,
        retry_interval_s: float | None = RETRY_INTERVAL_S,
    ) -> None:
        self._config = config
        self.servers: dict[str, ServerState] = {
            s.id: ServerState(config=s) for s in config.mcp_servers if s.enabled
        }
        self._active: str | None = None
        self._connections: dict[str, _Connection] = {}
        self._connect_timeout_s = connect_timeout_s
        self._call_timeout_s = call_timeout_s
        self._retry_interval_s = retry_interval_s
        self._retry_task: asyncio.Task[None] | None = None

    @property
    def active(self) -> ServerState:
        if self._active is None:
            raise NoServerError("no active server")
        return self.servers[self._active]

    @property
    def has_active(self) -> bool:
        return self._active is not None

    # -- connection lifecycle -------------------------------------------------

    async def connect_all(self) -> None:
        """Open all connections in parallel, then run the contract check (SPEC §5.1, §5.3).

        A failed server is marked offline or rejected. The other servers stay usable.
        Offline servers are retried in the background every retry interval."""
        await asyncio.gather(*(self.connect(server_id) for server_id in self.servers))
        if self._retry_interval_s and self._retry_task is None:
            self._retry_task = asyncio.create_task(self._retry_loop(self._retry_interval_s))

    async def connect(self, server_id: str) -> ServerState:
        """Open (or reopen) the connection to one server and wait for the result."""
        state = self.servers.get(server_id)
        if state is None:
            raise NoServerError(f"unknown or disabled server: {server_id}")
        await self._disconnect(server_id)
        state.status = ServerStatus.CONNECTING
        state.reason = None
        conn = _Connection()
        conn.task = asyncio.create_task(self._run(state, conn), name=f"mcp:{server_id}")
        self._connections[server_id] = conn
        await conn.ready.wait()
        return state

    async def _run(self, state: ServerState, conn: _Connection) -> None:
        try:
            async with AsyncExitStack() as stack:
                # asyncio.timeout, not wait_for: on Python 3.11 wait_for runs the coroutine
                # in another task, and anyio refuses to exit a context in another task.
                async with asyncio.timeout(self._connect_timeout_s):
                    session = await self._open(state.config, stack)
                async with asyncio.timeout(self._connect_timeout_s):
                    await self._accept(state, session)
                conn.session = session
                state.status = ServerStatus.ONLINE
                conn.ready.set()
                await conn.stop.wait()
        except asyncio.CancelledError:
            state.status = ServerStatus.OFFLINE
            state.reason = "connection closed"
        except BaseException as exc:
            if _is_contract_error(exc):
                state.status = ServerStatus.REJECTED
            else:
                state.status = ServerStatus.OFFLINE
            if conn.stop.is_set():
                state.reason = "connection closed"
            elif isinstance(exc, TimeoutError):
                state.reason = f"no answer after {self._connect_timeout_s:.0f} s"
            else:
                state.reason = _error_text(exc)
            state.tools = []
            state.profile = None
        finally:
            conn.session = None
            if state.status is ServerStatus.ONLINE:
                state.status = ServerStatus.OFFLINE
                state.reason = "connection closed"
            conn.ready.set()

    async def _open(self, cfg: MCPServerConfig, stack: AsyncExitStack) -> ClientSession:
        if cfg.transport == "stdio":
            assert cfg.command  # checked by configuration validation
            env = get_default_environment()
            for name in cfg.env_passthrough:
                value = os.environ.get(name)
                if value is not None:
                    env[name] = value
            params = StdioServerParameters(command=cfg.command[0], args=cfg.command[1:], env=env)
            devnull = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
            read, write = await stack.enter_async_context(stdio_client(params, errlog=devnull))
        else:
            assert cfg.url  # checked by configuration validation
            headers = {
                header: header_value(header, os.environ[env_name])
                for header, env_name in cfg.headers_env.items()
                if env_name in os.environ
            }
            client = httpx.AsyncClient(
                headers=headers,
                verify=cfg.verify_tls,
                timeout=httpx.Timeout(self._connect_timeout_s, read=self._call_timeout_s),
            )
            await stack.enter_async_context(client)
            read, write, _ = await stack.enter_async_context(
                streamable_http_client(cfg.url, http_client=client)
            )
        session = await stack.enter_async_context(
            ClientSession(read, write, read_timeout_seconds=timedelta(seconds=self._call_timeout_s))
        )
        await session.initialize()
        return session

    async def _accept(self, state: ServerState, session: ClientSession) -> None:
        """Acceptance check (SPEC §5.3). Raise ContractError on failure."""
        tools: list[ToolInfo] = []
        cursor: str | None = None
        while True:
            page = await session.list_tools(cursor)
            for tool in page.tools:
                tools.append(
                    ToolInfo(
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=dict(tool.inputSchema or {"type": "object"}),
                    )
                )
            cursor = page.nextCursor
            if not cursor:
                break
        state.discovered_tools = tools
        profile = contract.detect_profile(t.name for t in tools)
        if not profile.needs_server_info:
            state.profile = profile
            state.tools = tools
            return

        result = await session.call_tool("get_server_info", {})
        if result.isError:
            raise ContractError(f"get_server_info failed: {result_text(result.content)[:200]}")
        info = _server_info(result)
        contract.check_server_info(info)
        state.contract_version = str(info.get("contract_version"))
        vtom_version = info.get("vtom_version")
        state.vtom_version = str(vtom_version) if vtom_version is not None else None
        state.profile = profile
        state.tools = tools

    async def _retry_loop(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            for server_id, state in self.servers.items():
                if state.status is ServerStatus.OFFLINE:
                    with contextlib.suppress(Exception):
                        await self.connect(server_id)

    async def _disconnect(self, server_id: str) -> None:
        conn = self._connections.pop(server_id, None)
        if conn is None or conn.task is None:
            return
        conn.stop.set()
        try:
            await asyncio.wait_for(asyncio.shield(conn.task), timeout=CLOSE_TIMEOUT_S)
        except (TimeoutError, asyncio.CancelledError):
            conn.task.cancel()
            with contextlib.suppress(BaseException):
                await conn.task
        except Exception:
            pass

    async def close(self) -> None:
        """Stop the retry loop and close all sessions."""
        if self._retry_task is not None:
            self._retry_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._retry_task
            self._retry_task = None
        await asyncio.gather(*(self._disconnect(sid) for sid in list(self._connections)))

    # -- routing --------------------------------------------------------------

    def use(self, server_id: str) -> ServerState:
        """Switch active server. Caller clears history and masking map."""
        state = self.servers.get(server_id)
        if state is None:
            raise NoServerError(f"unknown or disabled server: {server_id}")
        if state.status is not ServerStatus.ONLINE:
            raise NoServerError(f"server {server_id} is {state.status}: {state.reason or ''}")
        self._active = server_id
        return state

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
    ) -> tuple[bool, str]:
        """Call a tool on the active server, or on server_id. Return (is_error, text).

        Transport and protocol failures are returned as errors, not raised, so the
        agent can report them to the LLM."""
        state = self.active if server_id is None else self.servers[server_id]
        conn = self._connections.get(state.config.id)
        if conn is None or conn.session is None or state.status is not ServerStatus.ONLINE:
            return True, f"server {state.config.label} is {state.status}: {state.reason or ''}"
        try:
            result = await conn.session.call_tool(name, arguments)
        except MCPError as exc:
            return True, f"MCP error: {exc}"
        except Exception as exc:
            return True, f"MCP error: {_error_text(exc)}"
        text = result_text(result.content)
        if not text and result.structuredContent is not None:
            text = json.dumps(result.structuredContent, ensure_ascii=False)
        return bool(result.isError), text


def _is_contract_error(exc: BaseException) -> bool:
    if isinstance(exc, ContractError):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_contract_error(e) for e in exc.exceptions)
    return False

"""MCP connections and active-server routing. The ONLY module that imports mcp (SPEC §5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .config import HarnessConfig, MCPServerConfig
from .errors import NoServerError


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
    contract_version: str | None = None
    vtom_version: str | None = None
    tools: list[ToolInfo] = field(default_factory=list)


class MCPManager:
    def __init__(self, config: HarnessConfig) -> None:
        self._config = config
        self.servers: dict[str, ServerState] = {
            s.id: ServerState(config=s) for s in config.mcp_servers if s.enabled
        }
        self._active: str | None = None

    @property
    def active(self) -> ServerState:
        if self._active is None:
            raise NoServerError("no active server")
        return self.servers[self._active]

    async def connect_all(self) -> None:
        """Open all connections in parallel, then run the contract check (SPEC §5.3).
        TODO: use mcp.ClientSession with stdio_client / streamablehttp_client,
        keep sessions in an AsyncExitStack, call contract.check_tool_names and
        contract.check_server_info, set status and reason."""
        raise NotImplementedError

    def use(self, server_id: str) -> ServerState:
        """Switch active server. Caller clears history and masking map."""
        state = self.servers.get(server_id)
        if state is None:
            raise NoServerError(f"unknown or disabled server: {server_id}")
        if state.status is not ServerStatus.ONLINE:
            raise NoServerError(f"server {server_id} is {state.status}: {state.reason or ''}")
        self._active = server_id
        return state

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        """Call a tool on the active server. Return (is_error, text).
        TODO: implement with ClientSession.call_tool."""
        raise NotImplementedError

    async def close(self) -> None:
        """TODO: close all sessions."""
        raise NotImplementedError

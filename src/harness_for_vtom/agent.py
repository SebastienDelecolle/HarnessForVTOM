"""Agent loop (SPEC §9)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from importlib import resources
from typing import Any

from .audit import AuditLog
from .config import HarnessConfig
from .llm import LLMClient
from .masking import Masker
from .mcp_manager import MCPManager

# Called with (server_label, server_mode, tool_name, unmasked_arguments). Returns approval.
ApprovalCallback = Callable[[str, str, str, dict[str, Any]], Awaitable[bool]]


def load_system_prompt() -> str:
    return (resources.files("harness_for_vtom") / "prompts" / "system.md").read_text("utf-8")


class Agent:
    def __init__(
        self,
        config: HarnessConfig,
        llm: LLMClient,
        mcp: MCPManager,
        masker: Masker,
        audit: AuditLog,
        approve: ApprovalCallback | None,
    ) -> None:
        self._config = config
        self._llm = llm
        self._mcp = mcp
        self._masker = masker
        self._audit = audit
        self._approve = approve  # None = non-interactive: ASK becomes DENY
        self.history: list[dict[str, Any]] = []

    def reset(self) -> None:
        """Clear history and masking map (server switch, /clear)."""
        self.history.clear()
        self._masker.reset()

    def switch_server(self, server_id: str) -> None:
        state = self._mcp.use(server_id)
        self.reset()
        self._audit.write("server_switch", server_id=state.config.id, server_mode=state.config.mode)

    async def run(self, user_message: str) -> str:
        """Run one user turn and return the unmasked final answer.
        TODO: implement steps 1-7 of SPEC §9 using guards.decide,
        guards.validate_arguments, masker.mask/unmask_obj and audit.write."""
        raise NotImplementedError

"""LLM adapter. The ONLY module that imports litellm (SPEC §2.1, §4)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from .config import LLMConfig
from .errors import LLMIncompatibleError


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


def mcp_tool_to_openai(name: str, description: str, input_schema: dict[str, Any]) -> dict[str, Any]:
    """Convert an MCP tool definition to the OpenAI tool format used by LiteLLM."""
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": input_schema},
    }


class LLMClient:
    def __init__(self, config: LLMConfig) -> None:
        self._config = config

    @property
    def model(self) -> str:
        return self._config.model

    def check_function_calling(self, *, force: bool = False) -> bool:
        """SPEC §4.2. Return True if forced (caller shows a warning)."""
        import litellm

        try:
            supported = bool(litellm.supports_function_calling(model=self._config.model))
        except Exception:
            supported = False
        if supported:
            return False
        if force or self._config.force_unknown_model:
            return True
        raise LLMIncompatibleError(
            f"Model {self._config.model} does not declare function calling support. "
            "Harness for VTOM requires it."
        )

    def _api_key(self) -> str | None:
        env = self._config.api_key_env
        return os.environ.get(env) if env else None

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        """Call the model. TODO: implement with litellm.acompletion and map errors
        to LLMAuthError / LLMRateLimitError / LLMTimeoutError / LLMBadToolCallError."""
        raise NotImplementedError

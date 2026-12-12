"""LLM adapter. The ONLY module that imports litellm (SPEC §2.1, §4)."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Any

from .config import LLMConfig
from .errors import (
    LLMAuthError,
    LLMBadToolCallError,
    LLMError,
    LLMIncompatibleError,
    LLMRateLimitError,
    LLMTimeoutError,
)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None
    """Parsed arguments. None if the model sent arguments that are not a JSON object."""
    raw_arguments: str = "{}"
    """Arguments exactly as the model sent them. Kept in history for the next request."""


@dataclass(frozen=True)
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)

    def to_message(self) -> dict[str, Any]:
        """Return the assistant message to append to the history (OpenAI format)."""
        message: dict[str, Any] = {"role": "assistant", "content": self.text}
        if self.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.raw_arguments},
                }
                for call in self.tool_calls
            ]
        return message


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
        """Call the model and return a normalised response (SPEC §4.1).

        Provider errors are converted to LLMError subclasses. Error messages never
        contain the API key."""
        import litellm

        litellm.suppress_debug_info = True
        kwargs: dict[str, Any] = {
            "model": self._config.model,
            "messages": messages,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
            "timeout": self._config.timeout_s,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if self._config.api_base:
            kwargs["api_base"] = self._config.api_base
        api_key = self._api_key()
        if api_key:
            kwargs["api_key"] = api_key

        try:
            response = await litellm.acompletion(**kwargs)
        except Exception as exc:
            raise _map_error(exc, api_key) from None
        return _parse_response(response)


def _clean(message: str, api_key: str | None) -> str:
    if api_key:
        message = message.replace(api_key, "***")
    return message


def _map_error(exc: Exception, api_key: str | None) -> LLMError:
    """Convert a LiteLLM or provider exception to an LLMError subclass."""
    from litellm import exceptions as lx

    text = _clean(f"{type(exc).__name__}: {exc}", api_key)
    if isinstance(exc, lx.AuthenticationError | lx.PermissionDeniedError):
        return LLMAuthError(f"LLM authentication failed: {text}")
    if isinstance(exc, lx.RateLimitError):
        return LLMRateLimitError(f"LLM rate limit reached: {text}")
    if isinstance(exc, lx.Timeout | TimeoutError):
        return LLMTimeoutError(f"LLM request timed out: {text}")
    return LLMError(f"LLM request failed: {text}")


def _field(obj: Any, name: str) -> Any:
    """Read an attribute or a mapping key (LiteLLM objects support both)."""
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _parse_response(response: Any) -> LLMResponse:
    choices = _field(response, "choices")
    if not choices:
        raise LLMError("LLM response has no choices")
    message = _field(choices[0], "message")
    if message is None:
        raise LLMError("LLM response has no message")

    text = _field(message, "content")
    calls: list[ToolCall] = []
    for raw in _field(message, "tool_calls") or []:
        function = _field(raw, "function")
        name = _field(function, "name") if function is not None else None
        if not name or not isinstance(name, str):
            raise LLMBadToolCallError("LLM returned a tool call without a function name")
        raw_args = _field(function, "arguments")
        arguments: dict[str, Any] | None
        if isinstance(raw_args, dict):
            arguments = raw_args
            raw_args = json.dumps(raw_args, ensure_ascii=False)
        else:
            raw_args = raw_args if isinstance(raw_args, str) and raw_args.strip() else "{}"
            try:
                parsed = json.loads(raw_args)
            except json.JSONDecodeError:
                parsed = None
            arguments = parsed if isinstance(parsed, dict) else None
        call_id = _field(raw, "id") or f"call_{uuid.uuid4().hex[:24]}"
        calls.append(ToolCall(id=call_id, name=name, arguments=arguments, raw_arguments=raw_args))

    return LLMResponse(text=text if isinstance(text, str) and text else None, tool_calls=calls)

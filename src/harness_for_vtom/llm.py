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

MODEL_PROVIDERS = ("anthropic", "openai", "mistral", "deepseek", "gemini", "xai", "groq")
"""Providers with a direct API whose models are suggested in the settings page."""

_known_models: list[str] | None = None


def known_models() -> list[str]:
    """LiteLLM chat models of MODEL_PROVIDERS that declare function calling, sorted.

    Names are "provider/model", ready for llm.model. Suggestions only: any LiteLLM
    model string stays accepted (SPEC §10.6)."""
    global _known_models
    if _known_models is None:
        names: set[str] = set()
        try:
            cost: dict[str, dict[str, Any]] = _litellm().model_cost
        except Exception:
            cost = {}
        for key, info in cost.items():
            provider = info.get("litellm_provider")
            if provider not in MODEL_PROVIDERS or info.get("mode") != "chat":
                continue
            if not info.get("supports_function_calling"):
                continue
            model = key.split("/", 1)[1] if key.startswith(f"{provider}/") else key
            if "/" in model or "ft:" in model:
                continue
            names.add(f"{provider}/{model}")
        _known_models = sorted(names)
    return list(_known_models)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None
    """Parsed arguments. None if the model sent arguments that are not a JSON object."""
    raw_arguments: str = "{}"
    """Arguments exactly as the model sent them. Kept in history for the next request."""


@dataclass(frozen=True)
class Usage:
    """Token count and cost of one LLM request."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    """None if LiteLLM does not know the price of the model."""


@dataclass(frozen=True)
class LLMResponse:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)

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


def _litellm() -> Any:
    """Import LiteLLM lazily (slow import) and silence its console messages."""
    import litellm

    litellm.suppress_debug_info = True
    return litellm


class LLMClient:
    def __init__(self, config: LLMConfig) -> None:
        self._config = config

    @property
    def model(self) -> str:
        return self._config.model

    def check_function_calling(self, *, force: bool = False) -> bool:
        """SPEC §4.2. Return True if forced (caller shows a warning)."""
        litellm = _litellm()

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

    def context_window(self) -> int | None:
        """Maximum input tokens of the model, or None if LiteLLM does not know it."""
        litellm = _litellm()

        try:
            info = litellm.get_model_info(model=self._config.model)
        except Exception:
            return None
        value = info.get("max_input_tokens") or info.get("max_tokens")
        return int(value) if isinstance(value, int) and value > 0 else None

    def count_tokens(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
        """Estimate the input tokens of a request. Fall back to 4 characters per token."""
        litellm = _litellm()

        try:
            return int(
                litellm.token_counter(
                    model=self._config.model,
                    messages=messages,
                    tools=tools or None,
                )
            )
        except Exception:
            size = len(json.dumps(messages, ensure_ascii=False)) + len(json.dumps(tools))
            return size // 4

    def _api_key(self) -> str | None:
        env = self._config.api_key_env
        return os.environ.get(env) if env else None

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        """Call the model and return a normalised response (SPEC §4.1).

        Provider errors are converted to LLMError subclasses. Error messages never
        contain the API key."""
        litellm = _litellm()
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
        parsed = _parse_response(response)
        return LLMResponse(parsed.text, parsed.tool_calls, _usage(response))


def _usage(response: Any) -> Usage:
    litellm = _litellm()

    usage = _field(response, "usage")
    input_tokens = _field(usage, "prompt_tokens") if usage is not None else None
    output_tokens = _field(usage, "completion_tokens") if usage is not None else None
    try:
        cost: float | None = float(litellm.completion_cost(completion_response=response))
    except Exception:
        cost = None
    return Usage(
        input_tokens=input_tokens if isinstance(input_tokens, int) else 0,
        output_tokens=output_tokens if isinstance(output_tokens, int) else 0,
        cost_usd=cost,
    )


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

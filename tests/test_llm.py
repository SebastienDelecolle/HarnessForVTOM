from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import litellm
import pytest

from harness_for_vtom import llm as llm_module
from harness_for_vtom.config import LLMConfig
from harness_for_vtom.errors import (
    LLMAuthError,
    LLMBadToolCallError,
    LLMError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from harness_for_vtom.llm import LLMClient, known_models


def _response(content: str | None, tool_calls: list[Any] | None = None) -> Any:
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _call(call_id: str | None, name: str | None, arguments: Any) -> Any:
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> LLMClient:
    monkeypatch.setenv("TEST_LLM_KEY", "sk-secret-123")
    return LLMClient(
        LLMConfig(model="openai/gpt-test", api_key_env="TEST_LLM_KEY", api_base="http://x")
    )


async def test_text_response_and_request_arguments(
    client: LLMClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def fake(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return _response("hello")

    monkeypatch.setattr(litellm, "acompletion", fake)
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    result = await client.complete([{"role": "user", "content": "hi"}], tools)
    assert result.text == "hello"
    assert result.tool_calls == []
    assert seen["api_key"] == "sk-secret-123"
    assert seen["api_base"] == "http://x"
    assert seen["tools"] == tools
    assert seen["timeout"] == 120


async def test_no_tools_parameter_when_empty(
    client: LLMClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    async def fake(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return _response("ok")

    monkeypatch.setattr(litellm, "acompletion", fake)
    await client.complete([], [])
    assert "tools" not in seen


async def test_tool_calls_are_parsed(client: LLMClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        return _response(
            None,
            [
                _call("c1", "get_job", '{"job": "A"}'),
                _call(None, "list_jobs", {"environment": "PROD"}),
                _call("c3", "get_job", "not json"),
                _call("c4", "list_environments", ""),
            ],
        )

    monkeypatch.setattr(litellm, "acompletion", fake)
    result = await client.complete([], [])
    assert result.text is None
    calls = result.tool_calls
    assert calls[0].arguments == {"job": "A"}
    assert calls[1].arguments == {"environment": "PROD"}
    assert calls[1].id.startswith("call_")
    assert calls[2].arguments is None
    assert calls[3].arguments == {}
    message = result.to_message()
    assert message["role"] == "assistant"
    assert message["tool_calls"][0]["function"]["arguments"] == '{"job": "A"}'


async def test_tool_call_without_name(client: LLMClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**kwargs: Any) -> Any:
        return _response(None, [_call("c1", None, "{}")])

    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(LLMBadToolCallError):
        await client.complete([], [])


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (
            litellm.AuthenticationError("bad key sk-secret-123", "openai", "gpt-test"),
            LLMAuthError,
        ),
        (litellm.RateLimitError("slow down", "openai", "gpt-test"), LLMRateLimitError),
        (litellm.Timeout("too slow", "gpt-test", "openai"), LLMTimeoutError),
        (RuntimeError("other"), LLMError),
    ],
)
async def test_error_mapping(
    client: LLMClient, monkeypatch: pytest.MonkeyPatch, exc: Exception, expected: type
) -> None:
    async def fake(**kwargs: Any) -> Any:
        raise exc

    monkeypatch.setattr(litellm, "acompletion", fake)
    with pytest.raises(expected) as info:
        await client.complete([], [])
    assert "sk-secret-123" not in str(info.value)


async def test_usage_and_cost_from_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_LLM_KEY", "sk-x")
    client = LLMClient(LLMConfig(model="deepseek/deepseek-chat", api_key_env="TEST_LLM_KEY"))
    real = litellm.acompletion

    async def mocked(**kwargs: Any) -> Any:
        return await real(**kwargs, mock_response="hello")

    monkeypatch.setattr(litellm, "acompletion", mocked)
    result = await client.complete([{"role": "user", "content": "hi"}], [])
    assert result.text == "hello"
    assert result.usage.input_tokens > 0
    assert result.usage.output_tokens > 0
    assert result.usage.cost_usd is not None and result.usage.cost_usd > 0


def test_context_window_and_token_count() -> None:
    known = LLMClient(LLMConfig(model="deepseek/deepseek-chat"))
    assert (known.context_window() or 0) > 10_000
    assert LLMClient(LLMConfig(model="nobody/unknown-model")).context_window() is None
    messages = [{"role": "user", "content": "hello " * 100}]
    assert 50 < known.count_tokens(messages, []) < 400


def test_known_models(monkeypatch: pytest.MonkeyPatch) -> None:
    cost = {
        "gpt-4o": {"litellm_provider": "openai", "mode": "chat", "supports_function_calling": True},
        "deepseek/deepseek-chat": {
            "litellm_provider": "deepseek",
            "mode": "chat",
            "supports_function_calling": True,
        },
        "deepseek-chat": {
            "litellm_provider": "deepseek",
            "mode": "chat",
            "supports_function_calling": True,
        },
        "no-tools": {"litellm_provider": "openai", "mode": "chat"},
        "text-embedding-3": {
            "litellm_provider": "openai",
            "mode": "embedding",
            "supports_function_calling": True,
        },
        "bedrock/x": {
            "litellm_provider": "bedrock",
            "mode": "chat",
            "supports_function_calling": True,
        },
        "ft:gpt-4o:me": {
            "litellm_provider": "openai",
            "mode": "chat",
            "supports_function_calling": True,
        },
    }
    monkeypatch.setattr(litellm, "model_cost", cost)
    monkeypatch.setattr(llm_module, "_known_models", None)
    assert known_models() == ["deepseek/deepseek-chat", "openai/gpt-4o"]
    monkeypatch.setattr(llm_module, "_known_models", None)

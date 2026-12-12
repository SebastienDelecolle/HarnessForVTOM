from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from harness_for_vtom.agent import Agent
from harness_for_vtom.audit import AuditLog
from harness_for_vtom.config import HarnessConfig, parse_config
from harness_for_vtom.errors import LLMError, LLMTimeoutError
from harness_for_vtom.llm import LLMResponse, ToolCall, Usage
from harness_for_vtom.masking import Masker
from harness_for_vtom.mcp_manager import MCPManager, ServerStatus, ToolInfo

FAKE_SERVER = str(Path(__file__).parent / "fixtures" / "fake_vtom_server.py")
JOB = {"environment": "PROD", "application": "NIGHTLY", "job": "BACKUP_DB"}


class ScriptedLLM:
    """Return prepared responses and record every request."""

    model = "test/scripted"

    def __init__(self, *responses: LLMResponse | Exception, window: int | None = None) -> None:
        self._responses = list(responses)
        self.requests: list[list[dict[str, Any]]] = []
        self.tools: list[list[dict[str, Any]]] = []
        self._window = window

    def context_window(self) -> int | None:
        return self._window

    def count_tokens(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
        """One token per 4 characters of message content, tools ignored."""
        return sum(len(str(m.get("content") or "")) for m in messages) // 4

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        self.requests.append(json.loads(json.dumps(messages)))
        self.tools.append(tools)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeMCP(MCPManager):
    """In-memory MCP manager: records calls, no process."""

    def __init__(self, config: HarnessConfig, result: str = "ok", is_error: bool = False) -> None:
        super().__init__(config, retry_interval_s=None)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._result = result
        self._is_error = is_error
        schema = {
            "type": "object",
            "properties": {k: {"type": "string"} for k in JOB},
            "required": list(JOB),
        }
        for state in self.servers.values():
            state.status = ServerStatus.ONLINE
            state.tools = [
                ToolInfo(name, "", schema) for name in ("get_job_log", "list_jobs", "hold_job")
            ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
    ) -> tuple[bool, str]:
        self.calls.append((name, arguments))
        return self._is_error, self._result


def _config(tmp_path: Path, mode: str = "read_only", **agent: Any) -> HarnessConfig:
    return parse_config(
        {
            "llm": {"model": "test/scripted"},
            "mcp_servers": [
                {
                    "id": "vtom_prod",
                    "label": "VTOM Production",
                    "transport": "stdio",
                    "command": [sys.executable, FAKE_SERVER],
                    "mode": mode,
                }
            ],
            "agent": agent,
            "audit": {"path": str(tmp_path / "audit.jsonl")},
        }
    )


def _agent(config: HarnessConfig, llm: ScriptedLLM, mcp: MCPManager, approve: Any = None) -> Agent:
    mcp.use("vtom_prod")
    audit = AuditLog(config.audit, model=llm.model)
    return Agent(config, llm, mcp, Masker.from_config(config.masking), audit, approve)  # type: ignore[arg-type]


def _audit(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _call(name: str, arguments: dict[str, Any] | None = None, call_id: str = "c1") -> ToolCall:
    args = JOB if arguments is None else arguments
    return ToolCall(id=call_id, name=name, arguments=args, raw_arguments=json.dumps(args))


def _tool_messages(request: list[dict[str, Any]]) -> list[str]:
    return [m["content"] for m in request if m["role"] == "tool"]


async def test_text_answer(tmp_path: Path) -> None:
    config = _config(tmp_path)
    llm = ScriptedLLM(LLMResponse(text="Hello"))
    agent = _agent(config, llm, FakeMCP(config))
    assert await agent.run("hi") == "Hello"
    system = llm.requests[0][0]
    assert system["role"] == "system"
    assert "VTOM Production" in system["content"]
    assert "read_only" in system["content"]
    assert len(llm.tools[0]) == 3


async def test_masking_round_trip(tmp_path: Path) -> None:
    config = _config(tmp_path)
    mcp = FakeMCP(config, result="refused by 10.1.2.3")
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("get_job_log", {**JOB, "job": "<IP_1>"})]),
        LLMResponse(text="Host <IP_1> refused the connection."),
    )
    agent = _agent(config, llm, mcp)
    answer = await agent.run("Why does 10.1.2.3 fail?")

    # The LLM never sees the real value.
    assert "10.1.2.3" not in json.dumps(llm.requests)
    assert _tool_messages(llm.requests[1]) == ["refused by <IP_1>"]
    # The MCP server and the user see the real value.
    assert mcp.calls == [("get_job_log", {**JOB, "job": "10.1.2.3"})]
    assert answer == "Host 10.1.2.3 refused the connection."
    records = _audit(tmp_path)
    tool_call = next(r for r in records if r["event"] == "tool_call")
    assert tool_call["arguments"]["job"] == "10.1.2.3"
    assert tool_call["decision"] == "allow"
    assert tool_call["result_status"] == "ok"
    assert tool_call["server_id"] == "vtom_prod"


async def test_read_only_denies_action(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="read_only")
    mcp = FakeMCP(config)
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("hold_job")]),
        LLMResponse(text="Denied."),
    )
    agent = _agent(config, llm, mcp)
    await agent.run("hold it")
    assert mcp.calls == []
    assert _tool_messages(llm.requests[1]) == [
        "Tool hold_job is not allowed in read_only mode on server VTOM Production."
    ]
    assert any(r["event"] == "tool_denied" for r in _audit(tmp_path))


@pytest.mark.parametrize("approved", [True, False])
async def test_supervised_asks_approval(tmp_path: Path, approved: bool) -> None:
    config = _config(tmp_path, mode="supervised")
    mcp = FakeMCP(config, result="held")
    asked: list[tuple[str, str, str, dict[str, Any]]] = []

    async def approve(label: str, mode: str, tool: str, args: dict[str, Any]) -> bool:
        asked.append((label, mode, tool, args))
        return approved

    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("hold_job")]), LLMResponse(text="Done.")
    )
    agent = _agent(config, llm, mcp, approve)
    await agent.run("hold it")
    assert asked == [("VTOM Production", "supervised", "hold_job", JOB)]
    assert mcp.calls == ([("hold_job", JOB)] if approved else [])
    approval = next(r for r in _audit(tmp_path) if r["event"] == "approval")
    assert approval["decision"] == ("approved" if approved else "rejected")


async def test_supervised_without_terminal_denies(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="supervised")
    mcp = FakeMCP(config)
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("hold_job")]), LLMResponse(text="No.")
    )
    agent = _agent(config, llm, mcp, approve=None)
    await agent.run("hold it")
    assert mcp.calls == []
    assert "no interactive terminal" in _tool_messages(llm.requests[1])[0]


async def test_read_tools_need_no_approval(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="supervised")
    mcp = FakeMCP(config)

    async def approve(*args: Any) -> bool:
        raise AssertionError("must not ask")

    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("list_jobs")]), LLMResponse(text="ok")
    )
    await _agent(config, llm, mcp, approve).run("list")
    assert mcp.calls == [("list_jobs", JOB)]


async def test_invalid_unknown_and_bad_json(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="autonomous")
    mcp = FakeMCP(config)
    bad_json = ToolCall(id="c3", name="list_jobs", arguments=None, raw_arguments="{oops")
    llm = ScriptedLLM(
        LLMResponse(
            text=None,
            tool_calls=[
                _call("list_jobs", {"environment": "PROD"}, "c1"),
                _call("drop_database", {}, "c2"),
                bad_json,
            ],
        ),
        LLMResponse(text="ok"),
    )
    await _agent(config, llm, mcp).run("go")
    assert mcp.calls == []
    errors = _tool_messages(llm.requests[1])
    assert errors[0].startswith("Error: invalid arguments")
    assert "does not exist" in errors[1]
    assert "JSON object" in errors[2]
    # Each tool result answers the matching call id.
    ids = [m["tool_call_id"] for m in llm.requests[1] if m["role"] == "tool"]
    assert ids == ["c1", "c2", "c3"]


async def test_result_is_truncated(tmp_path: Path) -> None:
    config = _config(tmp_path, max_tool_result_chars=100)
    mcp = FakeMCP(config, result="x" * 250)
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("get_job_log")]), LLMResponse(text="ok")
    )
    await _agent(config, llm, mcp).run("log")
    content = _tool_messages(llm.requests[1])[0]
    assert content.startswith("x" * 100 + "\n")
    assert "[truncated: 150 characters omitted]" in content


async def test_tool_error_is_reported(tmp_path: Path) -> None:
    config = _config(tmp_path)
    mcp = FakeMCP(config, result="job not found", is_error=True)
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("get_job_log")]), LLMResponse(text="ok")
    )
    await _agent(config, llm, mcp).run("log")
    assert _tool_messages(llm.requests[1]) == ["Error: job not found"]
    record = next(r for r in _audit(tmp_path) if r["event"] == "tool_call")
    assert record["result_status"] == "error"


async def test_max_iterations(tmp_path: Path) -> None:
    config = _config(tmp_path, max_tool_iterations=2)
    mcp = FakeMCP(config)
    loop = LLMResponse(text=None, tool_calls=[_call("list_jobs")])
    llm = ScriptedLLM(loop, loop, loop)
    answer = await _agent(config, llm, mcp).run("loop")
    assert "maximum number of tool iterations (2)" in answer
    assert len(llm.requests) == 2
    assert len(mcp.calls) == 2


async def test_llm_error_rolls_back_turn(tmp_path: Path) -> None:
    config = _config(tmp_path)
    llm = ScriptedLLM(LLMResponse(text="first"), LLMTimeoutError("timeout"))
    agent = _agent(config, llm, FakeMCP(config))
    await agent.run("one")
    before = list(agent.history)
    with pytest.raises(LLMTimeoutError):
        await agent.run("two")
    assert agent.history == before
    assert any(r["event"] == "error" for r in _audit(tmp_path))


async def test_audit_masked_arguments(tmp_path: Path) -> None:
    config = parse_config(
        {
            **_config(tmp_path).model_dump(mode="json"),
            "audit": {"path": str(tmp_path / "audit.jsonl"), "store_unmasked": False},
        }
    )
    mcp = FakeMCP(config)
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("get_job_log", {**JOB, "job": "<IP_1>"})]),
        LLMResponse(text="ok"),
    )
    await _agent(config, llm, mcp).run("check 10.1.2.3")
    record = next(r for r in _audit(tmp_path) if r["event"] == "tool_call")
    assert record["arguments"]["job"] == "<IP_1>"


async def test_end_to_end_with_real_mcp_server(tmp_path: Path) -> None:
    config = _config(tmp_path)
    mcp = MCPManager(config, connect_timeout_s=20, retry_interval_s=None)
    await mcp.connect_all()
    try:
        llm = ScriptedLLM(
            LLMResponse(text=None, tool_calls=[_call("list_jobs", {"environment": "PROD"})]),
            LLMResponse(text="BACKUP_DB failed on <HOST_1>."),
        )
        agent = _agent(config, llm, mcp)
        answer = await agent.run("What failed?")
        result = _tool_messages(llm.requests[1])[0]
        assert "srv-db01.example.com" not in result
        assert "<HOST_1>" in result and "<IP_1>" in result
        assert answer == "BACKUP_DB failed on srv-db01.example.com."
    finally:
        await mcp.close()


CODE_SERVER = str(Path(__file__).parent / "fixtures" / "fake_code_mode_server.py")
UPDATE = {"code": "const r = await vtom.updateJob({name: 'BACKUP_DB'});\nreturn r;"}


async def _code_mode_run(tmp_path: Path, mode: str, approve: Any = None) -> ScriptedLLM:
    config = parse_config(
        {
            "llm": {"model": "test/scripted"},
            "mcp_servers": [
                {
                    "id": "vtom_code",
                    "label": "VTOM Code",
                    "transport": "stdio",
                    "command": [sys.executable, CODE_SERVER],
                    "mode": mode,
                }
            ],
            "audit": {"path": str(tmp_path / "audit.jsonl")},
        }
    )
    mcp = MCPManager(config, connect_timeout_s=20, retry_interval_s=None)
    await mcp.connect_all()
    try:
        state = mcp.servers["vtom_code"]
        assert state.status is ServerStatus.ONLINE, state.reason
        assert state.profile is not None and state.profile.name == "vtom-code-mode"
        llm = ScriptedLLM(
            LLMResponse(
                text=None,
                tool_calls=[
                    _call("vtom_search", {"query": "update job"}, "c1"),
                    _call("vtom_execute", UPDATE, "c2"),
                ],
            ),
            LLMResponse(text="done"),
        )
        mcp.use("vtom_code")
        audit = AuditLog(config.audit, model=llm.model)
        agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, approve)  # type: ignore[arg-type]
        await agent.run("set BACKUP_DB to waiting")
        return llm
    finally:
        await mcp.close()


async def test_code_mode_autonomous_runs_code(tmp_path: Path) -> None:
    llm = await _code_mode_run(tmp_path, "autonomous")
    assert "Code Mode" in llm.requests[0][0]["content"]
    search, execute = _tool_messages(llm.requests[1])
    assert "updateJob" in search
    assert '"updated": "BACKUP_DB"' in execute
    assert "srv-db01" not in execute  # result is masked


async def test_code_mode_read_only_allows_search_only(tmp_path: Path) -> None:
    llm = await _code_mode_run(tmp_path, "read_only")
    search, execute = _tool_messages(llm.requests[1])
    assert "updateJob" in search
    assert "not allowed in read_only mode" in execute


async def test_code_mode_supervised_shows_code(tmp_path: Path) -> None:
    asked: list[dict[str, Any]] = []

    async def approve(label: str, mode: str, tool: str, args: dict[str, Any]) -> bool:
        asked.append(args)
        return True

    llm = await _code_mode_run(tmp_path, "supervised", approve)
    assert asked == [UPDATE]
    assert '"updated"' in _tool_messages(llm.requests[1])[1]


async def test_usage_is_cumulated_and_audited(tmp_path: Path) -> None:
    config = _config(tmp_path)
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("list_jobs")], usage=Usage(100, 10, 0.001)),
        LLMResponse(text="ok", usage=Usage(150, 20, 0.002)),
        LLMResponse(text="ok", usage=Usage(50, 5, None)),
    )
    agent = _agent(config, llm, FakeMCP(config))
    await agent.run("one")
    assert (agent.usage.requests, agent.usage.input_tokens, agent.usage.output_tokens) == (
        2,
        250,
        30,
    )
    assert agent.usage.cost_usd == pytest.approx(0.003)
    assert agent.usage.cost_known
    await agent.run("two")
    assert not agent.usage.cost_known
    record = next(r for r in _audit(tmp_path) if r["event"] == "llm_request")
    assert record["input_tokens"] == 100
    assert record["cost_usd"] == 0.001


def test_budget_from_model_window(tmp_path: Path) -> None:
    config = _config(tmp_path)
    agent = _agent(config, ScriptedLLM(window=100_000), FakeMCP(config))
    assert agent.context_budget == 90_000 - config.llm.max_tokens
    agent = _agent(config, ScriptedLLM(window=None), FakeMCP(config))
    assert agent.context_budget == 32_000 * 9 // 10 - config.llm.max_tokens
    configured = _config(tmp_path, max_context_tokens=5_000)
    assert _agent(configured, ScriptedLLM(), FakeMCP(configured)).context_budget == 5_000


async def test_old_turns_are_dropped(tmp_path: Path) -> None:
    config = _config(tmp_path, max_context_tokens=2_000)
    big = "x" * 3_000  # about 750 tokens per message
    llm = ScriptedLLM(*(LLMResponse(text=f"answer {i}") for i in range(4)))
    agent = _agent(config, llm, FakeMCP(config))
    notices: list[str] = []
    agent.on_notice = notices.append
    for i in range(4):
        await agent.run(f"{big} question {i}")
    last = llm.requests[-1]
    assert last[0]["role"] == "system"
    users = [m["content"] for m in last if m["role"] == "user"]
    assert users[-1].endswith("question 3")
    assert len(users) < 4
    assert any("oldest exchange" in n for n in notices)
    trim = [r for r in _audit(tmp_path) if r["event"] == "context_trim"]
    assert trim and trim[0]["dropped_turns"] >= 1


async def test_old_tool_results_are_removed(tmp_path: Path) -> None:
    config = _config(tmp_path, max_context_tokens=2_000)
    mcp = FakeMCP(config, result="y" * 4_000)  # about 1000 tokens per result
    loop = LLMResponse(text=None, tool_calls=[_call("get_job_log")])
    llm = ScriptedLLM(loop, loop, LLMResponse(text="done"))
    agent = _agent(config, llm, mcp)
    assert await agent.run("logs") == "done"
    contents = _tool_messages(llm.requests[-1])
    assert contents[0] == "[result removed to fit the context window]"
    assert contents[-1].startswith("y")


async def test_message_too_large(tmp_path: Path) -> None:
    config = _config(tmp_path, max_context_tokens=2_000)
    agent = _agent(config, ScriptedLLM(LLMResponse(text="never")), FakeMCP(config))
    with pytest.raises(LLMError, match="context budget"):
        await agent.run("z" * 20_000)
    assert agent.history == []


async def test_rollback_after_trim(tmp_path: Path) -> None:
    config = _config(tmp_path, max_context_tokens=2_000)
    big = "x" * 3_000
    llm = ScriptedLLM(LLMResponse(text="a"), LLMResponse(text="b"), LLMTimeoutError("timeout"))
    agent = _agent(config, llm, FakeMCP(config))
    await agent.run(f"{big} one")
    await agent.run(f"{big} two")
    with pytest.raises(LLMTimeoutError):
        await agent.run(f"{big} three")
    users = [m["content"] for m in agent.history if m["role"] == "user"]
    assert not any(u.endswith("three") for u in users)
    assert agent.history[-1]["content"] == "b"

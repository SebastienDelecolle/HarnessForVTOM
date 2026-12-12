from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_agent import FAKE_SERVER, FakeMCP, ScriptedLLM, _audit, _call
from test_cli import Script, runner

from harness_for_vtom import cli
from harness_for_vtom.agent import Agent, Session
from harness_for_vtom.audit import AuditLog
from harness_for_vtom.config import HarnessConfig, parse_config
from harness_for_vtom.errors import LLMError, NoServerError
from harness_for_vtom.i18n import Messages
from harness_for_vtom.llm import LLMResponse
from harness_for_vtom.masking import Masker
from harness_for_vtom.web import WebState

HOST = "srv-db01.example.com"


def _servers() -> list[dict[str, Any]]:
    return [
        {
            "id": sid,
            "label": label,
            "transport": "stdio",
            "command": [sys.executable, FAKE_SERVER],
            "mode": "read_only",
        }
        for sid, label in (("vtom_prod", "VTOM Production"), ("vtom_test", "VTOM Test"))
    ]


def _config(tmp_path: Path, switch: str = "summary") -> HarnessConfig:
    return parse_config(
        {
            "llm": {"model": "test/scripted"},
            "mcp_servers": _servers(),
            "agent": {"on_server_switch": switch},
            "audit": {"path": str(tmp_path / "audit.jsonl")},
        }
    )


def _agent(tmp_path: Path, *responses: LLMResponse | Exception, switch: str = "summary") -> Agent:
    config = _config(tmp_path, switch)
    llm = ScriptedLLM(*responses)
    mcp = FakeMCP(config, result=f"BACKUP_DB failed on {HOST}")
    mcp.use("vtom_prod")
    audit = AuditLog(config.audit, model=llm.model)
    return Agent(config, llm, mcp, Masker.from_config(config.masking), audit, None)  # type: ignore[arg-type]


def _llm(agent: Agent) -> ScriptedLLM:
    return agent._llm  # type: ignore[return-value]


FIRST_TURN = (
    LLMResponse(text=None, tool_calls=[_call("get_job_log")]),
    LLMResponse(text="BACKUP_DB failed on <HOST_1>: disk full."),
)


async def test_summary_is_carried_to_the_new_server(tmp_path: Path) -> None:
    agent = _agent(
        tmp_path,
        *FIRST_TURN,
        LLMResponse(text="- BACKUP_DB failed on <HOST_1> (disk full)."),
        LLMResponse(text="Checked."),
    )
    await agent.run("Why did BACKUP_DB fail?")
    result = await agent.switch_server("vtom_test")
    assert result.summary == f"- BACKUP_DB failed on {HOST} (disk full)."
    assert result.error is None
    assert agent.history == []

    llm = _llm(agent)
    request = llm.requests[2]
    assert llm.tools[2] == []  # no tools for the summary
    sent = json.dumps(request)
    assert HOST not in sent  # the conversation stays masked
    assert "Operator: Why did BACKUP_DB fail?" in request[1]["content"]
    assert "Tool call: get_job_log" in request[1]["content"]
    assert "Tool result: BACKUP_DB failed on <HOST_1>" in request[1]["content"]
    assert "Conversation on server VTOM Production" in request[1]["content"]

    await agent.run("Is it the same on test?")
    system = llm.requests[3][0]["content"]
    assert "Active server: VTOM Test" in system
    assert "Summary of the previous conversation, on server VTOM Production." in system
    assert "- BACKUP_DB failed on <HOST_1> (disk full)." in system  # masked again
    assert HOST not in json.dumps(llm.requests[3])
    assert agent.usage.requests == 4

    records = _audit(tmp_path)
    summary_request = next(r for r in records if r.get("purpose") == "summary")
    assert summary_request["server_id"] == "vtom_prod"
    switch = [r for r in records if r["event"] == "server_switch"][-1]
    assert switch["server_id"] == "vtom_test"
    assert switch["previous_server_id"] == "vtom_prod"
    assert switch["summary"] is True


async def test_clear_removes_the_summary(tmp_path: Path) -> None:
    agent = _agent(tmp_path, *FIRST_TURN, LLMResponse(text="summary"), LLMResponse(text="ok"))
    await agent.run("Why?")
    await agent.switch_server("vtom_test")
    agent.reset()
    await agent.run("Hello")
    assert "Summary of the previous" not in _llm(agent).requests[3][0]["content"]


@pytest.mark.parametrize("case", ["no_history", "same_server", "clear_mode"])
async def test_no_summary(tmp_path: Path, case: str) -> None:
    switch = "clear" if case == "clear_mode" else "summary"
    responses = () if case == "no_history" else FIRST_TURN
    agent = _agent(tmp_path, *responses, switch=switch)
    if responses:
        await agent.run("Why?")
    target = "vtom_prod" if case == "same_server" else "vtom_test"
    result = await agent.switch_server(target)
    assert result.summary is None and result.error is None
    assert len(_llm(agent).requests) == len(responses)
    assert agent.history == []


async def test_summary_failure_still_switches(tmp_path: Path) -> None:
    agent = _agent(tmp_path, *FIRST_TURN, LLMError("rate limit"))
    await agent.run("Why?")
    result = await agent.switch_server("vtom_test")
    assert result.summary is None
    assert result.error == "rate limit"
    assert agent._mcp.active.config.id == "vtom_test"
    assert agent.history == []


async def test_unknown_server_keeps_conversation(tmp_path: Path) -> None:
    agent = _agent(tmp_path, *FIRST_TURN)
    await agent.run("Why?")
    with pytest.raises(NoServerError):
        await agent.switch_server("nope")
    assert len(agent.history) == 5
    assert len(_llm(agent).requests) == 2


async def test_web_shows_summary(tmp_path: Path) -> None:
    agent = _agent(tmp_path, *FIRST_TURN, LLMResponse(text="**BACKUP_DB** failed"))
    await agent.run("Why?")
    session = Session(agent._config, agent._llm, agent._mcp, agent._audit, agent, False)  # type: ignore[arg-type]
    state = WebState(session=session, messages=Messages("fr"))
    await state.use_server("vtom_test")
    event = state.transcript[-1]
    assert event["type"] == "summary"
    assert event["title"] == "Résumé conservé pour le nouveau serveur :"
    assert "<strong>BACKUP_DB</strong>" in event["html"]
    assert not state.busy


def test_chat_use_shows_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(
        monkeypatch,
        LLMResponse(text="First answer"),
        LLMResponse(text="Operator asked a question."),
        LLMResponse(text="Second answer"),
    )
    path = tmp_path / "hfv.yaml"
    data = {
        "llm": {"model": "test/scripted"},
        "default_server": "vtom_prod",
        "mcp_servers": _servers(),
        "audit": {"path": str(tmp_path / "audit.jsonl")},
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    commands = "question one\n/use vtom_test\nquestion two\n"
    result = runner.invoke(cli.app, ["chat", "-c", str(path), "--no-color"], input=commands)
    assert result.exit_code == 0, result.output
    assert "Summary kept for the new server:" in result.output
    assert "Operator asked a question." in result.output
    assert "Active server: VTOM Test (read_only)" in result.output
    assert "Second answer" in result.output

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from test_agent import JOB, FakeMCP, ScriptedLLM, _agent, _audit, _call, _config

from harness_for_vtom.agent import Session
from harness_for_vtom.errors import LLMError
from harness_for_vtom.i18n import Messages
from harness_for_vtom.llm import LLMResponse, ToolCall
from harness_for_vtom.masking import Masker
from harness_for_vtom.report import (
    REPORT_RESULT_CHARS,
    Action,
    Transcript,
    Turn,
    default_filename,
    render_report,
)

EN = Messages("en")
FR = Messages("fr")


def _render(transcript: Transcript, messages: Messages = EN, masker: Masker | None = None) -> str:
    return render_report(
        transcript, messages, model="test/model", usage_line="usage", masker=masker
    )


async def test_agent_records_turns(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="supervised")
    mcp = FakeMCP(config, result="held on srv-db01.example.com")

    async def approve(*args: Any) -> bool:
        return True

    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("list_jobs"), _call("hold_job", call_id="c2")]),
        LLMResponse(text="Done on <HOST_1>."),
        LLMResponse(text=None, tool_calls=[_call("hold_job")]),
        LLMError("boom"),
    )
    agent = _agent(config, llm, mcp, approve)
    await agent.run("hold BACKUP_DB on srv-db01.example.com")
    agent.reset()  # /clear keeps the record
    with pytest.raises(LLMError):
        await agent.run("again")

    turns = agent.transcript.turns
    assert len(turns) == 2
    first = turns[0]
    assert first.question == "hold BACKUP_DB on srv-db01.example.com"
    assert first.server_label == "VTOM Production"
    assert first.answer == "Done on srv-db01.example.com."
    assert [(a.tool, a.outcome, a.approved) for a in first.actions] == [
        ("list_jobs", "ok", False),
        ("hold_job", "ok", True),
    ]
    assert first.actions[1].arguments == JOB
    assert first.actions[1].result == "held on srv-db01.example.com"  # real values
    assert first.ended is not None
    assert turns[1].error == "boom"
    assert turns[1].answer is None
    assert agent.transcript.current is None


async def test_denied_rejected_and_invalid_are_recorded(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="supervised")
    mcp = FakeMCP(config)

    async def approve(*args: Any) -> bool:
        return False

    bad = ToolCall(id="c3", name="list_jobs", arguments=None, raw_arguments="{")
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("hold_job"), _call("nope", call_id="c2"), bad]),
        LLMResponse(text="Nothing done."),
    )
    agent = _agent(config, llm, mcp, approve)
    await agent.run("hold it")
    actions = agent.transcript.turns[0].actions
    assert [(a.tool, a.outcome) for a in actions] == [
        ("hold_job", "rejected"),
        ("nope", "error"),
        ("list_jobs", "error"),
    ]
    assert actions[2].arguments is None
    report = _render(agent.transcript)
    assert "| 1 |" in report and "rejected" in report
    assert "error: unknown tool" in report
    assert "Invalid arguments (not a JSON object)." in report


async def test_interrupted_turn(tmp_path: Path) -> None:
    config = _config(tmp_path, mode="supervised")
    mcp = FakeMCP(config)
    started = asyncio.Event()

    async def approve(*args: Any) -> bool:
        started.set()
        await asyncio.Event().wait()  # never answered
        return False

    llm = ScriptedLLM(LLMResponse(text=None, tool_calls=[_call("hold_job")]))
    agent = _agent(config, llm, mcp, approve)
    task = asyncio.create_task(agent.run("hold it"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    turn = agent.transcript.turns[0]
    assert turn.interrupted and turn.ended is not None
    assert "*Interrupted.*" in _render(agent.transcript)


def _sample() -> Transcript:
    tz = timezone(timedelta(hours=1))
    start = datetime(2026, 12, 12, 10, 0, 0, tzinfo=tz)
    code = (
        "const env = vtom.env('PROD');\n"
        "// ``` not a fence\n"
        "return env.jobs.filter(j => j.status === 'KO');"
    )
    turn = Turn(
        start,
        "vtom_prod",
        "VTOM Production",
        "supervised",
        "Why did BACKUP_DB fail on srv-db01.example.com? | check",
        actions=[
            Action(
                start + timedelta(seconds=2),
                "vtom_execute",
                {"code": code, "timeout": 30},
                "ok",
                "120 ms",
                approved=True,
                result="x" * (REPORT_RESULT_CHARS + 10),
                duration_ms=120,
            ),
        ],
        notices=["Context limit reached: 1 oldest exchange(s) removed."],
        answer="**BACKUP_DB** failed: disk full on srv-db01.example.com.",
        ended=start + timedelta(seconds=9),
    )
    return Transcript(started=start, turns=[turn])


def test_report_content() -> None:
    report = _render(_sample())
    assert report.startswith("# Harness for VTOM session report\n")
    assert "| Session start | 2026-12-12 10:00:00 +0100 |" in report
    assert "| Model | test/model |" in report
    assert "| Servers | VTOM Production (supervised) |" in report
    assert "1 (1 ok, 0 error, 0 denied, 0 rejected, 1 approved by the user)" in report
    assert "## 1. Why did BACKUP_DB fail on srv-db01.example.com? \\| check" in report
    assert "*2026-12-12 10:00:00 +0100 - 10:00:09 · server VTOM Production (supervised)*" in report
    assert "> Why did BACKUP_DB fail" in report
    assert "| 1 | 10:00:02 | `vtom_execute` | approved | ok | 120 ms |" in report
    # Multi-line code is shown as is, in a fence longer than its backtick runs.
    assert "````\nconst env = vtom.env('PROD');\n" in report
    assert '"timeout": 30' in report
    assert "[report: 10 characters omitted]" in report
    assert "**Notice:** Context limit reached" in report
    assert "### Answer\n\n**BACKUP_DB** failed" in report
    assert "srv-db01.example.com" in report


def test_report_in_french_and_masked() -> None:
    masker = Masker.from_config(_config(Path(".")).masking)
    report = _render(_sample(), FR, masker)
    assert report.startswith("# Compte rendu de session du harnais VTOM\n")
    assert "### Réponse" in report
    assert "validée" in report
    assert "srv-db01.example.com" not in report
    assert "<HOST_1>" in report
    assert "Les valeurs sensibles sont masquées" in report


def test_empty_report() -> None:
    assert "No question in this session." in _render(Transcript())
    assert default_filename(datetime(2026, 1, 2, 3, 4, 5)) == "hfv-report-20260102-030405.md"


async def test_session_export_writes_file_and_audit(tmp_path: Path) -> None:
    config = _config(tmp_path)
    mcp = FakeMCP(config)
    llm = ScriptedLLM(LLMResponse(text="All jobs are fine."))
    agent = _agent(config, llm, mcp)
    session = Session(config, llm, mcp, agent._audit, agent, False)  # type: ignore[arg-type]
    await agent.run("status?")
    written = session.export_report(tmp_path / "out" / "report.md", FR, masked=True)
    assert written.read_text(encoding="utf-8").count("All jobs are fine.") == 1
    record = next(r for r in _audit(tmp_path) if r["event"] == "report_export")
    assert record["file"] == str(written)
    assert record["masked"] is True
    assert json.dumps(record)

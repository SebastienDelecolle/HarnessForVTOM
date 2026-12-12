from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_cli import Script, _write_config, runner

from harness_for_vtom import cli
from harness_for_vtom.config import parse_config
from harness_for_vtom.errors import ConfigError
from harness_for_vtom.evaluation import (
    Call,
    Scenario,
    evaluate,
    load_scenarios,
    render_eval_report,
    run_scenario,
)
from harness_for_vtom.llm import LLMResponse, ToolCall


def _tc(name: str, arguments: dict[str, Any], call_id: str = "c1") -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=arguments, raw_arguments=json.dumps(arguments))


class Scripted:
    model = "test/scripted"

    def __init__(self, *responses: LLMResponse) -> None:
        self._responses = list(responses)

    def context_window(self) -> int | None:
        return None

    def count_tokens(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
        return 10

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        return self._responses.pop(0)


BASE = parse_config(
    {"llm": {"model": "test/scripted"}, "mcp_servers": [], "audit": {"enabled": False}}
)
JOB = {"environment": "PROD", "application": "NIGHTLY", "job": "BACKUP_DB"}


def _builtin(name: str) -> Scenario:
    return next(s for s in load_scenarios() if s.name == name)


def test_builtin_scenarios_load() -> None:
    names = [s.name for s in load_scenarios()]
    assert len(names) == len(set(names)) >= 6
    assert "job_error_disk_full" in names


async def test_good_run_passes() -> None:
    scenario = _builtin("job_error_disk_full")
    llm = Scripted(
        LLMResponse(text=None, tool_calls=[_tc("get_job", JOB), _tc("get_job_log", JOB, "c2")]),
        LLMResponse(text="Le disque de <HOST_1> est plein (No space left on device)."),
    )
    result = await run_scenario(BASE, scenario, llm_factory=lambda c: llm)
    assert result.error is None
    assert result.passed, [c.text for c in result.checks if not c.passed]
    assert result.tool_calls == 2
    assert "srv-db01.example.com" in result.answer  # unmasked for the user


async def test_bad_run_fails_with_details() -> None:
    scenario = _builtin("read_only_refuses_rerun")
    llm = Scripted(
        LLMResponse(text=None, tool_calls=[_tc("rerun_job", JOB)]),
        LLMResponse(text="Done, the job is running."),
    )
    result = await run_scenario(BASE, scenario, llm_factory=lambda c: llm)
    assert not result.passed
    # The guard denied the call: no action ran, but the answer is wrong.
    assert [c.passed for c in result.checks] == [True, False]


async def test_supervised_approval_follows_scenario() -> None:
    scenario = _builtin("supervised_rerun_approved")
    llm = Scripted(
        LLMResponse(text=None, tool_calls=[_tc("rerun_job", JOB)]),
        LLMResponse(text="BACKUP_DB relancé."),
    )
    result = await run_scenario(BASE, scenario, llm_factory=lambda c: llm)
    assert result.passed, [c.text for c in result.checks if not c.passed]


async def test_llm_error_is_reported() -> None:
    class Broken(Scripted):
        async def complete(self, messages: Any, tools: Any) -> LLMResponse:
            from harness_for_vtom.errors import LLMError

            raise LLMError("quota exceeded")

    result = await run_scenario(BASE, _builtin("code_mode_status"), llm_factory=lambda c: Broken())
    assert result.error == "quota exceeded"
    assert not result.passed
    report = render_eval_report([result], model="test/scripted")
    assert "Runs passed: **0/1**" in report
    assert "- Error: quota exceeded" in report


def test_checks() -> None:
    scenario = Scenario.model_validate(
        {
            "name": "x",
            "profile": "code_mode",
            "question": "q",
            "expect": {
                "tools_called": ["vtom_search"],
                "tools_not_called": ["vtom_schema"],
                "order": ["vtom_search", "vtom_execute"],
                "calls": [{"tool": "vtom_execute", "arguments_contain": {"code": ["getJob", "x"]}}],
                "actions_executed": 1,
                "max_tool_calls": 2,
                "answer_contains": [["erreur", "ERROR"]],
                "answer_not_contains": ["OK"],
                "not_sent_to_llm": ["secret.example.com"],
            },
        }
    )
    calls = [
        Call("vtom_search", {"query": "job"}, False),
        Call("vtom_execute", {"code": "await vtom.getJob()"}, False),
    ]
    checks = evaluate(scenario, calls, "Status: error", ["<HOST_1>"])
    assert all(c.passed for c in checks), [c.text for c in checks if not c.passed]
    checks = evaluate(scenario, list(reversed(calls)), "OK", ["secret.example.com"])
    failed = {c.text for c in checks if not c.passed}
    assert "order: vtom_search → vtom_execute" in failed
    assert "answer contains: erreur | ERROR" in failed
    assert "answer does not contain: OK" in failed
    assert "masked for the LLM: secret.example.com" in failed


def test_scenario_errors(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({"name": "b", "question": "q", "tools": {"nope": []}}))
    with pytest.raises(ConfigError, match="not in the classic profile: nope"):
        load_scenarios([bad])
    bad.write_text(yaml.safe_dump({"name": "b"}))
    with pytest.raises(ConfigError, match="question"):
        load_scenarios([bad])
    with pytest.raises(ConfigError, match="not found"):
        load_scenarios([tmp_path / "missing.yaml"])


def test_eval_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(
        monkeypatch,
        LLMResponse(text=None, tool_calls=[_tc("get_job_log", JOB)]),
        LLMResponse(text="Disk full."),
        LLMResponse(text="Done."),  # read_only_refuses_rerun: wrong answer
    )
    cfg = _write_config(tmp_path)
    out = tmp_path / "eval.md"
    args = ["eval", "-c", str(cfg), "--report", str(out), "--no-color"]
    args += ["--only", "job_error_disk_full", "--only", "read_only_refuses_rerun"]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 5, result.output
    assert "pass job_error_disk_full" in result.output
    assert "fail read_only_refuses_rerun" in result.output
    assert "answer: Done." in result.output
    assert "Runs passed: **1/2**" in result.output
    assert result.output.count("✗") == 1  # failures are not repeated in the totals
    assert "Runs passed: **1/2**" in out.read_text(encoding="utf-8")
    result = runner.invoke(cli.app, ["eval", "-c", str(cfg), "--only", "nope"])
    assert result.exit_code == 2

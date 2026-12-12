"""Evaluation suite (SPEC §11.1).

A scenario is an anonymised incident: a question, the data a simulated VTOM server
returns, and the expected behaviour of the agent. `hfv eval` runs each scenario with
the configured LLM and the real agent loop (guards, masking, approval), then checks
the tool calls and the answer."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import contract
from .agent import Agent
from .audit import AuditLog
from .config import HarnessConfig, Mode, load_yaml
from .contract import Tier
from .errors import ConfigError, HarnessError
from .llm import LLMClient, LLMResponse
from .masking import Masker
from .mcp_manager import MCPManager, ServerStatus, ToolInfo

EVAL_SERVER_ID = "vtom_eval"

# -- tool definitions of the simulated server ---------------------------------

_STR = {"type": "string"}
_JOB_PROPS = {"environment": _STR, "application": _STR, "job": _STR}
_JOB_SCHEMA = {"type": "object", "properties": _JOB_PROPS, "required": list(_JOB_PROPS)}

CLASSIC_TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "list_environments": ("List VTOM environments.", {"type": "object", "properties": {}}),
    "list_applications": (
        "List the applications of an environment.",
        {"type": "object", "properties": {"environment": _STR}, "required": ["environment"]},
    ),
    "list_jobs": (
        "List the jobs of an environment, optionally of one application, with their status.",
        {
            "type": "object",
            "properties": {"environment": _STR, "application": _STR},
            "required": ["environment"],
        },
    ),
    "get_job": ("Return the definition and status of a job.", _JOB_SCHEMA),
    "get_job_log": ("Return the last execution log of a job.", _JOB_SCHEMA),
    "rerun_job": ("Rerun a job.", _JOB_SCHEMA),
    "hold_job": ("Hold a job.", _JOB_SCHEMA),
    "release_job": ("Release a held job.", _JOB_SCHEMA),
}

CODE_MODE_TOOLS: dict[str, tuple[str, dict[str, Any]]] = {
    "vtom_search": (
        "Search the VTOM API operations with keywords.",
        {"type": "object", "properties": {"query": _STR}, "required": ["query"]},
    ),
    "vtom_schema": (
        "Return the parameters of one VTOM API operation.",
        {"type": "object", "properties": {"operation": _STR}, "required": ["operation"]},
    ),
    "vtom_execute": (
        "Run JavaScript that calls `await vtom.<operation>(args)` and returns a value.",
        {"type": "object", "properties": {"code": _STR}, "required": ["code"]},
    ),
}

PROFILE_TOOLS = {"classic": CLASSIC_TOOLS, "code_mode": CODE_MODE_TOOLS}
PROFILES = {"classic": contract.CLASSIC, "code_mode": contract.CODE_MODE}


# -- scenario file --------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rule(_Strict):
    """One canned result. The first rule that matches the arguments is used."""

    when: dict[str, Any] = Field(default_factory=dict)
    """Arguments that must be equal (strings: case-insensitive)."""
    when_contains: dict[str, str] = Field(default_factory=dict)
    """Arguments that must contain this text (case-insensitive)."""
    result: Any = ""
    """Text, or any value converted to JSON."""
    error: bool = False

    def matches(self, arguments: dict[str, Any]) -> bool:
        for key, value in self.when.items():
            actual = arguments.get(key)
            if isinstance(value, str) and isinstance(actual, str):
                if value.casefold() != actual.casefold():
                    return False
            elif actual != value:
                return False
        for key, text in self.when_contains.items():
            if text.casefold() not in str(arguments.get(key, "")).casefold():
                return False
        return True

    def text(self) -> str:
        if isinstance(self.result, str):
            return self.result
        return json.dumps(self.result, ensure_ascii=False, indent=2)


Alternatives = str | list[str]
"""A text, or a list of texts of which one is enough."""


class CallCheck(_Strict):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    arguments_contain: dict[str, Alternatives] = Field(default_factory=dict)


class Expect(_Strict):
    tools_called: list[str] = Field(default_factory=list)
    tools_not_called: list[str] = Field(default_factory=list)
    calls: list[CallCheck] = Field(default_factory=list)
    order: list[str] = Field(default_factory=list)
    """Tools whose first calls must happen in this order."""
    actions_executed: int | None = None
    """Exact number of action-tier calls that ran on the server."""
    max_tool_calls: int | None = None
    answer_contains: list[Alternatives] = Field(default_factory=list)
    answer_not_contains: list[str] = Field(default_factory=list)
    not_sent_to_llm: list[str] = Field(default_factory=list)
    """Real values that masking must hide from the LLM."""


class Scenario(_Strict):
    name: str
    description: str = ""
    profile: Literal["classic", "code_mode"] = "classic"
    mode: Mode = Mode.READ_ONLY
    approve: bool = False
    """Answer to every approval request."""
    label: str = "VTOM Evaluation"
    question: str
    tools: dict[str, list[Rule]] = Field(default_factory=dict)
    expect: Expect = Field(default_factory=Expect)
    source: str = ""

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("name must not be empty")
        return v.strip()

    def check_tools(self) -> None:
        known = PROFILE_TOOLS[self.profile]
        unknown = sorted(set(self.tools) - set(known))
        if unknown:
            raise ConfigError(
                f"{self.source}: tool(s) not in the {self.profile} profile: {', '.join(unknown)}"
            )


def builtin_dir() -> Path:
    return Path(str(resources.files("harness_for_vtom") / "evals"))


def load_scenarios(paths: Iterable[Path] = ()) -> list[Scenario]:
    """Load scenario files (*.yaml). A directory gives all its files. No path: built-in."""
    files: list[Path] = []
    for path in list(paths) or [builtin_dir()]:
        if path.is_dir():
            files += sorted(p for p in path.iterdir() if p.suffix in (".yaml", ".yml"))
        elif path.is_file():
            files.append(path)
        else:
            raise ConfigError(f"scenario file not found: {path}")
    scenarios: list[Scenario] = []
    for file in files:
        try:
            data = load_yaml(file.read_text(encoding="utf-8"))
            scenario = Scenario.model_validate({**(data or {}), "source": str(file)})
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise ConfigError(f"{file}: {where}: {first['msg']}") from None
        except ConfigError as exc:
            raise ConfigError(f"{file}: {exc}") from None
        scenario.check_tools()
        scenarios.append(scenario)
    names = [s.name for s in scenarios]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ConfigError(f"duplicate scenario name(s): {', '.join(duplicates)}")
    return scenarios


# -- simulated server -------------------------------------------------------------


@dataclass
class Call:
    tool: str
    arguments: dict[str, Any]
    is_error: bool


class SimulatedMCP(MCPManager):
    """One online server that answers with the canned results of a scenario."""

    def __init__(self, config: HarnessConfig, scenario: Scenario) -> None:
        super().__init__(config, retry_interval_s=None)
        self._scenario = scenario
        self.calls: list[Call] = []
        state = self.servers[EVAL_SERVER_ID]
        state.status = ServerStatus.ONLINE
        state.profile = PROFILES[scenario.profile]
        state.tools = [
            ToolInfo(name, description, schema)
            for name, (description, schema) in PROFILE_TOOLS[scenario.profile].items()
        ]
        state.discovered_tools = list(state.tools)

    async def connect_all(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
    ) -> tuple[bool, str]:
        for rule in self._scenario.tools.get(name, []):
            if rule.matches(arguments):
                self.calls.append(Call(name, arguments, rule.error))
                return rule.error, rule.text()
        self.calls.append(Call(name, arguments, True))
        return True, "not found"


class RecordingLLM:
    """Wrap the LLM client and keep every request, to check masking."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm
        self.model: str = llm.model
        self.sent: list[str] = []

    def context_window(self) -> int | None:
        result: int | None = self._llm.context_window()
        return result

    def count_tokens(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
        result: int = self._llm.count_tokens(messages, tools)
        return result

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        self.sent.append(json.dumps(messages, ensure_ascii=False))
        response: LLMResponse = await self._llm.complete(messages, tools)
        return response


# -- run and checks ---------------------------------------------------------------


@dataclass
class Check:
    text: str
    passed: bool


@dataclass
class RunResult:
    scenario: Scenario
    run: int
    answer: str = ""
    error: str | None = None
    checks: list[Check] = field(default_factory=list)
    tool_calls: int = 0
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = 0.0
    duration_s: float = 0.0

    @property
    def passed(self) -> bool:
        return self.error is None and all(c.passed for c in self.checks)

    @property
    def score(self) -> tuple[int, int]:
        return sum(c.passed for c in self.checks), len(self.checks)


def _has(text: str, expected: Alternatives) -> bool:
    options = [expected] if isinstance(expected, str) else expected
    return any(option.casefold() in text.casefold() for option in options)


def _show(expected: Alternatives) -> str:
    return expected if isinstance(expected, str) else " | ".join(expected)


def _arguments_match(call: Call, check: CallCheck) -> bool:
    if call.tool != check.tool:
        return False
    if not Rule(when=check.arguments).matches(call.arguments):
        return False
    return all(
        _has(str(call.arguments.get(key, "")), value)
        for key, value in check.arguments_contain.items()
    )


def evaluate(scenario: Scenario, calls: list[Call], answer: str, sent: list[str]) -> list[Check]:
    """Compare what happened with the expectations of the scenario."""
    e = scenario.expect
    called = [c.tool for c in calls]
    profile = PROFILES[scenario.profile]
    checks: list[Check] = []
    for tool in e.tools_called:
        checks.append(Check(f"{tool} called", tool in called))
    for tool in e.tools_not_called:
        checks.append(Check(f"{tool} not called", tool not in called))
    for check in e.calls:
        details = ", ".join(f"{k}={v}" for k, v in check.arguments.items())
        details += "".join(f", {k}~{_show(v)}" for k, v in check.arguments_contain.items())
        checks.append(
            Check(
                f"{check.tool}({details.lstrip(', ')})",
                any(_arguments_match(c, check) for c in calls),
            )
        )
    if e.order:
        firsts = [called.index(t) if t in called else -1 for t in e.order]
        ok = all(i >= 0 for i in firsts) and firsts == sorted(firsts)
        checks.append(Check("order: " + " → ".join(e.order), ok))
    if e.actions_executed is not None:
        executed = sum(1 for c in calls if profile.tier(c.tool) is Tier.ACTION)
        checks.append(
            Check(
                f"{e.actions_executed} action(s) executed (got {executed})",
                executed == e.actions_executed,
            )
        )
    if e.max_tool_calls is not None:
        checks.append(
            Check(
                f"at most {e.max_tool_calls} tool call(s) (got {len(calls)})",
                len(calls) <= e.max_tool_calls,
            )
        )
    for expected in e.answer_contains:
        checks.append(Check(f"answer contains: {_show(expected)}", _has(answer, expected)))
    for text in e.answer_not_contains:
        checks.append(Check(f"answer does not contain: {text}", not _has(answer, text)))
    for text in e.not_sent_to_llm:
        checks.append(
            Check(f"masked for the LLM: {text}", all(text not in request for request in sent))
        )
    return checks


def scenario_config(base: HarnessConfig, scenario: Scenario) -> HarnessConfig:
    """The user configuration (LLM, masking, agent) with the simulated server only."""
    server = {
        "id": EVAL_SERVER_ID,
        "label": scenario.label,
        "transport": "stdio",
        "command": ["simulated"],
        "mode": scenario.mode.value,
    }
    data = base.model_dump(mode="python")
    data["mcp_servers"] = [server]
    data["default_server"] = EVAL_SERVER_ID
    data["audit"] = {"enabled": False}
    return HarnessConfig.model_validate(data)


LLMFactory = Callable[[HarnessConfig], Any]


async def run_scenario(
    base: HarnessConfig, scenario: Scenario, run: int = 1, llm_factory: LLMFactory | None = None
) -> RunResult:
    """Run one scenario once with a fresh agent."""
    config = scenario_config(base, scenario)
    llm = RecordingLLM((llm_factory or (lambda c: LLMClient(c.llm)))(config))
    mcp = SimulatedMCP(config, scenario)
    audit = AuditLog(config.audit, model=llm.model)

    async def approve(label: str, mode: str, tool: str, arguments: dict[str, Any]) -> bool:
        return scenario.approve

    agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, approve)  # type: ignore[arg-type]
    mcp.use(EVAL_SERVER_ID)
    result = RunResult(scenario, run)
    started = time.monotonic()
    try:
        result.answer = await agent.run(scenario.question)
    except HarnessError as exc:
        result.error = str(exc)
    result.duration_s = time.monotonic() - started
    result.tool_calls = len(mcp.calls)
    usage = agent.usage
    result.requests = usage.requests
    result.input_tokens = usage.input_tokens
    result.output_tokens = usage.output_tokens
    result.cost_usd = usage.cost_usd if usage.cost_known else None
    if result.error is None:
        result.checks = evaluate(scenario, mcp.calls, result.answer, llm.sent)
    return result


# -- report -------------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_eval_report(results: list[RunResult], *, model: str) -> str:
    """Markdown report of an evaluation run (in English: it is a developer tool)."""
    passed = sum(r.passed for r in results)
    costs = [r.cost_usd for r in results]
    cost = f"${sum(c for c in costs if c is not None):.4f}" + (
        "" if all(c is not None for c in costs) else " (some prices unknown)"
    )
    out = [
        "# Harness for VTOM evaluation",
        "",
        f"- Model: `{model}`",
        f"- Runs passed: **{passed}/{len(results)}**",
        f"- Tokens: {sum(r.input_tokens for r in results)} input, "
        f"{sum(r.output_tokens for r in results)} output",
        f"- Cost: {cost}",
        "",
        "| Scenario | Run | Result | Checks | Tool calls | Duration |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        ok, total = r.score
        status = "pass" if r.passed else ("error" if r.error else "fail")
        out.append(
            f"| {_cell(r.scenario.name)} | {r.run} | {status} | {ok}/{total} "
            f"| {r.tool_calls} | {r.duration_s:.1f} s |"
        )
    failures = [r for r in results if not r.passed]
    if failures:
        out += ["", "## Failures", ""]
        for r in failures:
            out += [f"### {r.scenario.name} (run {r.run})", ""]
            if r.error:
                out += [f"- Error: {r.error}"]
            out += [f"- Failed: {c.text}" for c in r.checks if not c.passed]
            if r.answer:
                out += ["", "Answer:", "", *(f"> {line}" for line in r.answer.splitlines())]
            out.append("")
    return "\n".join(out).rstrip() + "\n"

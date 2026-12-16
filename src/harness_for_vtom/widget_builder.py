"""Ready-made dashboard widgets, and generation of their query by the LLM (SPEC §10.7).

The LLM sees only the documentation tools of a Code Mode server (vtom_search and
vtom_schema). It never runs code itself. The harness runs the code it writes, checks
the shape of the result and sends errors back, a few times at most."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .agent import load_system_prompt
from .config import JobQuery, WidgetConfig, WidgetDetail
from .dashboard import WidgetError, WidgetResult, detail_widget, parse
from .errors import HarnessError
from .job_search import fill, history_widget, search_widget, shape_log
from .llm import LLMClient, LLMResponse, mcp_tool_to_openai
from .masking import Masker
from .mcp_manager import MCPManager

DOC_TOOLS = ("vtom_search", "vtom_schema")
EXECUTE_TOOL = "vtom_execute"
MAX_ROUNDS = 8
"""Documentation tool rounds for one version of the code."""
ATTEMPTS = 3
"""Versions of the code: the first one and up to two fixes."""
RESULT_PREVIEW_CHARS = 1500

SHAPES = {
    "ratio": 'an object {"value": N, "total": M} with two numbers',
    "counters": 'an object {"label": N, ...}: one key per label, one number per key',
    "table": "a list of flat objects, one object per row, with string or number values",
    "text": "a string with the log text (or a list of lines)",
}
TOKENS_NOTE = (
    "The harness gives the values: write $QUERY, $ENV, $APP or $JOB where the code needs "
    "a value. Before it runs the code, the harness replaces each token with a JavaScript "
    "string literal, for example: const q = $QUERY;"
)
SEARCH_GOAL = (
    "Jobs whose name contains the text $QUERY (case-insensitive), over all environments "
    "and applications. An empty text gives all jobs. One row per job with the keys env "
    "(environment), app (application), job (job name), status, last (date or time of the "
    "last run, if the API gives it). At most 200 rows."
)
HISTORY_GOAL = (
    "The last runs of the job $JOB of application $APP in environment $ENV, newest first, "
    "at most 20. One row per run with the keys start (start date and time), end (end date "
    "and time), duration (in seconds, a number, if the API gives it), status (result of "
    "the run), exit (return code, if the API gives it)."
)
LOG_GOAL = (
    "The log (output and errors) of the last run of the job $JOB of application $APP in "
    "environment $ENV. Return the end of the log if it is long."
)

# Code that calls an operation whose name starts with one of these verbs changes VTOM.
# The verb may follow a group prefix (vtom.domain_createApplication) and the call may use
# brackets (vtom["domain_createApplication"]). Widget code runs without approval, so the
# harness refuses it before it runs. The handover also uses it to tell changes from reads.
WRITE_CALL = re.compile(
    r"\bvtom\s*(?:\.\s*|\[\s*['\"`])(?:[a-z0-9]+_)*"
    r"(?:create|update|delete|remove|set|put|post|patch|run|rerun|restart|"
    r"start|stop|kill|hold|release|pause|resume|submit|launch|execute|trigger|reset|"
    r"acknowledge|ack|enable|disable|add|insert|modify|change|cancel|import|copy|move|"
    r"rename|force|skip|unlock|lock)\w*\s*(?:['\"`]\s*\])?\s*\(",
    re.IGNORECASE,
)
CODE_BLOCK = re.compile(r"```(?:javascript|js|typescript|ts)?[ \t]*\n(.*?)```", re.DOTALL)


@dataclass(frozen=True)
class Preset:
    id: str
    kind: str
    goal: str
    """What the query returns, for the LLM (in English)."""
    columns: tuple[str, ...] = ()
    ask: bool = False
    detail_goal: str | None = None
    """ratio and counters: the objects behind the numbers, shown on a click."""
    detail_columns: tuple[str, ...] = ()
    detail_on_off: bool = False
    """The detail status shows as Started / Stopped (engines, agents)."""
    alert: bool = False


PRESETS: tuple[Preset, ...] = (
    Preset(
        "engines",
        "ratio",
        "VTOM engines: one scheduler engine per environment, its status is the "
        "engineStatus of monitoring_getEnvironmentStatus. value = engines that are started "
        "(ON / running), total = all environments. Agents are not engines.",
        detail_goal="One row per environment with the keys env (environment name) and "
        "status (engineStatus of the environment). Agents are not engines.",
        detail_columns=("env", "status"),
        detail_on_off=True,
        alert=True,
    ),
    Preset(
        "agents",
        "ratio",
        "VTOM agents (clients installed on the hosts): value = agents that are OK "
        "(connected / reachable / running), total = all agents.",
        detail_goal="All VTOM agents. One row per agent with the keys agent (name), host, "
        "status, version (if the API gives it).",
        detail_columns=("agent", "host", "status", "version"),
        detail_on_off=True,
        alert=True,
    ),
    Preset(
        "jobs_error",
        "table",
        "Jobs currently in error, over all environments. One row per job with the keys "
        "env (environment), app (application), job (job name), status, since (date or "
        "time of the error, if the API gives it).",
        ("env", "app", "job", "status", "since"),
        ask=True,
        alert=True,
    ),
    Preset(
        "dates_late",
        "table",
        "VTOM dates that are late. One row per date whose value is before the expected "
        "day, with the keys date (name), env (environments that use it, comma separated), "
        "value (YYYY-MM-DD), expected (YYYY-MM-DD: the local day of now minus the switch "
        "time of the date, 24:00 = midnight), late (days, a number > 0), type (Auto or "
        "Manual). Dates that are not late are not listed.",
        ("date", "env", "value", "expected", "late", "type"),
        ask=True,
        alert=True,
    ),
    Preset(
        "api_tokens",
        "table",
        "VTOM API tokens (security_getTokens) and their validity. One row per token with "
        "the keys token (name), status (Disabled, Expired, Expires soon (30 days or less), "
        "Pending (activation date not reached) or Valid), expires (YYYY-MM-DD), days_left "
        "(days before the expiration date, a number), activation (YYYY-MM-DD). Never "
        "return the comment or the value of a token. Rows sorted by days_left, soonest "
        "first.",
        ("token", "status", "expires", "days_left", "activation"),
        ask=True,
        alert=True,
    ),
)


def preset(preset_id: str) -> Preset | None:
    return next((p for p in PRESETS if p.id == preset_id), None)


def preset_widget(
    item: Preset,
    title: str,
    ask: str | None,
    detail_ask: str | None = None,
    detail_ask_bad: str | None = None,
) -> WidgetConfig:
    """A widget for a preset, with empty queries."""
    detail = None
    if item.detail_goal:
        detail = WidgetDetail(
            arguments={"code": ""},
            columns=list(item.detail_columns),
            ask=detail_ask,
            ask_bad=detail_ask_bad,
            on_off=item.detail_on_off,
        )
    return WidgetConfig(
        id=item.id,
        title=title,
        kind=item.kind,  # type: ignore[arg-type]
        tool=EXECUTE_TOOL,
        arguments={"code": ""},
        columns=list(item.columns),
        ask=ask if item.ask else None,
        detail=detail,
        alert=item.alert,
    )


def goal_for(widget: WidgetConfig) -> str:
    """The task given to the LLM: the preset goal, or the widget title for a custom one."""
    item = preset(widget.id)
    if item is not None and item.kind == widget.kind:
        return item.goal
    goal = f"Data for the widget titled {widget.title!r}."
    if widget.kind == "table" and widget.columns:
        goal += " Use these keys in each row: " + ", ".join(widget.columns) + "."
    return goal


def detail_goal_for(widget: WidgetConfig) -> str:
    """The task for the detail query of a ratio or counters widget."""
    item = preset(widget.id)
    if item is not None and item.kind == widget.kind and item.detail_goal:
        return item.detail_goal
    goal = (
        f"The list of the objects counted by the widget titled {widget.title!r}, "
        "one row per object, with its name and its status."
    )
    if widget.detail and widget.detail.columns:
        goal += " Use these keys in each row: " + ", ".join(widget.detail.columns) + "."
    if widget.kind == "counters" and widget.detail:
        goal += (
            f" The key {widget.detail.filter_key!r} must hold exactly the labels "
            "that the widget counts."
        )
    return goal


@dataclass
class BuildResult:
    ok: bool
    code: str = ""
    error: str | None = None
    preview: dict[str, Any] | None = None
    """WidgetResult of the last run, as a dict."""
    attempts: int = 0
    responses: list[LLMResponse] = field(default_factory=list)

    @property
    def cost_usd(self) -> float | None:
        costs = [r.usage.cost_usd for r in self.responses]
        return None if any(c is None for c in costs) else sum(c or 0.0 for c in costs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "error": self.error,
            "preview": self.preview,
            "attempts": self.attempts,
            "cost_usd": self.cost_usd,
        }


def extract_code(text: str | None) -> str | None:
    """The code in the answer: the last code block, or the whole answer if it has none."""
    if not text:
        return None
    blocks = CODE_BLOCK.findall(text)
    code = (blocks[-1] if blocks else text).strip()
    return code if "return" in code else None


def check_code(code: str) -> str | None:
    """Return why the harness refuses to run the code, or None."""
    match = WRITE_CALL.search(code)
    if match:
        call = re.sub(r"[\s\[\]'\"`(]", "", match.group(0))
        return f"the code calls {call}, which may change VTOM"
    return None


async def run_code(
    mcp: MCPManager,
    server_id: str,
    widget: WidgetConfig,
    code: str,
    *,
    values: dict[str, str] | None = None,
    text_result: bool = False,
) -> tuple[WidgetResult, str]:
    """Run the code once. Return the widget result and the raw text of the tool."""
    candidate = widget.model_copy(
        update={"tool": EXECUTE_TOOL, "arguments": {"code": code}, "path": None}
    )
    result = WidgetResult(widget.id, widget.title, widget.kind, ok=False, ask=widget.ask)
    arguments = fill({"code": code}, values or {})
    is_error, text = await mcp.call_tool(EXECUTE_TOOL, arguments, server_id=server_id)
    if is_error:
        result.error = text[:300] or "tool error"
        return result, text
    try:
        if text_result:
            log = shape_log(text, None)
            result.data = (
                log if len(log) <= RESULT_PREVIEW_CHARS else "…" + log[-RESULT_PREVIEW_CHARS:]
            )
        else:
            result.data = parse(candidate, text)
        result.ok = True
    except WidgetError as exc:
        result.error = str(exc)
    return result, text


class WidgetBuilder:
    def __init__(self, llm: LLMClient, mcp: MCPManager, server_id: str, masker: Masker) -> None:
        self._llm = llm
        self._mcp = mcp
        self._server_id = server_id
        self._masker = masker
        state = mcp.servers[server_id]
        self._doc_tools = [t for t in state.tools if t.name in DOC_TOOLS]
        execute = state.tool(EXECUTE_TOOL)
        if execute is None or len(self._doc_tools) < len(DOC_TOOLS):
            raise HarnessError(
                "widget generation needs a VTOM server in Code Mode "
                "(tools vtom_search, vtom_schema, vtom_execute)"
            )
        self._execute_description = execute.description or "(no description)"

    async def _complete(
        self, result: BuildResult, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        response = await self._llm.complete(messages, tools)
        result.responses.append(response)
        messages.append(response.to_message())
        return response

    async def _write_code(self, result: BuildResult, messages: list[dict[str, Any]]) -> str | None:
        tools = [mcp_tool_to_openai(t.name, t.description, t.input_schema) for t in self._doc_tools]
        for _ in range(MAX_ROUNDS):
            response = await self._complete(result, messages, tools)
            if not response.tool_calls:
                return extract_code(self._masker.unmask(response.text or ""))
            for call in response.tool_calls:
                if call.name not in DOC_TOOLS or call.arguments is None:
                    content = f"Error: unknown tool or invalid arguments: {call.name}"
                else:
                    arguments = self._masker.unmask_obj(call.arguments)
                    _, text = await self._mcp.call_tool(
                        call.name, arguments, server_id=self._server_id
                    )
                    content = self._masker.mask(text)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        messages.append({"role": "user", "content": "Answer now with the code only."})
        response = await self._complete(result, messages, [])
        return extract_code(self._masker.unmask(response.text or ""))

    async def build(
        self,
        widget: WidgetConfig,
        goal: str | None = None,
        *,
        values: dict[str, str] | None = None,
        text_result: bool = False,
    ) -> BuildResult:
        """Write, run and fix the query of a widget. Raise LLMError if the LLM fails.

        values: sample values of the $ tokens, for the test runs. text_result: the
        query returns a text (a job log), not widget data."""
        expected = SHAPES["text" if text_result else widget.kind]
        system = load_system_prompt("widget.md").replace(
            "{execute_description}", self._masker.mask(self._execute_description)
        )
        task = (
            f"Widget: {widget.title!r}, kind {widget.kind}.\n"
            f"Task: {goal or goal_for(widget)}\n"
            f"Return {expected}."
        )
        if values is not None:
            task += "\n" + TOKENS_NOTE
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ]
        result = BuildResult(ok=False)
        for attempt in range(1, ATTEMPTS + 1):
            result.attempts = attempt
            code = await self._write_code(result, messages)
            if code is None:
                result.error = "the answer contains no code"
                feedback = "Your answer contains no code. Answer with one ```javascript block."
            elif (refused := check_code(code)) is not None:
                result.code, result.error = code, refused
                feedback = (
                    f"The harness refused to run the code: {refused}. Use read operations only."
                )
            else:
                run, raw = await run_code(
                    self._mcp,
                    self._server_id,
                    widget,
                    code,
                    values=values,
                    text_result=text_result,
                )
                result.code, result.preview = code, run.to_dict()
                if run.ok:
                    result.ok, result.error = True, None
                    return result
                result.error = run.error
                feedback = (
                    f"The code ran and failed: {self._masker.mask(run.error or '')}\n"
                    f"Raw result (start):\n{self._masker.mask(raw[:RESULT_PREVIEW_CHARS])}\n"
                    f"Fix the code. It must return {expected}."
                )
            messages.append({"role": "user", "content": feedback})
        return result


async def build_detail(builder: WidgetBuilder, widget: WidgetConfig) -> BuildResult:
    """Write the detail query of a ratio or counters widget."""
    if widget.detail is None:
        widget = widget.model_copy(update={"detail": WidgetDetail(arguments={"code": ""})})
    return await builder.build(detail_widget(widget), detail_goal_for(widget))


async def build_search(builder: WidgetBuilder, query: JobQuery, sample: str) -> BuildResult:
    """Write the job search query. sample: the text of the test runs."""
    return await builder.build(search_widget(query), SEARCH_GOAL, values={"query": sample})


async def build_log(builder: WidgetBuilder, job: dict[str, str]) -> BuildResult:
    """Write the job log query. job: env, app and job of a real job, for the test runs."""
    widget = WidgetConfig(id="job_log", title="Job log", kind="table", tool=EXECUTE_TOOL)
    values = {k: job.get(k, "") for k in ("env", "app", "job")}
    return await builder.build(widget, LOG_GOAL, values=values, text_result=True)


async def build_history(builder: WidgetBuilder, job: dict[str, str]) -> BuildResult:
    """Write the job history query. job: env, app and job of a real job, for the test runs."""
    values = {k: job.get(k, "") for k in ("env", "app", "job")}
    return await builder.build(history_widget(JobQuery()), HISTORY_GOAL, values=values)


def describe(result: BuildResult) -> str:
    """One line for logs and the terminal."""
    if result.ok and result.preview:
        return f"ok after {result.attempts} attempt(s): {json.dumps(result.preview['data'])[:120]}"
    return f"failed after {result.attempts} attempt(s): {result.error}"

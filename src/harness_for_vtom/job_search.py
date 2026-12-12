"""Job search and job log (SPEC §10.11): two read queries of a server, without the LLM.

The operator, or the assistant, writes the queries once. The harness puts the values
in the query and runs it."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from .config import JobQuery, WidgetConfig
from .dashboard import WIDGET_TIMEOUT_S, WidgetError, WidgetResult, extract, shape
from .mcp_manager import MCPManager

TOKEN = re.compile(r"\$(QUERY|ENV|APP|JOB)\b")
MAX_QUERY_CHARS = 100
MAX_LOG_CHARS = 20000
"""The end of a long log is kept: the error is usually there."""
SEARCH_COLUMNS = ["env", "app", "job", "status", "last"]
SEARCH_ROWS = 200
HISTORY_COLUMNS = ["start", "end", "duration", "status", "exit"]
HISTORY_ROWS = 50


def fill(arguments: dict[str, Any], values: dict[str, str]) -> dict[str, Any]:
    """Put the values in the arguments. In "code", each value is a JavaScript string."""

    def put(key: str, text: str) -> str:
        def one(match: re.Match[str]) -> str:
            value = values.get(match.group(1).lower(), "")
            return json.dumps(value) if key == "code" else value

        return TOKEN.sub(one, text)

    return {k: put(k, v) if isinstance(v, str) else v for k, v in arguments.items()}


def empty(query: JobQuery | None) -> bool:
    if query is None:
        return True
    code = query.arguments.get("code")
    return isinstance(code, str) and not code.strip()


def search_widget(query: JobQuery, title: str = "Jobs") -> WidgetConfig:
    """The search query as a table widget, to check its result like a widget."""
    return WidgetConfig(
        id="job_search",
        title=title,
        kind="table",
        tool=query.tool,
        arguments=query.arguments,
        path=query.path,
        columns=SEARCH_COLUMNS,
        max_rows=SEARCH_ROWS,
    )


def history_widget(query: JobQuery, title: str = "Runs") -> WidgetConfig:
    """The history query as a table widget."""
    return WidgetConfig(
        id="job_history",
        title=title,
        kind="table",
        tool=query.tool,
        arguments=query.arguments,
        path=query.path,
        columns=HISTORY_COLUMNS,
        max_rows=HISTORY_ROWS,
    )


def log_text(value: Any) -> str:
    """The log as text: a string, a list of lines, or an object with a text field."""
    if isinstance(value, dict):
        for key in ("log", "text", "content", "output", "lines", "stdout"):
            if key in value:
                return log_text(value[key])
        return json.dumps(value, indent=2, ensure_ascii=False)
    if isinstance(value, list):
        return "\n".join(v if isinstance(v, str) else json.dumps(v) for v in value)
    return "" if value is None else str(value)


def shape_log(text: str, path: str | None) -> str:
    """Check the raw result of a log query and return the end of the log."""
    try:
        value: Any = extract(json.loads(text), path)
    except json.JSONDecodeError:
        value = text  # plain text is a valid log
    log = log_text(value)
    if not log.strip():
        raise WidgetError("the log is empty")
    return log if len(log) <= MAX_LOG_CHARS else "…\n" + log[-MAX_LOG_CHARS:]


async def _call(
    mcp: MCPManager, server_id: str, query: JobQuery, values: dict[str, str], timeout_s: float
) -> tuple[bool, str, int]:
    started = time.monotonic()
    try:
        is_error, text = await asyncio.wait_for(
            mcp.call_tool(query.tool, fill(query.arguments, values), server_id=server_id),
            timeout_s,
        )
    except TimeoutError:
        is_error, text = True, f"no answer after {timeout_s:g} s"
    except Exception as exc:
        is_error, text = True, f"{type(exc).__name__}: {exc}"
    return is_error, text, int((time.monotonic() - started) * 1000)


async def _run_table(
    mcp: MCPManager,
    server_id: str,
    query: JobQuery | None,
    widget: WidgetConfig | None,
    values: dict[str, str],
    empty_error: str,
    timeout_s: float,
) -> WidgetResult:
    result = WidgetResult(widget.id if widget else "job", "Jobs", "table", ok=False)
    if query is None or widget is None or empty(query):
        result.error = empty_error
        return result
    is_error, raw, result.duration_ms = await _call(mcp, server_id, query, values, timeout_s)
    if is_error:
        result.error = raw[:300] or "tool error"
        return result
    try:
        result.data = shape(widget, extract(json.loads(raw), widget.path))
        result.ok = True
    except json.JSONDecodeError:
        result.error = f"the result is not JSON: {raw[:120]}"
    except WidgetError as exc:
        result.error = str(exc)
    return result


async def run_search(
    mcp: MCPManager,
    server_id: str,
    query: JobQuery | None,
    text: str,
    *,
    timeout_s: float = WIDGET_TIMEOUT_S,
) -> WidgetResult:
    """Jobs whose name contains the text."""
    widget = search_widget(query) if query else None
    values = {"query": text[:MAX_QUERY_CHARS]}
    return await _run_table(
        mcp, server_id, query, widget, values, "the search code is empty", timeout_s
    )


async def run_history(
    mcp: MCPManager,
    server_id: str,
    query: JobQuery | None,
    job: dict[str, str],
    *,
    timeout_s: float = WIDGET_TIMEOUT_S,
) -> WidgetResult:
    """The last runs of a job (env, app, job)."""
    widget = history_widget(query) if query else None
    values = {k: job.get(k, "") for k in ("env", "app", "job")}
    return await _run_table(
        mcp, server_id, query, widget, values, "the history code is empty", timeout_s
    )


async def run_log(
    mcp: MCPManager,
    server_id: str,
    query: JobQuery | None,
    job: dict[str, str],
    *,
    timeout_s: float = WIDGET_TIMEOUT_S,
) -> dict[str, Any]:
    """The log of the last run of a job (env, app, job): {ok, text, error, duration_ms}."""
    if query is None or empty(query):
        return {"ok": False, "text": "", "error": "the log code is empty", "duration_ms": 0}
    values = {k: job.get(k, "") for k in ("env", "app", "job")}
    is_error, raw, duration = await _call(mcp, server_id, query, values, timeout_s)
    out: dict[str, Any] = {"ok": False, "text": "", "error": None, "duration_ms": duration}
    if is_error:
        out["error"] = raw[:300] or "tool error"
        return out
    try:
        out["text"], out["ok"] = shape_log(raw, query.path), True
    except WidgetError as exc:
        out["error"] = str(exc)
    return out

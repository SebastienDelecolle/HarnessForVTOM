"""Dashboard widgets (SPEC §10.5).

Each widget runs one tool call on a VTOM MCP server, without the LLM, and converts
the JSON result to a simple shape for display. The queries come from the
configuration file: the operator writes them and they must only read data."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .config import WidgetConfig
from .mcp_manager import MCPManager

TEXT_CELL_CHARS = 200


class WidgetError(Exception):
    """The result of a widget query has not the expected shape."""


@dataclass
class WidgetResult:
    id: str
    title: str
    kind: str
    ok: bool
    data: Any = None
    """ratio: {value, total}; counters: [[label, number], ...]; table: {columns, rows}."""
    error: str | None = None
    ask: str | None = None
    ask_bad: str | None = None
    on_off: bool = False
    has_detail: bool = False
    updated: str = field(default_factory=lambda: datetime.now().astimezone().strftime("%H:%M:%S"))
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract(value: Any, path: str | None) -> Any:
    """Follow a dotted path in a JSON value. Numbers select list items."""
    if not path:
        return value
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise WidgetError(f"path '{path}': '{part}' not found")
    return value


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise WidgetError(f"'{name}' must be a number, got {json.dumps(value)[:60]}")
    return value


def shape(widget: WidgetConfig, value: Any) -> Any:
    """Check and convert the data for the widget kind."""
    if widget.kind == "ratio":
        if isinstance(value, list | tuple) and len(value) == 2:
            value = {"value": value[0], "total": value[1]}
        if not isinstance(value, dict) or "value" not in value or "total" not in value:
            raise WidgetError('ratio: expected {"value": N, "total": M}')
        return {
            "value": _number(value["value"], "value"),
            "total": _number(value["total"], "total"),
        }
    if widget.kind == "counters":
        if isinstance(value, list):  # [{"label"|"status": ..., "count": N}, ...]
            pairs = []
            for item in value:
                if not isinstance(item, dict) or "count" not in item:
                    raise WidgetError(
                        'counters: expected {"label": N} or [{"status": ..., "count": N}]'
                    )
                label = item.get("label", item.get("status", item.get("name", "?")))
                pairs.append([str(label), _number(item["count"], "count")])
            return pairs
        if not isinstance(value, dict):
            raise WidgetError('counters: expected {"label": N}')
        return [[str(k), _number(v, str(k))] for k, v in value.items()]
    # table
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        raise WidgetError("table: expected a list of objects")
    rows = [r if isinstance(r, dict) else {"value": r} for r in value]
    columns = widget.columns or (list(rows[0]) if rows else [])
    out_rows = []
    for row in rows[: widget.max_rows]:
        out_rows.append({c: _cell(row.get(c)) for c in {*columns, *row}})
    return {"columns": columns, "rows": out_rows, "total": len(rows)}


def _cell(value: Any) -> str:
    text = "" if value is None else value if isinstance(value, str) else json.dumps(value)
    return text if len(text) <= TEXT_CELL_CHARS else text[: TEXT_CELL_CHARS - 1] + "…"


ENV_KEYS = ("env", "environment", "environmentName")
"""Row keys that hold the environment of a row."""
WATCH_VAR = "HFV_ENVS"
"""JavaScript constant put before the code of a vtom_execute query: the watched
environments, only when a filter is set. Code that counts per environment can use it
(`typeof HFV_ENVS === "undefined"` means all)."""


def watched(mcp: MCPManager, server_id: str) -> list[str]:
    """Environments watched on a server (SPEC §10.14). Empty: all."""
    state = getattr(mcp, "servers", {}).get(server_id)
    return list(state.config.environments) if state is not None else []


def scoped(tool: str, arguments: dict[str, Any], environments: list[str]) -> dict[str, Any]:
    """Arguments of a query with the watched environments before its code."""
    code = arguments.get("code")
    if not environments or tool != "vtom_execute" or not isinstance(code, str):
        return arguments
    if not code.strip():
        return arguments
    return {**arguments, "code": f"const {WATCH_VAR} = {json.dumps(environments)};\n{code}"}


def _env_of(row: Any) -> str | None:
    if isinstance(row, dict):
        for key in ENV_KEYS:
            if row.get(key) not in (None, ""):
                return str(row[key])
    return None


def keep_watched(value: Any, environments: list[str]) -> Any:
    """Keep the rows of the watched environments. Rows without environment stay."""
    if not environments or not isinstance(value, list):
        return value
    wanted = set(environments)
    return [r for r in value if _env_of(r) is None or _env_of(r) in wanted]


def parse(widget: WidgetConfig, text: str, environments: list[str] | None = None) -> Any:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise WidgetError(f"the result is not JSON: {text[:120]}") from None
    return shape(widget, keep_watched(extract(value, widget.path), environments or []))


WIDGET_TIMEOUT_S = 30.0
"""A widget query that takes longer is stopped and shown as an error."""


def empty_code(widget: WidgetConfig) -> bool:
    code = widget.arguments.get("code")
    return isinstance(code, str) and not code.strip()


async def run_widget(
    mcp: MCPManager, server_id: str, widget: WidgetConfig, *, timeout_s: float = WIDGET_TIMEOUT_S
) -> WidgetResult:
    started = time.monotonic()
    result = WidgetResult(
        widget.id,
        widget.title,
        widget.kind,
        ok=False,
        ask=widget.ask,
        ask_bad=widget.ask_bad,
        on_off=widget.on_off,
        has_detail=widget.detail is not None and not empty_code(detail_widget(widget)),
    )
    if empty_code(widget):
        result.error = "the code is empty"
        return result
    environments = watched(mcp, server_id)
    arguments = scoped(widget.tool, widget.arguments, environments)
    try:
        is_error, text = await asyncio.wait_for(
            mcp.call_tool(widget.tool, arguments, server_id=server_id), timeout_s
        )
    except TimeoutError:
        is_error, text = True, f"no answer after {timeout_s:g} s"
    except Exception as exc:
        is_error, text = True, f"{type(exc).__name__}: {exc}"
    result.duration_ms = int((time.monotonic() - started) * 1000)
    if is_error:
        result.error = text[:300] or "tool error"
        return result
    try:
        result.data = parse(widget, text, environments)
        result.ok = True
    except WidgetError as exc:
        result.error = str(exc)
    return result


async def refresh(mcp: MCPManager, server_id: str) -> list[WidgetResult]:
    """Run all widgets of a server, one at a time.

    Some servers do not answer parallel vtom_execute calls on one connection."""
    widgets = mcp.servers[server_id].config.dashboard
    return [await run_widget(mcp, server_id, w) for w in widgets]


def detail_widget(widget: WidgetConfig) -> WidgetConfig:
    """The detail query of a widget, as a table widget."""
    if widget.detail is None:
        raise WidgetError(f"widget {widget.id} has no detail query")
    d = widget.detail
    return WidgetConfig(
        id=widget.id,
        title=widget.title,
        kind="table",
        tool=d.tool,
        arguments=d.arguments,
        path=d.path,
        columns=d.columns,
        ask=d.ask,
        ask_bad=d.ask_bad,
        on_off=d.on_off,
        max_rows=min(d.max_rows, 500),
    )


async def run_detail(
    mcp: MCPManager,
    server_id: str,
    widget: WidgetConfig,
    label: str | None = None,
    *,
    timeout_s: float = WIDGET_TIMEOUT_S,
) -> WidgetResult:
    """Run the detail query. With a label (counters), keep the rows of that label."""
    table = detail_widget(widget)
    result = WidgetResult(
        widget.id,
        widget.title,
        "table",
        ok=False,
        ask=table.ask,
        ask_bad=table.ask_bad,
        on_off=table.on_off,
    )
    if empty_code(table):
        result.error = "the detail code is empty"
        return result
    started = time.monotonic()
    environments = watched(mcp, server_id)
    arguments = scoped(table.tool, table.arguments, environments)
    try:
        is_error, text = await asyncio.wait_for(
            mcp.call_tool(table.tool, arguments, server_id=server_id), timeout_s
        )
    except TimeoutError:
        is_error, text = True, f"no answer after {timeout_s:g} s"
    except Exception as exc:
        is_error, text = True, f"{type(exc).__name__}: {exc}"
    result.duration_ms = int((time.monotonic() - started) * 1000)
    if is_error:
        result.error = text[:300] or "tool error"
        return result
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        result.error = f"the result is not JSON: {text[:120]}"
        return result
    try:
        value = keep_watched(extract(value, table.path), environments)
        if label is not None and isinstance(value, list):
            key = widget.detail.filter_key if widget.detail else "status"
            value = [r for r in value if isinstance(r, dict) and str(r.get(key)) == label]
        result.data = shape(table, value)
        result.ok = True
    except WidgetError as exc:
        result.error = str(exc)
    return result

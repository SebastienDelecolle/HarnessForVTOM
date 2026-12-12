"""Shift handover (SPEC §10.12): a note for the next operator, with one LLM call.

The harness collects the facts without the LLM: the current dashboard, the alerts,
widget errors and actions of the period (audit log), and the trends. The LLM only
writes the note from these facts, masked. It has no tool."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .agent import load_system_prompt
from .contract import CLASSIC, CODE_MODE, Tier, tool_tier
from .diagnosis import LANGUAGES
from .i18n import Messages
from .llm import LLMClient, LLMResponse
from .masking import Masker
from .trends import TrendStore
from .widget_builder import WRITE_CALL

MAX_ITEMS = 40
"""Alerts, errors and actions given to the LLM: the most recent ones."""
MAX_ROWS = 15
ARGUMENT_CHARS = 300
HOURS = (4, 8, 12, 24)


@dataclass
class Facts:
    server_id: str
    server_label: str
    server_mode: str
    start: datetime
    end: datetime
    widgets: list[dict[str, Any]] = field(default_factory=list)
    """Current widget results (WidgetResult.to_dict)."""
    changes: list[tuple[str, dict[str, float], dict[str, float]]] = field(default_factory=list)
    """Widget title, values at the start of the period, values now."""
    alerts: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    """Calls that change VTOM, whatever their result."""
    failed: list[dict[str, Any]] = field(default_factory=list)
    """Other action-tier calls that were rejected, denied or failed."""
    reads: int = 0
    """Other action-tier calls that only read and succeeded (Code Mode)."""

    @property
    def hours(self) -> int:
        return round((self.end - self.start).total_seconds() / 3600)


def is_action(tool: str) -> bool:
    """True for a tool that can change VTOM, in both server profiles."""
    return tool_tier(tool, CLASSIC) is Tier.ACTION and tool_tier(tool, CODE_MODE) is Tier.ACTION


def read_audit(path: Path, start: datetime, server_id: str) -> list[dict[str, Any]]:
    """Records of the server since start. Bad lines are skipped."""
    if not path.is_file():
        return []
    records = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                record = json.loads(line)
                ts = datetime.fromisoformat(record["ts"])
            except (ValueError, KeyError, TypeError):
                continue
            if ts >= start and record.get("server_id") == server_id:
                record["_ts"] = ts
                records.append(record)
    return records


def write_calls(tool: str, arguments: Any) -> list[str] | None:
    """The operations of a call that change VTOM, or None if the call only reads.

    A classic action tool always changes VTOM. For vtom_execute, the harness looks for
    write operations in the code."""
    if tool != "vtom_execute":
        return [tool]
    code = arguments.get("code") if isinstance(arguments, dict) else arguments
    found = [re.sub(r"[\s\[\]'\"`(]", "", m.group(0)) for m in WRITE_CALL.finditer(str(code))]
    return list(dict.fromkeys(found)) or None


def _excerpt(arguments: Any, start: int = 0) -> str:
    text = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    text = " ".join(text.split())[start:]
    return text if len(text) <= ARGUMENT_CHARS else text[: ARGUMENT_CHARS - 1] + "…"


def collect(
    *,
    server_id: str,
    server_label: str,
    server_mode: str,
    audit_path: Path,
    widgets: list[dict[str, Any]],
    trends: TrendStore,
    hours: int,
    now: datetime | None = None,
) -> Facts:
    end = now or datetime.now(UTC)
    start = end - timedelta(hours=hours)
    facts = Facts(server_id, server_label, server_mode, start, end, widgets=widgets)
    for record in read_audit(audit_path, start, server_id):
        event = record.get("event")
        if event == "dashboard_alert":
            facts.alerts.append(
                {"ts": record["_ts"], "widget": record.get("widget"), "text": record.get("text")}
            )
        elif event == "dashboard_error":
            facts.errors.append(
                {"ts": record["_ts"], "widget": record.get("widget"), "text": record.get("error")}
            )
        elif event in ("tool_call", "approval", "tool_denied") and is_action(
            str(record.get("tool"))
        ):
            if event == "approval" and record.get("decision") == "approved":
                continue  # the tool_call record that follows tells the result
            status = record.get("result_status") or record.get("decision") or ""
            if event == "tool_denied":
                status = "denied"
            tool = str(record.get("tool"))
            arguments = record.get("arguments")
            calls = write_calls(tool, arguments)
            item = {"ts": record["_ts"], "tool": tool, "status": status, "calls": calls or []}
            if calls is not None:
                code = arguments.get("code") if isinstance(arguments, dict) else None
                match = WRITE_CALL.search(" ".join(str(code).split())) if code else None
                item["arguments"] = _excerpt(code or arguments, match.start() if match else 0)
                facts.actions.append(item)
            elif status == "ok":
                facts.reads += 1
            else:
                item["arguments"] = _excerpt(arguments)
                facts.failed.append(item)
    for key in ("alerts", "errors", "actions", "failed"):
        setattr(facts, key, getattr(facts, key)[-MAX_ITEMS:])
    since = start.timestamp()
    for widget in widgets:
        series = trends.points.get(trends.key(server_id, widget["id"]), [])
        points = [p for p in series if p[0] >= since]
        if len(points) >= 2 and points[0][1] != points[-1][1]:
            facts.changes.append((widget["title"], points[0][1], points[-1][1]))
    return facts


def _clock(ts: datetime, end: datetime) -> str:
    local, last = ts.astimezone(), end.astimezone()
    return local.strftime("%H:%M" if local.date() == last.date() else "%d/%m %H:%M")


def _widget_line(widget: dict[str, Any]) -> str:
    title = widget.get("title", widget.get("id"))
    if not widget.get("ok"):
        return f"- {title}: error: {widget.get('error')}"
    data: Any = widget["data"]
    kind = widget.get("kind")
    if kind == "ratio":
        return f"- {title}: {data['value']:g} / {data['total']:g}"
    if kind == "counters":
        return f"- {title}: " + ", ".join(f"{label} {n:g}" for label, n in data)
    rows = data.get("rows", [])
    lines = [f"- {title}: {data.get('total', len(rows))} row(s)"]
    for row in rows[:MAX_ROWS]:
        lines.append("  - " + ", ".join(f"{k}={v}" for k, v in row.items() if v not in ("", None)))
    return "\n".join(lines)


def _values(values: dict[str, float]) -> str:
    if set(values) == {"value", "total"}:
        return f"{values['value']:g} / {values['total']:g}"
    return ", ".join(f"{k} {v:g}" for k, v in values.items())


def facts_text(facts: Facts) -> str:
    """The facts as plain text for the LLM (not masked yet)."""
    end = facts.end
    parts = ["Dashboard now:"]
    parts += [_widget_line(w) for w in facts.widgets] or ["- (no widget)"]
    parts.append("Changes over the period (start -> now):")
    parts += [f"- {t}: {_values(a)} -> {_values(b)}" for t, a, b in facts.changes] or ["- none"]
    parts.append("Alerts of the period:")
    parts += [f"- {_clock(a['ts'], end)} {a['widget']}: {a['text']}" for a in facts.alerts] or [
        "- none"
    ]
    parts.append("Widget errors of the period:")
    parts += [f"- {_clock(e['ts'], end)} {e['widget']}: {e['text']}" for e in facts.errors] or [
        "- none"
    ]
    parts.append("Changes on VTOM in the period (time, result, write operations, code):")
    parts += [
        f"- {_clock(a['ts'], end)} [{a['status']}] {', '.join(a['calls'])}: {a['arguments']}"
        for a in facts.actions
    ] or ["- none"]
    parts.append("Rejected, denied or failed calls that only read (time, result, code):")
    parts += [
        f"- {_clock(a['ts'], end)} [{a['status']}] {a['arguments']}" for a in facts.failed
    ] or ["- none"]
    parts.append(f"Successful read calls: {facts.reads} (do not list them).")
    return "\n".join(parts)


def period_text(facts: Facts, messages: Messages) -> str:
    fmt = "%d/%m %H:%M"
    return messages(
        "ho_period",
        start=facts.start.astimezone().strftime(fmt),
        end=facts.end.astimezone().strftime(fmt),
        hours=facts.hours,
    )


def prompt(facts: Facts, messages: Messages, masker: Masker) -> str:
    values = {
        "server": facts.server_label,
        "period": period_text(facts, messages),
        "language": LANGUAGES.get(messages.language, "English"),
        "situation": messages("ho_situation"),
        "incidents": messages("ho_incidents"),
        "actions": messages("ho_actions"),
        "watch": messages("ho_watch"),
        "none": messages("ho_none"),
    }
    text = load_system_prompt("handover.md")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return masker.mask(text.replace("{facts}", facts_text(facts)))


def document(facts: Facts, body: str, messages: Messages) -> str:
    """The whole note in Markdown: title, period, LLM text, then the raw lists."""
    end = facts.end
    lines = [
        "# " + messages("ho_title", server=facts.server_label),
        "",
        period_text(facts, messages),
        "",
        body.strip(),
        "",
        "## " + messages("ho_details"),
        "",
        "### " + messages("ho_alerts", count=len(facts.alerts) + len(facts.errors)),
        "",
    ]
    titles = {w.get("id"): w.get("title") for w in facts.widgets}
    items = sorted(
        (item["ts"], f"{titles.get(item['widget']) or item['widget']}: {item['text']}")
        for item in [*facts.alerts, *facts.errors]
    )
    lines += [f"- {_clock(ts, end)} {text}" for ts, text in items] or ["- " + messages("ho_none")]
    lines += ["", "### " + messages("ho_actions_list", count=len(facts.actions)), ""]
    lines += [
        f"- {_clock(a['ts'], end)} {', '.join(f'`{c}`' for c in a['calls'])} ({a['status']})"
        for a in facts.actions
    ] or ["- " + messages("ho_none")]
    if facts.failed:
        lines += ["", "### " + messages("ho_failed", count=len(facts.failed)), ""]
        lines += [
            f"- {_clock(a['ts'], end)} `{a['tool']}` ({a['status']}): `{a['arguments']}`"
            for a in facts.failed
        ]
    lines += ["", messages("ho_reads", count=facts.reads)]
    return "\n".join(lines) + "\n"


async def write(
    llm: LLMClient, facts: Facts, messages: Messages, masker: Masker
) -> tuple[str, LLMResponse]:
    """Ask the LLM for the note. Return the whole document and the LLM response.

    Raise LLMError if the LLM fails."""
    response = await llm.complete(
        [{"role": "user", "content": prompt(facts, messages, masker)}], []
    )
    body = masker.unmask(response.text or "")
    return document(facts, body, messages), response

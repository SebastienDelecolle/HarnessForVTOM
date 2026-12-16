"""Dashboard alerts (SPEC §10.8): compare two refreshes of a widget, without the LLM.

- table: rows that were not there before (a new job in error).
- ratio: the value goes down (an engine or an agent stops).
- counters: the count of an error-like label goes up.

The first refresh of a server only sets the baseline: it gives no alert."""

from __future__ import annotations

import itertools
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .config import WidgetConfig
from .i18n import Messages

KEY_COLUMNS = ("env", "app", "job")
"""A job row is identified by these keys, not by its times or status text."""
TIME_COLUMN = re.compile(
    r"^(since|start|started|end|date|time|heure|début|debut|depuis|last|updated|duration|days)",
    re.IGNORECASE,
)
BAD_LABEL = re.compile(
    r"err|ko|fail|abort|échec|echec|\boff\b|down|crash|stop|arr[eê]t|kill|unknown|inconnu"
    r"|unreach|injoignable|lost|perdu|disconnect|déconnect|deconnect|refus|denied|timeout"
    r"|not.?run|missing|absent|invalid|expired|expiré|disabled|désactiv|desactiv",
    re.IGNORECASE,
)
"""Abnormal status labels, shown in red in the page (same list as level() in index.html)."""
GOOD_LABEL = re.compile(r"^(valid|valide|ok)$", re.IGNORECASE)
"""A new table row with this status is normal (a new valid API token): no alert."""
MAX_LISTED = 3
"""Objects named in the alert text. The others are counted."""

_ids = itertools.count(1)


@dataclass
class Alert:
    widget: str
    title: str
    text: str
    server: str
    ask: str | None = None
    """Question for the assistant, for a new row of a widget with `ask`."""
    job: dict[str, str] | None = None
    """env, app, job of the first new job row, for the Analyse button."""
    id: int = field(default_factory=lambda: next(_ids))
    time: str = field(default_factory=lambda: datetime.now().astimezone().strftime("%H:%M:%S"))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def row_key(row: dict[str, Any], columns: list[str]) -> str:
    keys = [c for c in KEY_COLUMNS if c in row]
    if "job" not in keys:
        keys = [c for c in (columns or sorted(row)) if not TIME_COLUMN.match(c)]
    return "\x1f".join(f"{k}={row.get(k, '')}" for k in keys)


def row_label(row: dict[str, Any]) -> str:
    parts = [str(row[k]) for k in KEY_COLUMNS if row.get(k)]
    if parts:
        return "/".join(parts)
    return ", ".join(str(v) for k, v in row.items() if v and not TIME_COLUMN.match(k))[:60]


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def compare(
    widget: WidgetConfig,
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    messages: Messages,
    server: str,
) -> tuple[list[Alert], list[int]]:
    """Alerts for one widget, and (table) the indexes of the new rows.

    previous and current are WidgetResult dicts. Without a usable previous result,
    or for a widget without `alert`, there is no alert."""
    if not current.get("ok"):
        return [], []
    new_rows: list[int] = []
    if widget.kind == "table" and previous and previous.get("ok"):
        columns = current["data"]["columns"]
        before = {row_key(r, columns) for r in previous["data"]["rows"]}
        new_rows = [
            i for i, r in enumerate(current["data"]["rows"]) if row_key(r, columns) not in before
        ]
    if not widget.alert or not previous or not previous.get("ok"):
        return [], new_rows
    title = widget.title
    if widget.kind == "table":
        rows = [current["data"]["rows"][i] for i in new_rows]
        rows = [r for r in rows if not GOOD_LABEL.match(str(r.get("status", "")).strip())]
        if not rows:
            return [], new_rows
        names = ", ".join(row_label(r) for r in rows[:MAX_LISTED])
        if len(rows) > MAX_LISTED:
            names += " " + messages("alert_more", count=len(rows) - MAX_LISTED)
        ask = None
        if widget.ask:
            try:
                ask = widget.ask.format_map(_Default(rows[0]))
            except (ValueError, IndexError):
                ask = None
        text = messages("alert_rows", title=title, count=len(rows), names=names)
        job = None
        if rows[0].get("job"):
            job = {k: str(rows[0].get(k) or "") for k in KEY_COLUMNS}
        return [Alert(widget.id, title, text, server, ask, job)], new_rows
    if widget.kind == "ratio":
        old, new = previous["data"], current["data"]
        if new["value"] < old["value"]:
            text = messages(
                "alert_ratio",
                title=title,
                value=_number(new["value"]),
                total=_number(new["total"]),
                previous=_number(old["value"]),
            )
            return [Alert(widget.id, title, text, server)], []
        return [], []
    # counters
    old_counts = dict(previous["data"])
    alerts = []
    for label, count in current["data"]:
        before = old_counts.get(label, 0)
        if BAD_LABEL.search(label) and count > before:
            text = messages(
                "alert_counter",
                title=title,
                label=label,
                value=_number(count),
                previous=_number(before),
            )
            alerts.append(Alert(widget.id, title, text, server))
    return alerts, []


class _Default(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"

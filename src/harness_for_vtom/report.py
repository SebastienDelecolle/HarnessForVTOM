"""Session record and Markdown report (SPEC §9.3).

The agent records each turn here with real (unmasked) values. The record is kept for
the whole session: /clear and server changes do not remove it. The report is built on
demand by `render_report`."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__
from .i18n import Messages

if TYPE_CHECKING:
    from .masking import Masker

REPORT_RESULT_CHARS = 4_000
"""Maximum characters of one tool result in the report."""
TITLE_CHARS = 80


def now() -> datetime:
    return datetime.now().astimezone()


@dataclass
class Action:
    """One tool call requested by the LLM."""

    time: datetime
    tool: str
    arguments: dict[str, Any] | None
    """Unmasked arguments. None if the LLM sent invalid JSON."""
    outcome: str
    """ok, error, denied or rejected."""
    detail: str = ""
    approved: bool = False
    """True if the user approved the call."""
    result: str | None = None
    """Unmasked result as sent to the LLM (already truncated by the agent)."""
    duration_ms: int | None = None


@dataclass
class Turn:
    """One user question and its handling."""

    started: datetime
    server_id: str
    server_label: str
    server_mode: str
    question: str
    actions: list[Action] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    answer: str | None = None
    error: str | None = None
    interrupted: bool = False
    ended: datetime | None = None


@dataclass
class Transcript:
    """All turns of a session."""

    started: datetime = field(default_factory=now)
    turns: list[Turn] = field(default_factory=list)

    @property
    def current(self) -> Turn | None:
        turn = self.turns[-1] if self.turns else None
        return turn if turn is not None and turn.ended is None else None


def default_filename(when: datetime | None = None) -> str:
    return f"hfv-report-{(when or now()).strftime('%Y%m%d-%H%M%S')}.md"


def _fmt(when: datetime | None, *, with_date: bool = True) -> str:
    if when is None:
        return "-"
    return when.strftime("%Y-%m-%d %H:%M:%S %z" if with_date else "%H:%M:%S")


def _fence(text: str, lang: str = "") -> str:
    """Code block with a fence longer than any backtick run in the text."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text.rstrip()}\n{fence}"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.strip().splitlines())


def _cell(text: str) -> str:
    """Text safe for one Markdown table cell."""
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").strip()


def _title(question: str) -> str:
    line = " ".join(question.split())
    return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 1] + "…"


class _Text:
    """Apply masking to every value written in the report, if requested."""

    def __init__(self, masker: Masker | None) -> None:
        self._masker = masker

    def __call__(self, text: str) -> str:
        return self._masker.mask(text) if self._masker is not None else text

    def obj(self, value: Any) -> Any:
        if self._masker is None:
            return value
        return json.loads(self._masker.mask(json.dumps(value, ensure_ascii=False)))


def render_report(
    transcript: Transcript,
    messages: Messages,
    *,
    model: str,
    usage_line: str,
    masker: Masker | None = None,
    exported: datetime | None = None,
) -> str:
    """Return the Markdown report of the session.

    With a masker, sensitive values are replaced by placeholders (SPEC §7)."""
    t = messages
    m = _Text(masker)
    turns = transcript.turns
    actions = [a for turn in turns for a in turn.actions]

    servers: list[str] = []
    for turn in turns:
        name = f"{m(turn.server_label)} ({turn.server_mode})"
        if name not in servers:
            servers.append(name)
    counts = {key: sum(1 for a in actions if a.outcome == key) for key in _OUTCOMES}
    approved = sum(1 for a in actions if a.approved)
    action_summary = t(
        "report_action_counts",
        total=len(actions),
        ok=counts["ok"],
        error=counts["error"],
        denied=counts["denied"],
        rejected=counts["rejected"],
        approved=approved,
    )

    out: list[str] = [f"# {t('report_title')}", ""]
    rows = [
        (t("report_started"), _fmt(transcript.started)),
        (t("report_exported"), _fmt(exported or now())),
        (t("report_model"), model),
        (t("report_servers"), ", ".join(servers) or "-"),
        (t("report_turns"), str(len(turns))),
        (t("report_actions"), action_summary),
        (t("report_usage"), usage_line),
        (t("report_version"), __version__),
    ]
    out += [f"| {t('report_field')} | {t('report_value')} |", "|---|---|"]
    out += [f"| {_cell(key)} | {_cell(value)} |" for key, value in rows]
    out.append("")
    if masker is not None:
        out += [f"*{t('report_masked_note')}*", ""]
    if not turns:
        out += [t("report_empty"), ""]

    for number, turn in enumerate(turns, start=1):
        out += [f"## {number}. {_cell(m(_title(turn.question)))}", ""]
        meta = t(
            "report_turn_meta",
            start=_fmt(turn.started),
            end=_fmt(turn.ended, with_date=False),
            server=m(turn.server_label),
            mode=turn.server_mode,
        )
        out += [f"*{meta}*", ""]
        out += [f"### {t('report_question')}", "", _quote(m(turn.question)), ""]
        if turn.actions:
            out += _actions(turn.actions, t, m)
        for notice in turn.notices:
            out += [f"> **{t('report_notice')}** {m(notice)}", ""]
        if turn.answer is not None:
            out += [f"### {t('report_answer')}", "", m(turn.answer).strip() or "-", ""]
        if turn.error is not None:
            out += [f"**{t('error')}** {m(turn.error)}", ""]
        elif turn.interrupted:
            out += [f"*{t('interrupted')}*", ""]
        elif turn.answer is None:
            out += [f"*{t('report_no_answer')}*", ""]
    return "\n".join(out).rstrip() + "\n"


_OUTCOMES = ("ok", "error", "denied", "rejected")


def _actions(actions: list[Action], t: Messages, m: _Text) -> list[str]:
    out = [f"### {t('report_actions')}", ""]
    header = (
        f"| # | {t('report_time')} | {t('tool')} | {t('report_decision')} "
        f"| {t('report_outcome')} | {t('report_duration')} |"
    )
    out += [header, "|---|---|---|---|---|---|"]
    for i, action in enumerate(actions, start=1):
        decision = t("report_approved") if action.approved else "-"
        outcome = t("outcome_" + action.outcome)
        if action.outcome in ("denied", "error") and action.detail and action.result is None:
            outcome = f"{outcome}: {m(action.detail)}"
        duration = f"{action.duration_ms} ms" if action.duration_ms is not None else "-"
        out.append(
            f"| {i} | {_fmt(action.time, with_date=False)} | `{_cell(action.tool)}` "
            f"| {_cell(decision)} | {_cell(outcome)} | {duration} |"
        )
    out.append("")
    for i, action in enumerate(actions, start=1):
        out += [f"#### {t('report_action', number=i, tool=f'`{_cell(action.tool)}`')}", ""]
        if action.arguments is None:
            out += [f"*{t('report_invalid_arguments')}*", ""]
        else:
            out += _arguments(m.obj(action.arguments), t)
        if action.result is not None:
            text = action.result
            if len(text) > REPORT_RESULT_CHARS:
                omitted = len(text) - REPORT_RESULT_CHARS
                text = text[:REPORT_RESULT_CHARS] + "\n" + t("report_cut", count=omitted)
            out += [f"**{t('report_result')}**", "", _fence(m(text)), ""]
    return out


def _arguments(arguments: dict[str, Any], t: Messages) -> list[str]:
    """Show multi-line strings (code, scripts) as is, the other arguments as JSON."""
    out = [f"**{t('report_arguments')}**", ""]
    plain = {k: v for k, v in arguments.items() if not (isinstance(v, str) and "\n" in v)}
    if plain or not arguments:
        out += [_fence(json.dumps(plain, ensure_ascii=False, indent=2), "json"), ""]
    for key, value in arguments.items():
        if key not in plain:
            out += [f"`{_cell(key)}`", "", _fence(value), ""]
    return out


def write_report(path: Path, text: str) -> Path:
    """Write the report. Create the parent directory. Return the absolute path."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.resolve()

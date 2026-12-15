"""Diagnosis of a job in error (SPEC §10.9): one prepared question for the assistant.

The question asks the LLM to read the job and its log, and to propose an action
without doing it. The guards still apply to every tool call."""

from __future__ import annotations

from .agent import load_system_prompt
from .i18n import Messages

LANGUAGES = {"fr": "French", "en": "English"}


def diagnose_prompt(env: str, app: str, job: str, messages: Messages) -> str:
    """The question sent to the LLM."""
    values = {
        "env": env or "?",
        "app": app or "?",
        "job": job,
        "language": LANGUAGES.get(messages.language, "English"),
        "cause": messages("diag_cause"),
        "evidence": messages("diag_evidence"),
        "action": messages("diag_action"),
        "confidence": messages("diag_confidence"),
    }
    text = load_system_prompt("diagnose.md")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


DATE_FIELDS = ("date", "env", "value", "expected", "late")


def diagnose_date_prompt(values: dict[str, str], messages: Messages) -> str:
    """The question sent to the LLM for a late date (SPEC §10.16)."""
    filled = {
        **{k: values.get(k) or "?" for k in DATE_FIELDS},
        "language": LANGUAGES.get(messages.language, "English"),
        "cause": messages("diag_cause"),
        "evidence": messages("diag_evidence"),
        "action": messages("diag_action"),
        "confidence": messages("diag_confidence"),
    }
    text = load_system_prompt("diagnose_date.md")
    for key, value in filled.items():
        text = text.replace("{" + key + "}", value)
    return text


def diagnose_date_title(values: dict[str, str], messages: Messages) -> str:
    return messages(
        "diag_date_title", date=values.get("date") or "?", value=values.get("value") or "?"
    )


def diagnose_title(env: str, app: str, job: str, messages: Messages) -> str:
    """What the chat shows instead of the long question."""
    return messages("diag_title", job=job, app=app or "?", env=env or "?")

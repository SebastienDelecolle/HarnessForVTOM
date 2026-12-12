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


def diagnose_title(env: str, app: str, job: str, messages: Messages) -> str:
    """What the chat shows instead of the long question."""
    return messages("diag_title", job=job, app=app or "?", env=env or "?")

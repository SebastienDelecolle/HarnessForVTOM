"""Proposed corrections (SPEC §10.15).

When an answer proposes a correction that the assistant did not make, the LLM ends it
with one line `[[FIX: ...]]`. The harness removes the line from the answer and the web
page shows the correction with two buttons: Fix and Do nothing."""

from __future__ import annotations

import re

from .i18n import Messages

_FIX_LINE = re.compile(
    r"^[ \t>*_`-]*\[\[\s*FIX\s*:\s*(.*?)\s*\]\][ \t*_`]*$", re.IGNORECASE | re.MULTILINE
)
MAX_FIX_LENGTH = 300


def split_fix(answer: str) -> tuple[str, str | None]:
    """Return the answer without the FIX lines, and the last proposed correction."""
    found = [m.group(1).strip() for m in _FIX_LINE.finditer(answer)]
    if not found:
        return answer, None
    text = _FIX_LINE.sub("", answer).rstrip()
    fix = found[-1]
    if not fix or fix.lower() in {"none", "aucune", "-", "n/a"}:
        return text, None
    return text, fix[:MAX_FIX_LENGTH]


def fix_prompt(fix: str) -> str:
    """The question sent to the LLM when the operator clicks Fix."""
    return (
        "The operator asks you to apply the correction you proposed: "
        f"{fix}\n"
        "Read the current state of the object first. If the correction is still needed, "
        "make it. Then say the result in one or two sentences. Do not propose another correction."
    )


def fix_title(fix: str, messages: Messages) -> str:
    """What the chat shows instead of the question."""
    return messages("fix_title", fix=fix)

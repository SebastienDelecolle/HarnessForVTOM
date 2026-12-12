"""Guards: decide if a tool call is allowed (SPEC §6)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

import jsonschema

from .config import Mode
from .contract import CLASSIC, Profile, Tier


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


_TABLE: dict[tuple[Tier, Mode], Decision] = {
    (Tier.READ, Mode.READ_ONLY): Decision.ALLOW,
    (Tier.READ, Mode.SUPERVISED): Decision.ALLOW,
    (Tier.READ, Mode.AUTONOMOUS): Decision.ALLOW,
    (Tier.ACTION, Mode.READ_ONLY): Decision.DENY,
    (Tier.ACTION, Mode.SUPERVISED): Decision.ASK,
    (Tier.ACTION, Mode.AUTONOMOUS): Decision.ALLOW,
}


def decide(
    tool_name: str, mode: Mode, *, interactive: bool = True, profile: Profile = CLASSIC
) -> Decision:
    """Apply the decision table. Without a TTY, ASK becomes DENY (SPEC §6.2)."""
    decision = _TABLE[(profile.tier(tool_name), mode)]
    if decision is Decision.ASK and not interactive:
        return Decision.DENY
    return decision


def validate_arguments(arguments: dict[str, Any], input_schema: dict[str, Any]) -> str | None:
    """Return None if valid, else a short error message for the LLM (SPEC §6.3)."""
    try:
        jsonschema.validate(instance=arguments, schema=input_schema)
    except jsonschema.ValidationError as exc:
        return f"invalid arguments: {exc.message}"
    return None


def is_production(server_id: str, label: str) -> bool:
    """Heuristic for red highlighting in approval prompts."""
    return "prod" in server_id.lower() or "prod" in label.lower()

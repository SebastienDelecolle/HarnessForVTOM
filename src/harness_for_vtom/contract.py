"""VTOM MCP contract definition (SPEC §5.3)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .errors import ContractError

CONTRACT_NAME = "vtom-mcp"
CONTRACT_VERSION = "1.0"


class Tier(StrEnum):
    READ = "read"
    ACTION = "action"


REQUIRED_TOOLS: Mapping[str, Tier] = {
    "get_server_info": Tier.READ,
    "list_environments": Tier.READ,
    "list_applications": Tier.READ,
    "list_jobs": Tier.READ,
    "get_job": Tier.READ,
    "get_job_log": Tier.READ,
}

OPTIONAL_TOOLS: Mapping[str, Tier] = {
    "rerun_job": Tier.ACTION,
    "hold_job": Tier.ACTION,
    "release_job": Tier.ACTION,
}


CODE_MODE_TOOLS: Mapping[str, Tier] = {
    "vtom_search": Tier.READ,  # search API operations (documentation only)
    "vtom_schema": Tier.READ,  # read the parameters of one operation
    "vtom_execute": Tier.ACTION,  # run LLM-written code against the VTOM API
}


@dataclass(frozen=True)
class Profile:
    """A family of VTOM MCP servers (SPEC §5.3 and §5.4)."""

    name: str
    required: Mapping[str, Tier]
    optional: Mapping[str, Tier]
    needs_server_info: bool

    def tier(self, tool: str) -> Tier:
        """Return the tier of a tool. Unknown tools are ACTION (deny by default)."""
        if tool in self.required:
            return self.required[tool]
        if tool in self.optional:
            return self.optional[tool]
        return Tier.ACTION

    def in_contract(self, tool: str) -> bool:
        return tool in self.required or tool in self.optional

    def missing(self, tool_names: Iterable[str]) -> list[str]:
        return sorted(set(self.required) - set(tool_names))


CLASSIC = Profile(CONTRACT_NAME, REQUIRED_TOOLS, OPTIONAL_TOOLS, needs_server_info=True)
CODE_MODE = Profile("vtom-code-mode", CODE_MODE_TOOLS, {}, needs_server_info=False)
PROFILES = (CLASSIC, CODE_MODE)


def detect_profile(tool_names: Iterable[str]) -> Profile:
    """Return the profile whose required tools are all present (SPEC §5.4).

    Raise ContractError if no profile matches."""
    names = set(tool_names)
    for profile in PROFILES:
        if not profile.missing(names):
            return profile
    details = "; ".join(f"{p.name}: missing {', '.join(p.missing(names))}" for p in PROFILES)
    raise ContractError(f"no VTOM MCP profile matches ({details})")


def tool_tier(name: str, profile: Profile = CLASSIC) -> Tier:
    """Return the tier of a tool. Unknown tools are ACTION (deny by default)."""
    return profile.tier(name)


def check_tool_names(tool_names: Iterable[str]) -> None:
    """Raise ContractError if a required tool of the classic profile is missing."""
    missing = CLASSIC.missing(tool_names)
    if missing:
        raise ContractError(f"missing required tool(s): {', '.join(missing)}")


def check_server_info(info: Mapping[str, Any]) -> None:
    """Raise ContractError if get_server_info output is not compatible."""
    if info.get("contract") != CONTRACT_NAME:
        raise ContractError(f"contract must be '{CONTRACT_NAME}', got {info.get('contract')!r}")
    version = info.get("contract_version")
    if not isinstance(version, str) or not version:
        raise ContractError("contract_version is missing")
    if version.split(".")[0] != CONTRACT_VERSION.split(".")[0]:
        raise ContractError(
            f"incompatible contract_version {version} (harness supports {CONTRACT_VERSION})"
        )

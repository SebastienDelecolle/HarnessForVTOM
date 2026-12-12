"""VTOM MCP contract definition (SPEC §5.3)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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


def tool_tier(name: str) -> Tier:
    """Return the tier of a tool. Unknown tools are ACTION (deny by default)."""
    if name in REQUIRED_TOOLS:
        return REQUIRED_TOOLS[name]
    if name in OPTIONAL_TOOLS:
        return OPTIONAL_TOOLS[name]
    return Tier.ACTION


def check_tool_names(tool_names: Iterable[str]) -> None:
    """Raise ContractError if a required tool is missing."""
    missing = sorted(set(REQUIRED_TOOLS) - set(tool_names))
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

import pytest

from harness_for_vtom.config import Mode
from harness_for_vtom.contract import (
    REQUIRED_TOOLS,
    Tier,
    check_server_info,
    check_tool_names,
    tool_tier,
)
from harness_for_vtom.errors import ContractError
from harness_for_vtom.guards import Decision, decide, validate_arguments


@pytest.mark.parametrize(
    ("tool", "mode", "expected"),
    [
        ("list_jobs", Mode.READ_ONLY, Decision.ALLOW),
        ("rerun_job", Mode.READ_ONLY, Decision.DENY),
        ("rerun_job", Mode.SUPERVISED, Decision.ASK),
        ("rerun_job", Mode.AUTONOMOUS, Decision.ALLOW),
        ("delete_everything", Mode.READ_ONLY, Decision.DENY),
    ],
)
def test_decision_table(tool: str, mode: Mode, expected: Decision) -> None:
    assert decide(tool, mode) is expected


def test_ask_becomes_deny_without_tty() -> None:
    assert decide("rerun_job", Mode.SUPERVISED, interactive=False) is Decision.DENY


def test_unknown_tool_is_action() -> None:
    assert tool_tier("custom_tool") is Tier.ACTION


def test_missing_required_tool() -> None:
    with pytest.raises(ContractError, match="get_job_log"):
        check_tool_names(set(REQUIRED_TOOLS) - {"get_job_log"})


def test_server_info_major_version() -> None:
    check_server_info({"contract": "vtom-mcp", "contract_version": "1.4"})
    with pytest.raises(ContractError, match="incompatible"):
        check_server_info({"contract": "vtom-mcp", "contract_version": "2.0"})
    with pytest.raises(ContractError, match="contract must be"):
        check_server_info({"contract": "other", "contract_version": "1.0"})


def test_validate_arguments() -> None:
    schema = {
        "type": "object",
        "properties": {"job": {"type": "string"}},
        "required": ["job"],
    }
    assert validate_arguments({"job": "J1"}, schema) is None
    assert validate_arguments({}, schema) is not None

"""Exception hierarchy and CLI exit codes (SPEC §10.3)."""

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    UNEXPECTED = 1
    CONFIG = 2
    LLM_INCOMPATIBLE = 3
    NO_SERVER = 4
    EVAL_FAILED = 5


class HarnessError(Exception):
    """Base class for all harness errors."""

    exit_code: ExitCode = ExitCode.UNEXPECTED


class ConfigError(HarnessError):
    exit_code = ExitCode.CONFIG


class LLMError(HarnessError):
    pass


class LLMIncompatibleError(LLMError):
    exit_code = ExitCode.LLM_INCOMPATIBLE


class LLMAuthError(LLMError):
    pass


class LLMRateLimitError(LLMError):
    pass


class LLMTimeoutError(LLMError):
    pass


class LLMBadToolCallError(LLMError):
    pass


class MCPError(HarnessError):
    pass


class ContractError(MCPError):
    """The server does not satisfy the VTOM MCP contract (SPEC §5.3)."""


class NoServerError(MCPError):
    exit_code = ExitCode.NO_SERVER

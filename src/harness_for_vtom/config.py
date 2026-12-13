"""Configuration loading and validation (SPEC §3)."""

from __future__ import annotations

import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .errors import ConfigError

FORBIDDEN_SECRET_KEYS = frozenset({"api_key", "token", "password", "secret"})
SERVER_ID_RE = re.compile(r"^[a-z0-9_]+$")


class Mode(StrEnum):
    READ_ONLY = "read_only"
    SUPERVISED = "supervised"
    AUTONOMOUS = "autonomous"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LLMConfig(_Strict):
    model: str
    api_base: str | None = None
    api_key_env: str | None = None
    temperature: float = 0.1
    max_tokens: int = 4096
    timeout_s: int = 120
    force_unknown_model: bool = False


class WidgetDetail(_Strict):
    """Query run when the operator clicks a ratio or counters widget (SPEC §10.5).

    It returns the list of the objects behind the numbers. It must only read VTOM data."""

    tool: str = "vtom_execute"
    arguments: dict[str, Any] = Field(default_factory=dict)
    path: str | None = None
    columns: list[str] = Field(default_factory=list)
    filter_key: str = "status"
    """counters: key of the rows compared to the clicked label."""
    ask: str | None = None
    """Question put in the chat on a row click. {key} is replaced by the row value."""
    ask_bad: str | None = None
    """Question for a row whose status is abnormal (red). Empty: `ask` is used."""
    on_off: bool = False
    """Show the status column as Started / Stopped, in the interface language.
    The raw status stays in the tooltip."""
    max_rows: int = Field(default=500, ge=1, le=2000)


class JobQuery(_Strict):
    """Job search or job log query of a server (SPEC §10.11). It must only read VTOM data.

    In the string arguments, the harness replaces $QUERY, $ENV, $APP and $JOB with the
    values. In the "code" argument, each value becomes a JavaScript string literal."""

    tool: str = "vtom_execute"
    arguments: dict[str, Any] = Field(default_factory=lambda: {"code": ""})
    path: str | None = None
    """Dotted path to the data inside the JSON result."""


class WidgetConfig(_Strict):
    """One dashboard widget (SPEC §10.5). Its query must only read VTOM data."""

    id: str
    title: str
    kind: Literal["ratio", "counters", "table"]
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    path: str | None = None
    """Dotted path to the data inside the JSON result, for example "result.items"."""
    columns: list[str] = Field(default_factory=list)
    """table: keys to show. Empty: keys of the first row."""
    ask: str | None = None
    """table: question put in the chat on a row click. {key} is replaced by the row value."""
    ask_bad: str | None = None
    """Question for a row whose status is abnormal (red). Empty: `ask` is used."""
    on_off: bool = False
    """Show the status column as Started / Stopped, in the interface language.
    The raw status stays in the tooltip."""
    max_rows: int = Field(default=50, ge=1, le=500)
    detail: WidgetDetail | None = None
    """ratio and counters: list of the objects, shown on a click."""
    alert: bool = False
    """Alert when a new row appears (table), the value goes down (ratio) or the count of
    an error label goes up (counters)."""

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not SERVER_ID_RE.match(v):
            raise ValueError("widget id must match [a-z0-9_]+")
        return v


class MCPServerConfig(_Strict):
    id: str
    label: str
    transport: Literal["http", "stdio"]
    url: str | None = None
    headers_env: dict[str, str] = Field(default_factory=dict)
    verify_tls: bool = True
    command: list[str] | None = None
    env_passthrough: list[str] = Field(default_factory=list)
    mode: Mode = Mode.READ_ONLY
    enabled: bool = True
    dashboard: list[WidgetConfig] = Field(default_factory=list)
    environments: list[str] = Field(default_factory=list)
    """Environments watched by the dashboard (SPEC §10.14). Empty: all of them."""
    job_search: JobQuery | None = None
    """Jobs whose name contains $QUERY: rows with env, app, job, status."""
    job_log: JobQuery | None = None
    """Log of the last run of the job $JOB of application $APP in environment $ENV."""
    job_history: JobQuery | None = None
    """Last runs of the job $JOB of $APP in $ENV: rows with start, end, duration, status."""

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        if not SERVER_ID_RE.match(v):
            raise ValueError("id must match [a-z0-9_]+")
        return v

    @model_validator(mode="after")
    def _check_transport(self) -> MCPServerConfig:
        if self.transport == "http" and not self.url:
            raise ValueError(f"server '{self.id}': transport 'http' requires 'url'")
        if self.transport == "stdio" and not self.command:
            raise ValueError(f"server '{self.id}': transport 'stdio' requires 'command'")
        ids = [w.id for w in self.dashboard]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"server '{self.id}': duplicate widget id(s): {', '.join(duplicates)}")
        return self


class AgentConfig(_Strict):
    max_tool_iterations: int = 25
    max_tool_result_chars: int = 20000
    max_context_tokens: int | None = Field(default=None, gt=1000)
    """Token budget for the history sent to the LLM. None: computed from the model."""
    on_server_switch: Literal["summary", "clear"] = "summary"
    """summary: carry a short summary of the conversation to the new server."""


class MaskingRule(_Strict):
    name: str
    pattern: str
    placeholder: str

    @field_validator("pattern")
    @classmethod
    def _check_pattern(cls, v: str) -> str:
        try:
            re.compile(v)
        except re.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        return v

    @field_validator("placeholder")
    @classmethod
    def _check_placeholder(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", v):
            raise ValueError("placeholder must be upper case, e.g. HOST")
        return v


BuiltinMask = Literal["ipv4", "ipv6", "email", "hostname_fqdn"]
DEFAULT_BUILTIN_MASKS: tuple[BuiltinMask, ...] = ("ipv4", "ipv6", "email", "hostname_fqdn")


class MaskingConfig(_Strict):
    enabled: bool = True
    builtin: list[BuiltinMask] = Field(default_factory=lambda: list(DEFAULT_BUILTIN_MASKS))
    custom: list[MaskingRule] = Field(default_factory=list)


class AuditConfig(_Strict):
    enabled: bool = True
    path: Path = Path("./logs/audit.jsonl")
    store_unmasked: bool = True


class UIConfig(_Strict):
    language: str = "en"
    color: bool = True


class DashboardConfig(_Strict):
    refresh_s: int = Field(default=60, ge=10)
    """Seconds between two automatic refreshes of the web dashboard."""


class HarnessConfig(_Strict):
    llm: LLMConfig
    mcp_servers: list[MCPServerConfig]
    default_server: str | None = None
    agent: AgentConfig = Field(default_factory=AgentConfig)
    masking: MaskingConfig = Field(default_factory=MaskingConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)

    @model_validator(mode="after")
    def _check_servers(self) -> HarnessConfig:
        ids = [s.id for s in self.mcp_servers]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate server id(s): {', '.join(duplicates)}")
        if self.default_server is not None:
            enabled = {s.id for s in self.mcp_servers if s.enabled}
            if self.default_server not in enabled:
                raise ValueError(
                    f"default_server '{self.default_server}' is not an enabled server id"
                )
        return self

    def server(self, server_id: str) -> MCPServerConfig:
        for s in self.mcp_servers:
            if s.id == server_id:
                return s
        raise ConfigError(f"unknown server id: {server_id}")

    def required_env_vars(self) -> list[str]:
        names: list[str] = []
        if self.llm.api_key_env:
            names.append(self.llm.api_key_env)
        for s in self.mcp_servers:
            if s.enabled:
                names.extend(s.headers_env.values())
                names.extend(s.env_passthrough)
        return names


def _find_forbidden_keys(node: Any, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if str(key).lower() in FORBIDDEN_SECRET_KEYS:
                found.append(here)
            found.extend(_find_forbidden_keys(value, here))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            found.extend(_find_forbidden_keys(item, f"{path}[{i}]"))
    return found


def default_config_paths() -> list[Path]:
    """Search order from SPEC §3.1 (excluding --config)."""
    paths: list[Path] = []
    env = os.environ.get("HFV_CONFIG")
    if env:
        paths.append(Path(env))
    paths.append(Path("hfv.yaml"))
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            paths.append(Path(appdata) / "harness-for-vtom" / "config.yaml")
    else:
        paths.append(Path.home() / ".config" / "harness-for-vtom" / "config.yaml")
    return paths


def parse_config(data: Any) -> HarnessConfig:
    """Validate a parsed YAML document."""
    if not isinstance(data, dict):
        raise ConfigError("configuration root must be a mapping")
    forbidden = _find_forbidden_keys(data)
    if forbidden:
        raise ConfigError(
            "secrets are not allowed in the configuration file. "
            f"Use *_env fields instead. Forbidden key(s): {', '.join(forbidden)}"
        )
    try:
        return HarnessConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid configuration:\n{exc}") from exc


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate keys (a later key would hide an earlier one)."""


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node)
        if key in seen:
            raise ConfigError(
                f"duplicate key '{key}' (line {key_node.start_mark.line + 1}). "
                "Merge the two blocks into one."
            )
        seen.add(key)
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,
)


def load_yaml(text: str) -> Any:
    """Parse YAML text. Raise ConfigError on a syntax error or a duplicate key."""
    try:
        return yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML: {exc}") from exc


def find_config_path(path: Path | None = None) -> Path | None:
    """First existing configuration file, or None."""
    candidates = [path] if path is not None else default_config_paths()
    return next((c for c in candidates if c.is_file()), None)


def user_config_path() -> Path:
    """Where a new configuration is created: the per-user file (SPEC §3.1)."""
    return default_config_paths()[-1]


def dump_config(config: HarnessConfig) -> str:
    """YAML text of a configuration. Default values are left out."""
    data = config.model_dump(mode="json", exclude_defaults=True)
    data.setdefault("mcp_servers", [])
    header = (
        "# Harness for VTOM configuration, written by the web settings page.\n"
        "# Never write secrets here: *_env fields hold environment variable NAMES.\n"
    )
    return header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)


def write_config(path: Path, text: str) -> None:
    """Write the file. Keep the previous version as <name>.bak."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        path.with_suffix(path.suffix + ".bak").write_text(
            path.read_text(encoding="utf-8"), encoding="utf-8"
        )
    path.write_text(text, encoding="utf-8")


def load_config(path: Path | None = None) -> HarnessConfig:
    """Load the first configuration file found."""
    candidates = [path] if path is not None else default_config_paths()
    for candidate in candidates:
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8")
            try:
                return parse_config(load_yaml(text))
            except ConfigError as exc:
                raise ConfigError(f"{candidate}: {exc}") from None
    searched = ", ".join(str(c) for c in candidates)
    raise ConfigError(f"no configuration file found (searched: {searched})")


def check_env_vars(config: HarnessConfig, environ: dict[str, str] | None = None) -> None:
    """Fail if a referenced environment variable is missing. Never print values."""
    env = os.environ if environ is None else environ
    missing = [name for name in config.required_env_vars() if name not in env]
    if missing:
        raise ConfigError(f"missing environment variable(s): {', '.join(missing)}")

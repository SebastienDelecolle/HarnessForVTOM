"""Command-line interface (SPEC §10)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.status import Status
from rich.table import Table

from . import __version__, secret_store
from .agent import Agent, Session
from .config import (
    HarnessConfig,
    check_env_vars,
    find_config_path,
    load_config,
    user_config_path,
)
from .contract import CLASSIC
from .errors import ConfigError, ExitCode, HarnessError, NoServerError
from .guards import is_production
from .i18n import Messages
from .llm import LLMClient
from .mcp_manager import MCPManager, ServerState, ServerStatus
from .report import default_filename

app = typer.Typer(
    name="hfv",
    help="Harness for VTOM - LLM-agnostic CLI agent for VTOM MCP servers. "
    "Not affiliated with Absyss.",
    no_args_is_help=True,
)
console = Console()
err = Console(stderr=True)

ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Configuration file.")]
ServerOpt = Annotated[str | None, typer.Option("--server", "-s", help="Active server id.")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Accept models of unknown capability.")]
NoColorOpt = Annotated[bool, typer.Option("--no-color", help="Disable colours.")]
VerboseOpt = Annotated[bool, typer.Option("--verbose", "-v", help="Show tool calls and logs.")]

ANSWER_PREVIEW_CHARS = 300

_t = Messages()  # interface messages; language set by _setup from ui.language


def _version(value: bool) -> None:
    if value:
        console.print(f"harness-for-vtom {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show version.")
    ] = False,
) -> None:
    """Harness for VTOM."""


# -- helpers ------------------------------------------------------------------


def _setup(
    config_path: Path | None, *, no_color: bool = False, verbose: bool = False
) -> HarnessConfig:
    """Load the configuration and configure output. Exit with code 2 on error."""
    logging.basicConfig(
        level=logging.INFO if verbose else logging.CRITICAL,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    try:
        cfg = load_config(config_path)
    except HarnessError as exc:
        _fail(exc)
    secret_store.load_into_environ(cfg.required_env_vars())
    global _t
    _t = Messages(cfg.ui.language)
    if no_color or not cfg.ui.color:
        console.no_color = True
        err.no_color = True
    return cfg


def _fail(exc: HarnessError) -> NoReturn:
    err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
    raise typer.Exit(int(exc.exit_code))


def _run(coro: Coroutine[Any, Any, int]) -> NoReturn:
    """Run a coroutine and exit with its return code."""
    try:
        code = asyncio.run(coro)
    except HarnessError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        code = 130
    raise typer.Exit(code)


def _is_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _server_label(label: str, mode: str, server_id: str) -> str:
    colour = "red" if is_production(server_id, label) else "cyan"
    return f"[bold {colour}]{escape(label)}[/] ({escape(mode)})"


def _servers_table(mcp: MCPManager, active: str | None = None) -> Table:
    table = Table(title=_t("servers_title"))
    table.add_column("")
    for col in ("id", "label", "mode", "status", "contract", "vtom", "tools", "reason"):
        table.add_column(_t(f"col_{col}"))
    colours = {
        ServerStatus.ONLINE: "green",
        ServerStatus.OFFLINE: "yellow",
        ServerStatus.REJECTED: "red",
        ServerStatus.CONNECTING: "dim",
    }
    for sid, state in mcp.servers.items():
        cfg = state.config
        table.add_row(
            "*" if sid == active else "",
            sid,
            escape(cfg.label),
            cfg.mode.value,
            f"[{colours[state.status]}]{_t('status_' + state.status.value)}[/]",
            _contract_label(state),
            state.vtom_version or "",
            str(len(state.tools)) if state.tools else "",
            escape(state.reason or ""),
        )
    return table


def _contract_label(state: ServerState) -> str:
    if state.profile is None:
        return ""
    if state.profile.needs_server_info:
        return f"{state.profile.name} {state.contract_version or ''}".strip()
    return state.profile.name


def _show_model_warning(session: Session) -> None:
    if session.forced_model:
        _show_model_warning_text(session.llm.model)


def _show_model_warning_text(model: str) -> None:
    message = _t("model_not_declared", model=model)
    err.print(f"[yellow]{_t('warning')}[/] {escape(message)}")


def _online(mcp: MCPManager) -> list[str]:
    return [sid for sid, s in mcp.servers.items() if s.status is ServerStatus.ONLINE]


async def _activate(session: Session, server_id: str) -> None:
    """Make a server active. Try to reconnect it once if it is offline."""
    mcp = session.mcp
    state = mcp.servers.get(server_id)
    if state is None:
        raise NoServerError(f"unknown or disabled server: {server_id}")
    if state.status is ServerStatus.OFFLINE:
        await mcp.connect(server_id)
    with err.status(_t("summarising")) if _is_tty() else contextlib.nullcontext():
        result = await session.agent.switch_server(server_id)
    if result.summary is not None:
        console.print(f"[dim]{escape(_t('summary_kept'))}[/]")
        console.print(Markdown(result.summary), style="dim")
    elif result.error is not None:
        err.print(f"[yellow]{escape(_t('summary_failed', error=result.error))}[/]")


def _print_active(session: Session) -> None:
    cfg = session.mcp.active.config
    console.print(_t("active_server", server=_server_label(cfg.label, cfg.mode.value, cfg.id)))


# -- terminal input -----------------------------------------------------------


class TerminalInput:
    """Line input. prompt_toolkit on a terminal, plain stdin otherwise."""

    def __init__(self) -> None:
        self._session: Any = None
        if _is_tty():
            from prompt_toolkit import PromptSession

            self._session = PromptSession()

    @property
    def interactive(self) -> bool:
        return self._session is not None

    async def read(self, prompt: str) -> str:
        """Return one line. Raise EOFError at end of input, KeyboardInterrupt on Ctrl+C."""
        if self._session is not None:
            return str(await self._session.prompt_async(prompt))
        line: str = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            raise EOFError
        return line.rstrip("\r\n")


def _print_arguments(arguments: dict[str, Any]) -> None:
    """Show arguments. Multi-line strings (for example JavaScript code) are shown as is."""
    err.print(_t("approval_arguments"))
    for key, value in arguments.items():
        if isinstance(value, str) and "\n" in value:
            err.print(f"    {escape(key)}:")
            for line in value.splitlines():
                err.print(f"      {escape(line)}", highlight=False)
        else:
            shown = json.dumps(value, ensure_ascii=False, indent=2)
            lines = shown.splitlines()
            err.print(f"    {escape(key)}: {escape(lines[0])}", highlight=False)
            for line in lines[1:]:
                err.print(f"      {escape(line)}", highlight=False)


def _make_approval(
    reader: Callable[[str], Awaitable[str]], status: list[Status]
) -> Callable[[str, str, str, dict[str, Any]], Awaitable[bool]]:
    """Build the approval prompt (SPEC §6.2)."""

    async def approve(label: str, mode: str, tool: str, arguments: dict[str, Any]) -> bool:
        for s in status:
            s.stop()
        try:
            colour = "red" if is_production("", label) else "yellow"
            err.print()
            server = _server_label(label, mode, "")
            err.print(f"[bold {colour}]{_t('approval_required', server=server)}[/]")
            err.print(_t("approval_tool", tool=f"[bold]{escape(tool)}[/]"))
            _print_arguments(arguments)
            while True:
                try:
                    answer = (await reader(_t("approval_prompt"))).strip().lower()
                except (KeyboardInterrupt, EOFError):
                    answer = "n"
                if answer in {"y", "yes", "o", "oui"}:
                    return True
                if answer in {"n", "no", "non", ""}:
                    return False
        finally:
            for s in status:
                s.start()

    return approve


def _print_notice(message: str) -> None:
    err.print(f"[yellow]{escape(message)}[/]")


def _usage_text(agent: Agent) -> str:
    """One line with the LLM usage of the session."""
    return agent.usage.text(_t)


def _export(session: Session, arg: str) -> None:
    """/export [--masked] [FILE]: write the session report."""
    masked = False
    words = arg.split(maxsplit=1)
    if words and words[0] == "--masked":
        masked = True
        arg = words[1] if len(words) > 1 else ""
    name = arg.strip().strip('"').strip("'")
    if name.startswith("-"):
        err.print(_t("export_usage"), markup=False)
        return
    path = Path(name) if name else Path(default_filename())
    try:
        written = session.export_report(path, _t, masked=masked)
    except OSError as exc:
        err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
        return
    console.print(_t("report_written", path=written), markup=False, highlight=False)


def _print_tool(name: str, outcome: str, detail: str) -> None:
    colours = {"ok": "green", "error": "red", "denied": "red", "rejected": "yellow"}
    colour = colours.get(outcome, "white")
    err.print(
        f"[dim]  {_t('tool')}[/] {escape(name)} [{colour}]{_t('outcome_' + outcome)}[/]"
        f" [dim]{escape(detail)}[/]"
    )


async def _answer(agent: Agent, question: str, *, spinner: bool, status: list[Status]) -> str:
    if not spinner:
        return await agent.run(question)
    with err.status(_t("thinking")) as s:
        status.append(s)
        try:
            return await agent.run(question)
        finally:
            status.remove(s)


# -- commands -----------------------------------------------------------------


@app.command()
def check(config: ConfigOpt = None, force: ForceOpt = False, no_color: NoColorOpt = False) -> None:
    """Validate configuration, environment variables, LLM capability and server contracts."""
    cfg = _setup(config, no_color=no_color)
    try:
        check_env_vars(cfg)
        console.print(f"[green]OK[/] {_t('check_env_ok')}")
        forced = LLMClient(cfg.llm).check_function_calling(force=force)
        if forced:
            message = _t("check_fc_forced", model=cfg.llm.model)
            console.print(f"[yellow]{_t('warning')}[/] {escape(message)}")
        else:
            console.print(f"[green]OK[/] {escape(_t('check_fc_ok', model=cfg.llm.model))}")
    except HarnessError as exc:
        _fail(exc)

    async def contracts() -> int:
        mcp = MCPManager(cfg, retry_interval_s=None)
        try:
            await mcp.connect_all()
            console.print(_servers_table(mcp))
            return int(ExitCode.OK) if _online(mcp) else int(ExitCode.NO_SERVER)
        finally:
            await mcp.close()

    _run(contracts())


@app.command()
def servers(config: ConfigOpt = None, no_color: NoColorOpt = False) -> None:
    """Connect to the servers and show status, contract version and tool count."""
    cfg = _setup(config, no_color=no_color)
    try:
        check_env_vars(cfg)
    except HarnessError as exc:
        _fail(exc)

    async def show() -> int:
        mcp = MCPManager(cfg, retry_interval_s=None)
        try:
            await mcp.connect_all()
            console.print(_servers_table(mcp))
        finally:
            await mcp.close()
        return int(ExitCode.OK)

    _run(show())


@app.command()
def tools(
    server_id: Annotated[str, typer.Argument(help="Server id.")],
    config: ConfigOpt = None,
    no_color: NoColorOpt = False,
) -> None:
    """Connect to one server and list all its tools, even if the server is rejected."""
    cfg = _setup(config, no_color=no_color)
    try:
        check_env_vars(cfg)
    except HarnessError as exc:
        _fail(exc)

    async def show() -> int:
        mcp = MCPManager(cfg, retry_interval_s=None)
        if server_id not in mcp.servers:
            _fail(NoServerError(f"unknown or disabled server: {server_id}"))
        try:
            state = await mcp.connect(server_id)
            label = escape(state.config.label)
            status_text = _t("status_" + state.status.value)
            reason = escape(state.reason or "")
            console.print(_t("server_status", label=label, status=status_text, reason=reason))
            if not state.discovered_tools:
                return int(ExitCode.NO_SERVER)
            profile = state.profile or CLASSIC
            if state.profile is not None:
                console.print(_t("profile", name=profile.name))
            table = Table(title=_t("tools_title", label=label))
            for col in ("name", "tier", "in_contract", "description"):
                table.add_column(_t(f"col_{col}"))
            for t in sorted(state.discovered_tools, key=lambda t: t.name):
                table.add_row(
                    escape(t.name),
                    profile.tier(t.name).value,
                    _t("yes") if profile.in_contract(t.name) else _t("no"),
                    escape(t.description.strip().splitlines()[0] if t.description else ""),
                )
            console.print(table)
            return int(ExitCode.OK)
        finally:
            await mcp.close()

    _run(show())


@app.command()
def chat(
    config: ConfigOpt = None,
    server: ServerOpt = None,
    force: ForceOpt = False,
    no_color: NoColorOpt = False,
    verbose: VerboseOpt = False,
) -> None:
    """Start an interactive session."""
    cfg = _setup(config, no_color=no_color, verbose=verbose)
    _run(_chat(cfg, server, force))


async def _chat(cfg: HarnessConfig, server: str | None, force: bool) -> int:
    terminal = TerminalInput()
    status: list[Status] = []
    approve = _make_approval(terminal.read, status) if terminal.interactive else None
    with err.status(_t("connecting")):
        session = await Session.open(cfg, approve=approve, force=force)
    try:
        _show_model_warning(session)
        console.print(_servers_table(session.mcp))
        if not _online(session.mcp):
            err.print(f"[bold red]{_t('error')}[/] {_t('no_server_available')}")
            return int(ExitCode.NO_SERVER)
        session.agent.on_tool = _print_tool
        session.agent.on_notice = _print_notice

        # Server selection (SPEC §5.2): --server, then default_server, then ask.
        wanted = server or cfg.default_server
        while True:
            if wanted is None:
                choices = ", ".join(_online(session.mcp))
                try:
                    wanted = (await terminal.read(_t("choose_server", choices=choices))).strip()
                except (EOFError, KeyboardInterrupt):
                    return int(ExitCode.CONFIG)
            try:
                await _activate(session, wanted)
                break
            except NoServerError as exc:
                err.print(f"[red]{escape(str(exc))}[/]")
                wanted = None
        _print_active(session)
        console.print(f"[dim]{_t('type_help')}[/]")

        while True:
            try:
                line = (await terminal.read("> ")).strip()
            except KeyboardInterrupt:
                continue
            except EOFError:
                break
            if not line:
                continue
            if line.startswith("/"):
                if not await _slash(session, line):
                    break
                continue
            try:
                answer = await _answer(
                    session.agent, line, spinner=terminal.interactive, status=status
                )
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if task is not None:
                    task.uncancel()
                err.print(f"[yellow]{_t('interrupted')}[/]")
                continue
            except HarnessError as exc:
                err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
                continue
            console.print(Markdown(answer))
    finally:
        if session.agent.usage.requests:
            err.print(f"[dim]{escape(_usage_text(session.agent))}[/]")
        await session.close()
    return int(ExitCode.OK)


async def _slash(session: Session, line: str) -> bool:
    """Run a slash command (SPEC §10.2). Return False to end the session."""
    command, _, arg = line.partition(" ")
    arg = arg.strip()
    if command in {"/exit", "/quit"}:
        return False
    if command == "/help":
        console.print(_t("help"), markup=False)
    elif command == "/servers":
        active = session.mcp.active.config.id
        console.print(_servers_table(session.mcp, active))
    elif command == "/usage":
        agent = session.agent
        console.print(_usage_text(agent), markup=False)
        line = _t("context_line", tokens=agent.context_tokens(), budget=agent.context_budget)
        console.print(line, markup=False)
    elif command == "/export":
        _export(session, arg)
    elif command == "/clear":
        session.agent.reset()
        console.print(_t("cleared"))
    elif command == "/use":
        if not arg:
            err.print(_t("use_usage"), markup=False)
        else:
            try:
                await _activate(session, arg)
                _print_active(session)
            except NoServerError as exc:
                err.print(f"[red]{escape(str(exc))}[/]")
    else:
        err.print(_t("unknown_command", command=escape(command)))
    return True


@app.command()
def web(
    config: ConfigOpt = None,
    server: ServerOpt = None,
    force: ForceOpt = False,
    port: Annotated[int, typer.Option("--port", "-p", envvar="HFV_WEB_PORT", help="Port.")] = 8765,
    host: Annotated[
        str,
        typer.Option(
            "--host",
            envvar="HFV_WEB_HOST",
            help="Listen address. 0.0.0.0 to accept other computers (service mode).",
        ),
    ] = "127.0.0.1",
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help="Host name or address the browser uses to reach the page "
            "(repeat, or HFV_WEB_ALLOWED_HOSTS=a,b).",
        ),
    ] = None,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Do not open the web browser.")
    ] = False,
    no_token: Annotated[
        bool,
        typer.Option(
            "--no-token",
            help="No access token: anyone who reaches an allowed host opens the page "
            "(trusted network only; or HFV_WEB_NO_TOKEN=1).",
        ),
    ] = False,
    verbose: VerboseOpt = False,
) -> None:
    """Start the web interface on http://127.0.0.1:PORT.

    Without a valid configuration, the page opens on the settings.
    HFV_WEB_TOKEN sets a fixed access token (service mode); else it is random."""
    logging.basicConfig(
        level=logging.INFO if verbose else logging.CRITICAL,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    path = find_config_path(config) or config or user_config_path()
    cfg: HarnessConfig | None = None
    error: str | None = None
    if path.is_file():
        try:
            cfg = load_config(path)
        except HarnessError as exc:
            error = str(exc)
    else:
        error = f"no configuration file: {path}"
    global _t
    if cfg is not None:
        _t = Messages(cfg.ui.language)
    try:
        options = web_options(host, allowed_host or [], os.environ, no_token=no_token)
    except ConfigError as exc:
        _fail(exc)
    _run(_web(cfg, path, error, server, force, port, not no_browser, options))


WILDCARD_HOSTS = ("0.0.0.0", "::", "")
MIN_TOKEN_LEN = 16
TRUE_VALUES = ("1", "true", "yes", "on")


@dataclass(frozen=True)
class WebOptions:
    """Network options of hfv web (SPEC §10.11)."""

    host: str
    extra_hosts: tuple[str, ...]
    token: str | None
    """Fixed token from HFV_WEB_TOKEN, or None for a random one."""
    require_token: bool = True
    """False with --no-token or HFV_WEB_NO_TOKEN: the page opens without a token."""

    @property
    def url_host(self) -> str:
        """Host name to print in the start URL."""
        if self.extra_hosts:
            return self.extra_hosts[0]
        return "127.0.0.1" if self.host in WILDCARD_HOSTS else self.host


def web_options(
    host: str, allowed: list[str], env: Mapping[str, str], *, no_token: bool = False
) -> WebOptions:
    """Read and check the network options. Raise ConfigError on a bad value."""
    host = host.strip()
    names: list[str] = []
    for item in [*allowed, *env.get("HFV_WEB_ALLOWED_HOSTS", "").split(",")]:
        item = item.strip().lower()
        if item and item not in names:
            names.append(item)
    local = (*WILDCARD_HOSTS, "127.0.0.1", "localhost")
    if host not in local and host.lower() not in names:
        names.insert(0, host.lower())
    token = env.get("HFV_WEB_TOKEN", "").strip() or None
    if token is not None and len(token) < MIN_TOKEN_LEN:
        raise ConfigError(f"HFV_WEB_TOKEN must have at least {MIN_TOKEN_LEN} characters")
    if host in WILDCARD_HOSTS and not names:
        raise ConfigError(
            "--host 0.0.0.0 needs --allowed-host (or HFV_WEB_ALLOWED_HOSTS): "
            "the names or addresses the browsers use to reach the page"
        )
    no_token = no_token or env.get("HFV_WEB_NO_TOKEN", "").strip().lower() in TRUE_VALUES
    return WebOptions(
        host=host or "0.0.0.0", extra_hosts=tuple(names), token=token, require_token=not no_token
    )


async def _web(
    cfg: HarnessConfig | None,
    path: Path,
    error: str | None,
    server: str | None,
    force: bool,
    port: int,
    open_browser: bool,
    options: WebOptions | None = None,
) -> int:
    import webbrowser

    import uvicorn

    from .web import WebState, create_app

    options = options or WebOptions(host="127.0.0.1", extra_hosts=(), token=None)
    state = WebState(session=None, messages=_t, config_path=path, force=force)
    if options.token is not None:
        state.token = options.token
    state.require_token = options.require_token
    state.setup_error = error
    if cfg is not None:
        with err.status(_t("connecting")):
            await state.open_session(cfg, server)
    if state.session is not None:
        _show_model_warning(state.session)
        console.print(_servers_table(state.session.mcp))
    else:
        err.print(f"[yellow]{_t('web_setup')}[/] {escape(state.setup_error or '')}")
    try:
        app_ = create_app(state, port=port, extra_hosts=options.extra_hosts)
        uv_config = uvicorn.Config(
            app_,
            host=options.host,
            port=port,
            log_level="info" if logging.getLogger().level <= logging.INFO else "warning",
            timeout_graceful_shutdown=2,
            lifespan="off",
        )
        uv_server = uvicorn.Server(uv_config)
        url = f"http://{options.url_host}:{port}/?token={state.token}"
        if not options.require_token:
            url = f"http://{options.url_host}:{port}/"
        elif options.token is not None:
            # Fixed token: do not write it to the service journal.
            url = f"http://{options.url_host}:{port}/?token=<HFV_WEB_TOKEN>"
        console.print(_t("web_started", url=url), markup=False, highlight=False)
        console.print(f"[dim]{_t('web_stop_hint')}[/]")
        if open_browser:
            webbrowser.open(url)
        state.start_dashboard()
        try:
            await uv_server.serve()
        finally:
            state.stop_dashboard()
    finally:
        session = state.session
        if session is not None and session.agent.usage.requests:
            err.print(f"[dim]{escape(_usage_text(session.agent))}[/]")
        await state.close_session()
    return int(ExitCode.OK)


@app.command("dashboard")
def dashboard_(
    server: ServerOpt = None,
    config: ConfigOpt = None,
    no_color: NoColorOpt = False,
    verbose: VerboseOpt = False,
) -> None:
    """Run the dashboard widgets of a server once and show their data (no LLM).

    Use it to write and check the widget queries of the configuration file."""
    cfg = _setup(config, no_color=no_color, verbose=verbose)
    _run(_dashboard(cfg, server))


async def _dashboard(cfg: HarnessConfig, server: str | None) -> int:
    from .dashboard import refresh

    wanted = server or cfg.default_server
    if wanted is None:
        err.print(f"[bold red]{_t('error')}[/] {_t('no_server_selected')}")
        return int(ExitCode.CONFIG)
    check_env_vars(cfg)
    mcp = MCPManager(cfg, retry_interval_s=None)
    with err.status(_t("connecting")):
        await mcp.connect_all()
    try:
        try:
            state = mcp.use(wanted)
        except NoServerError as exc:
            err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
            return int(ExitCode.NO_SERVER)
        if not state.config.dashboard:
            console.print(_t("dash_empty"), markup=False)
            return int(ExitCode.CONFIG)
        results = await refresh(mcp, wanted)
    finally:
        await mcp.close()
    for result in results:
        mark = "[green]ok[/]" if result.ok else "[red]error[/]"
        console.print(
            f"{mark} [bold]{escape(result.id)}[/] {escape(result.title)} "
            f"[dim]({result.kind}, {result.duration_ms} ms)[/]"
        )
        if result.ok:
            text = json.dumps(result.data, ensure_ascii=False)
            console.print(f"   {escape(text[:500])}", highlight=False)
        else:
            console.print(f"   [red]{escape(result.error or '')}[/]")
    return int(ExitCode.OK if all(r.ok for r in results) else ExitCode.CONFIG)


@app.command()
def handover(
    hours: Annotated[
        int, typer.Option("--hours", min=1, max=48, help="Length of the shift, in hours.")
    ] = 8,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write the note to this file.")
    ] = None,
    server: ServerOpt = None,
    config: ConfigOpt = None,
    no_color: NoColorOpt = False,
    verbose: VerboseOpt = False,
) -> None:
    """Write the shift handover note: state, incidents, actions, open points.

    The harness runs the dashboard widgets once and reads the audit log. The LLM
    writes the note from these facts, with no tool."""
    cfg = _setup(config, no_color=no_color, verbose=verbose)
    _run(_handover(cfg, server, hours, output))


async def _handover(cfg: HarnessConfig, server: str | None, hours: int, output: Path | None) -> int:
    from . import handover as ho
    from .audit import AuditLog
    from .dashboard import refresh
    from .masking import Masker
    from .trends import TrendStore

    wanted = server or cfg.default_server
    if wanted is None:
        err.print(f"[bold red]{_t('error')}[/] {_t('no_server_selected')}")
        return int(ExitCode.CONFIG)
    check_env_vars(cfg)
    mcp = MCPManager(cfg, retry_interval_s=None)
    with err.status(_t("connecting")):
        await mcp.connect_all()
    try:
        try:
            state = mcp.use(wanted)
        except NoServerError as exc:
            err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
            return int(ExitCode.NO_SERVER)
        results = await refresh(mcp, wanted)
    finally:
        await mcp.close()
    server_cfg = state.config
    messages = Messages(cfg.ui.language)
    facts = ho.collect(
        server_id=server_cfg.id,
        server_label=server_cfg.label,
        server_mode=server_cfg.mode.value,
        audit_path=cfg.audit.path,
        widgets=[r.to_dict() for r in results],
        trends=TrendStore(cfg.audit.path.parent / "trends.json"),
        hours=hours,
    )
    with err.status(messages("dash_handover_working")):
        text, response = await ho.write(
            LLMClient(cfg.llm), facts, messages, Masker.from_config(cfg.masking)
        )
    AuditLog(cfg.audit, model=cfg.llm.model).write(
        "handover",
        server_id=server_cfg.id,
        server_mode=server_cfg.mode.value,
        hours=hours,
        alerts=len(facts.alerts),
        actions=len(facts.actions),
        cost_usd=response.usage.cost_usd,
    )
    if output is not None:
        output.write_text(text, encoding="utf-8")
        err.print(str(output), markup=False, highlight=False)
    else:
        console.print(Markdown(text))
    return int(ExitCode.OK)


@app.command()
def ask(
    question: str,
    config: ConfigOpt = None,
    server: ServerOpt = None,
    force: ForceOpt = False,
    no_color: NoColorOpt = False,
    verbose: VerboseOpt = False,
    report: Annotated[
        Path | None, typer.Option("--report", help="Write the session report to this file.")
    ] = None,
    report_masked: Annotated[
        bool, typer.Option("--report-masked", help="Mask sensitive values in the report.")
    ] = False,
) -> None:
    """Ask one question, print the answer and exit.

    Without an interactive terminal, every action that needs approval is denied."""
    cfg = _setup(config, no_color=no_color, verbose=verbose)
    _run(_ask(cfg, question, server, force, verbose, report, report_masked))


@app.command()
def diagnose(
    job: str,
    env: Annotated[str, typer.Option("--env", help="Environment of the job.")] = "",
    application: Annotated[str, typer.Option("--app", help="Application of the job.")] = "",
    config: ConfigOpt = None,
    server: ServerOpt = None,
    force: ForceOpt = False,
    no_color: NoColorOpt = False,
    verbose: VerboseOpt = False,
    report: Annotated[
        Path | None, typer.Option("--report", help="Write the session report to this file.")
    ] = None,
) -> None:
    """Diagnose a job in error: cause, evidence, proposed action. Change nothing."""
    from .diagnosis import diagnose_prompt
    from .i18n import Messages

    cfg = _setup(config, no_color=no_color, verbose=verbose)
    question = diagnose_prompt(env, application, job, Messages(cfg.ui.language))
    _run(_ask(cfg, question, server, force, verbose, report, False))


async def _ask(
    cfg: HarnessConfig,
    question: str,
    server: str | None,
    force: bool,
    verbose: bool,
    report: Path | None = None,
    report_masked: bool = False,
) -> int:
    wanted = server or cfg.default_server
    if wanted is None:
        err.print(f"[bold red]{_t('error')}[/] {_t('no_server_selected')}")
        return int(ExitCode.CONFIG)
    interactive = _is_tty()
    status: list[Status] = []
    approve = None
    if interactive:
        terminal = TerminalInput()
        approve = _make_approval(terminal.read, status)
    session = await Session.open(cfg, approve=approve, force=force)
    try:
        _show_model_warning(session)
        try:
            await _activate(session, wanted)
        except NoServerError as exc:
            err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
            return int(ExitCode.NO_SERVER)
        if verbose or interactive:
            session.agent.on_tool = _print_tool
        session.agent.on_notice = _print_notice
        answer = await _answer(session.agent, question, spinner=interactive, status=status)
        if verbose:
            err.print(escape(_usage_text(session.agent)))
    finally:
        if report is not None and session.agent.transcript.turns:
            try:
                written = session.export_report(report, _t, masked=report_masked)
                err.print(_t("report_written", path=written), markup=False, highlight=False)
            except OSError as exc:
                err.print(f"[bold red]{_t('error')}[/] {escape(str(exc))}")
        await session.close()
    if sys.stdout.isatty():
        console.print(Markdown(answer))
    else:
        sys.stdout.write(answer + "\n")
    return int(ExitCode.OK)


@app.command("eval")
def eval_(
    paths: Annotated[
        list[Path] | None,
        typer.Argument(help="Scenario files or directories. Default: built-in scenarios."),
    ] = None,
    config: ConfigOpt = None,
    model: Annotated[
        str | None, typer.Option("--model", "-m", help="LLM model to evaluate.")
    ] = None,
    repeat: Annotated[int, typer.Option("--repeat", "-n", min=1, help="Runs per scenario.")] = 1,
    only: Annotated[
        list[str] | None, typer.Option("--only", help="Run only this scenario (repeatable).")
    ] = None,
    report: Annotated[
        Path | None, typer.Option("--report", help="Write a Markdown report to this file.")
    ] = None,
    force: ForceOpt = False,
    no_color: NoColorOpt = False,
    verbose: VerboseOpt = False,
) -> None:
    """Run the evaluation scenarios with the configured LLM and a simulated VTOM server.

    Each run calls the LLM and costs tokens. No real VTOM server is used."""
    cfg = _setup(config, no_color=no_color, verbose=verbose)
    _run(_eval(cfg, paths or [], model, repeat, only or [], report, force))


async def _eval(
    cfg: HarnessConfig,
    paths: list[Path],
    model: str | None,
    repeat: int,
    only: list[str],
    report: Path | None,
    force: bool,
) -> int:
    from .evaluation import load_scenarios, render_eval_report, run_scenario

    if model is not None:
        cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"model": model})})
    scenarios = load_scenarios(paths)
    if only:
        unknown = sorted(set(only) - {s.name for s in scenarios})
        if unknown:
            raise ConfigError(f"unknown scenario(s): {', '.join(unknown)}")
        scenarios = [s for s in scenarios if s.name in only]
    check_env_vars(cfg.model_copy(update={"mcp_servers": []}))
    llm = LLMClient(cfg.llm)
    if llm.check_function_calling(force=force):
        _show_model_warning_text(llm.model)
    console.print(
        f"[bold]{escape(llm.model)}[/] · {len(scenarios)} scenario(s), {repeat} run(s) each"
    )

    results = []
    for scenario in scenarios:
        for run in range(1, repeat + 1):
            with (
                err.status(f"{scenario.name} ({run}/{repeat})")
                if _is_tty()
                else (contextlib.nullcontext())
            ):
                result = await run_scenario(cfg, scenario, run)
            results.append(result)
            ok, total = result.score
            if result.passed:
                mark = "[green]pass[/]"
            elif result.error:
                mark = "[red]error[/]"
            else:
                mark = "[red]fail[/]"
            console.print(
                f"{mark} {escape(scenario.name)} [dim]#{run} {ok}/{total} checks, "
                f"{result.tool_calls} tool call(s), {result.duration_s:.1f} s[/]"
            )
            if result.error:
                console.print(f"     [red]{escape(result.error)}[/]")
            for check in result.checks:
                if not check.passed:
                    console.print(f"     [red]✗[/] {escape(check.text)}")
            if not result.passed and result.answer:
                answer = " ".join(result.answer.split())
                if len(answer) > ANSWER_PREVIEW_CHARS:
                    answer = answer[: ANSWER_PREVIEW_CHARS - 1] + "…"
                console.print(f"     [dim]answer: {escape(answer)}[/]")

    text = render_eval_report(results, model=llm.model)
    summary = [line for line in text.split("\n\n")[1].splitlines()]
    console.print("\n".join(summary), markup=False, highlight=False)
    if report is not None:
        from .report import write_report

        written = write_report(report, text)
        console.print(_t("report_written", path=written), markup=False, highlight=False)
    return int(ExitCode.OK if all(r.passed for r in results) else ExitCode.EVAL_FAILED)

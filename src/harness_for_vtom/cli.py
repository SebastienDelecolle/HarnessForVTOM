"""Command-line interface (SPEC §10)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import HarnessConfig, check_env_vars, load_config
from .errors import ExitCode, HarnessError
from .llm import LLMClient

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


def _load(config_path: Path | None) -> HarnessConfig:
    try:
        return load_config(config_path)
    except HarnessError as exc:
        err.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(int(exc.exit_code)) from exc


@app.command()
def check(config: ConfigOpt = None, force: ForceOpt = False) -> None:
    """Validate configuration, environment variables and LLM capability."""
    cfg = _load(config)
    try:
        check_env_vars(cfg)
        console.print("[green]OK[/] configuration and environment variables")
        forced = LLMClient(cfg.llm).check_function_calling(force=force)
        if forced:
            console.print(f"[yellow]WARNING[/] {cfg.llm.model}: function calling not declared")
        else:
            console.print(f"[green]OK[/] {cfg.llm.model}: function calling supported")
    except HarnessError as exc:
        err.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(int(exc.exit_code)) from exc
    # TODO: connect to servers and show contract check results.


@app.command()
def servers(config: ConfigOpt = None) -> None:
    """Show configured servers. TODO: add live status and contract version."""
    cfg = _load(config)
    table = Table(title="VTOM MCP servers")
    for col in ("id", "label", "transport", "mode", "enabled"):
        table.add_column(col)
    for s in cfg.mcp_servers:
        table.add_row(s.id, s.label, s.transport, s.mode.value, "yes" if s.enabled else "no")
    console.print(table)


@app.command()
def chat(config: ConfigOpt = None, server: ServerOpt = None, force: ForceOpt = False) -> None:
    """Start an interactive session. TODO: implement with prompt_toolkit."""
    _load(config)
    err.print("[yellow]Not implemented yet.[/]")
    raise typer.Exit(int(ExitCode.UNEXPECTED))


@app.command()
def ask(
    question: str,
    config: ConfigOpt = None,
    server: ServerOpt = None,
    force: ForceOpt = False,
) -> None:
    """Ask one question and exit. TODO: implement."""
    _load(config)
    err.print("[yellow]Not implemented yet.[/]")
    raise typer.Exit(int(ExitCode.UNEXPECTED))

"""Fake VTOM MCP server for tests (stdio). Not a real VTOM integration.

Environment variables:
- FAKE_VTOM_CONTRACT: value returned in get_server_info.contract (default "vtom-mcp").
- FAKE_VTOM_DROP: name of a required tool to leave out.

Argument "--http PORT" serves Streamable HTTP on 127.0.0.1:PORT instead of stdio.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

server = FastMCP("fake-vtom")
_drop = os.environ.get("FAKE_VTOM_DROP", "")
_held: set[str] = set()


def _tool(fn: Any) -> Any:
    if fn.__name__ != _drop:
        server.tool()(fn)
    return fn


@_tool
def get_server_info() -> dict[str, Any]:
    return {
        "contract": os.environ.get("FAKE_VTOM_CONTRACT", "vtom-mcp"),
        "contract_version": "1.0",
        "vtom_version": "7.3",
        "server_name": "fake-vtom",
        "server_version": "0.0.1",
    }


@_tool
def list_environments() -> list[str]:
    return ["PROD"]


@_tool
def list_applications(environment: str) -> list[str]:
    return ["NIGHTLY"]


@_tool
def list_jobs(environment: str, application: str | None = None) -> str:
    return "BACKUP_DB status=ERROR host=srv-db01.example.com ip=10.1.2.3"


@_tool
def get_job(environment: str, application: str, job: str) -> str:
    return f"job {job} runs on srv-db01.example.com"


@_tool
def get_job_log(environment: str, application: str, job: str) -> str:
    if job == "BIG":
        return "x" * 5000
    return "ERROR: connection refused by 10.1.2.3"


@_tool
def hold_job(environment: str, application: str, job: str) -> str:
    _held.add(job)
    return f"job {job} held"


@_tool
def fail() -> str:
    raise ValueError("boom")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--http":
        server.settings.host = "127.0.0.1"
        server.settings.port = int(sys.argv[2])
        server.run("streamable-http")
    else:
        server.run("stdio")

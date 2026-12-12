"""Fake VTOM MCP server in Code Mode for tests (stdio). Not a real VTOM integration."""

from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

server = FastMCP("fake-vtom-code-mode")
_jobs: dict[str, str] = {"BACKUP_DB": "ERROR"}


@server.tool()
def vtom_search(query: str) -> str:
    """Search VTOM API operations."""
    return "listJobs GET /jobs List jobs\nupdateJob PUT /jobs/{name} Update a job"


@server.tool()
def vtom_schema(operation: str) -> str:
    """Return the parameters of an operation."""
    return json.dumps({"operation": operation, "path": {"name": "string"}})


@server.tool()
def vtom_execute(code: str) -> str:
    """Run JavaScript against the VTOM API (fake: recognises two snippets)."""
    if "searchJobs" in code:  # job search (SPEC §10.11)
        rows = [{"env": "PROD", "app": "NIGHTLY", "job": j, "status": s} for j, s in _jobs.items()]
        return json.dumps(rows)
    if "jobHistory" in code:
        runs = [
            {"start": f"2026-12-1{d}T02:00:00", "duration": 60 * d, "status": "OK"} for d in (2, 1)
        ]
        return json.dumps(runs)
    if "jobLog" in code:
        return json.dumps({"log": "start\nERROR: disk full\n" + code})
    if "updateJob" in code:
        _jobs["BACKUP_DB"] = "WAITING"
        return json.dumps({"updated": "BACKUP_DB", "host": "srv-db01.example.com"})
    return json.dumps(_jobs)


if __name__ == "__main__":
    server.run("stdio")

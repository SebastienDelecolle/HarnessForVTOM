"""Starter code of the recommended widgets and job queries, run with Node on fake data."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from harness_for_vtom.config import JobQuery, WidgetConfig
from harness_for_vtom.dashboard import shape
from harness_for_vtom.job_search import fill, history_widget, search_widget, shape_log
from harness_for_vtom.starters import STARTERS, starter
from harness_for_vtom.widget_builder import check_code

NODE = shutil.which("node")

# Answers of the fake VTOM API, with the field names seen on a VTOM MCP server.
FAKE_API = """
const calls = [];
const vtom = {
  monitoring_getDomainJobsStatus: async (a) => { calls.push(["jobs", a]); return [
    {environment: "PROD", application: "NIGHTLY", name: "BACKUP_DB", status: "Error",
     endDate: "2026-12-12T02:10:00"},
    {environment: "PROD", application: "NIGHTLY", name: "PURGE", status: "Running",
     beginDate: "2026-12-12T05:12:00"},
    {environment: "PROD", application: "HR", name: "EXPORT", status: "Finished"},
    {environment: "TEST", application: "HR", name: "EXPORT_TEST", status: "Finished"},
  ]; },
  domain_getEnvironments: async () => [{name: "PROD"}, {name: "TEST"}],
  monitoring_getEnvironmentStatus: async (a) => {
    if (a.environment === "TEST") throw new Error("engine unreachable");
    return {name: a.environment, engineStatus: "Running"};
  },
  monitoring_getAgentsStatus: async () => ({items: [
    {name: "localhost", host: "srv1", status: "Running", version: "7.0"},
    {name: "agent2", physicalName: "srv2", status: "Stopped"},
  ]}),
  monitoring_getJobLastLog: async (a) => {
    calls.push(["log", a]);
    if (a.logtype === "stderr") throw new Error("no stderr");
    return {content: "start\\nERROR: disk full"};
  },
  monitoring_getJobLogs: async (a) => { calls.push(["logs", a]); return [
    {logid: "261212-085334", status: "Error", returnCode: 2},
    {beginDate: "2026-12-11T08:53:00", endDate: "2026-12-11T09:00:00", duration: 420,
     status: "Finished", returnCode: 0},
  ]; },
};
"""


def run(code: str, values: dict[str, str] | None = None) -> tuple[Any, list[Any]]:
    assert NODE is not None
    filled = fill({"code": code}, values or {})["code"]
    script = (
        FAKE_API
        + "(async () => {\n"
        + filled
        + "\n})().then((r) => console.log(JSON.stringify({r, calls})),"
        + " (e) => { console.error(e); process.exit(1); });"
    )
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    return data["r"], data["calls"]


def test_starters_only_read() -> None:
    for key, code in STARTERS.items():
        assert check_code(code) is None, key
        assert "return" in code, key
    assert starter("engines") != "" and starter("nope") == ""


pytestmark_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _w(kind: str, **kw: Any) -> WidgetConfig:
    return WidgetConfig(id="w", title="W", kind=kind, tool="vtom_execute", **kw)  # type: ignore[arg-type]


@pytestmark_node
def test_widget_starters(tmp_path: Path) -> None:
    value, _ = run(STARTERS["job_status"])
    assert shape(_w("counters"), value) == [["Error", 1]]  # problems only
    rows, _ = run(STARTERS["job_status.detail"])
    assert rows == [{"env": "PROD", "app": "NIGHTLY", "job": "BACKUP_DB", "status": "Error"}]
    errors, _ = run(STARTERS["jobs_error"])
    assert errors == [
        {"env": "PROD", "app": "NIGHTLY", "job": "BACKUP_DB", "status": "Error",
         "since": "2026-12-12T02:10:00"}
    ]  # fmt: skip
    engines, _ = run(STARTERS["engines"])
    assert shape(_w("ratio"), engines) == {"value": 1, "total": 2}
    detail_e, _ = run(STARTERS["engines.detail"])
    assert detail_e == [{"env": "PROD", "status": "Running"}, {"env": "TEST", "status": "Unknown"}]
    agents, _ = run(STARTERS["agents"])
    assert shape(_w("ratio"), agents) == {"value": 1, "total": 2}
    detail, _ = run(STARTERS["agents.detail"])
    assert detail[1] == {"agent": "agent2", "host": "srv2", "status": "Stopped", "version": ""}
    for code in (STARTERS["jobs_error"], STARTERS["agents.detail"]):
        shape(_w("table"), run(code)[0])  # flat rows


@pytestmark_node
def test_job_starters() -> None:
    found, _ = run(STARTERS["job_search"], {"query": "export"})
    assert [r["job"] for r in found] == ["EXPORT", "EXPORT_TEST"]
    shape(search_widget(JobQuery()), found)
    job = {"env": "PROD", "app": "NIGHTLY", "job": "BACKUP_DB"}
    log, calls = run(STARTERS["job_log"], job)
    assert calls[0] == ["log", {"environment": "PROD", "application": "NIGHTLY",
                                "job": "BACKUP_DB", "logtype": "stdout"}]  # fmt: skip
    assert shape_log(json.dumps(log), None) == (
        "--- stdout ---\nstart\nERROR: disk full\n--- stderr: no stderr"
    )
    runs, _ = run(STARTERS["job_history"], job)
    assert runs[0]["start"] == "2026-12-12T08:53:34" and runs[0]["exit"] == "2"
    assert runs[1]["duration"] == 420 and runs[1]["status"] == "Finished"
    shape(history_widget(JobQuery()), runs)

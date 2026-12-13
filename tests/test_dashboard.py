from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml
from test_agent import FAKE_SERVER, FakeMCP, ScriptedLLM, _audit
from test_cli import Script, runner
from test_web import _client

from harness_for_vtom import cli
from harness_for_vtom.agent import Agent, Session
from harness_for_vtom.audit import AuditLog
from harness_for_vtom.config import HarnessConfig, WidgetConfig, parse_config
from harness_for_vtom.dashboard import WidgetError, extract, parse, run_widget
from harness_for_vtom.errors import ConfigError
from harness_for_vtom.i18n import Messages
from harness_for_vtom.masking import Masker
from harness_for_vtom.web import WebState

WIDGETS: list[dict[str, Any]] = [
    {
        "id": "engines",
        "title": "Engines ON",
        "kind": "ratio",
        "tool": "vtom_execute",
        "arguments": {"code": "engines"},
    },
    {
        "id": "statuses",
        "title": "Jobs by status",
        "kind": "counters",
        "tool": "vtom_execute",
        "arguments": {"code": "statuses"},
        "path": "result",
    },
    {
        "id": "errors",
        "title": "Jobs in error",
        "kind": "table",
        "tool": "vtom_execute",
        "arguments": {"code": "errors"},
        "columns": ["job", "status"],
        "ask": "Why did job {job} of {app} fail?",
    },
]


def _w(**fields: Any) -> WidgetConfig:
    return WidgetConfig.model_validate(
        {"id": "w", "title": "W", "kind": "table", "tool": "t", **fields}
    )


def test_shapes() -> None:
    ratio = _w(kind="ratio")
    assert parse(ratio, '{"value": 3, "total": 4}') == {"value": 3, "total": 4}
    assert parse(ratio, "[1, 2]") == {"value": 1, "total": 2}
    counters = _w(kind="counters")
    assert parse(counters, '{"OK": 10, "ERROR": 2}') == [["OK", 10], ["ERROR", 2]]
    assert parse(counters, '[{"status": "OK", "count": 3}]') == [["OK", 3]]
    table = _w(columns=["job"], max_rows=1)
    data = parse(table, '[{"job": "A", "app": "X"}, {"job": "B"}]')
    assert data == {"columns": ["job"], "rows": [{"job": "A", "app": "X"}], "total": 2}
    assert parse(_w(), '{"a": 1}')["columns"] == ["a"]
    assert extract({"r": [{"x": 5}]}, "r.0.x") == 5


@pytest.mark.parametrize(
    ("kind", "text", "message"),
    [
        ("ratio", "not json", "not JSON"),
        ("ratio", '{"value": 1}', "ratio: expected"),
        ("ratio", '{"value": "a", "total": 2}', "'value' must be a number"),
        ("counters", "[1]", "counters: expected"),
        ("table", "3", "table: expected"),
    ],
)
def test_shape_errors(kind: str, text: str, message: str) -> None:
    with pytest.raises(WidgetError, match=message):
        parse(_w(kind=kind), text)
    with pytest.raises(WidgetError, match="'nope' not found"):
        extract({}, "nope")


def _config(tmp_path: Path, widgets: list[dict[str, Any]] = WIDGETS) -> HarnessConfig:
    return parse_config(
        {
            "llm": {"model": "test/scripted"},
            "mcp_servers": [
                {
                    "id": "vtom_prod",
                    "label": "VTOM Production",
                    "transport": "stdio",
                    "command": [sys.executable, FAKE_SERVER],
                    "dashboard": widgets,
                }
            ],
            "dashboard": {"refresh_s": 30},
            "audit": {"path": str(tmp_path / "audit.jsonl")},
        }
    )


def test_config_rules(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="duplicate widget id"):
        _config(tmp_path, [WIDGETS[0], WIDGETS[0]])
    with pytest.raises(ConfigError, match="refresh_s"):
        parse_config({"llm": {"model": "m"}, "mcp_servers": [], "dashboard": {"refresh_s": 1}})


class DashMCP(FakeMCP):
    """Answer each widget query by the code it sends."""

    answers: ClassVar[dict[str, str]] = {
        "engines": '{"value": 2, "total": 3}',
        "statuses": '{"result": {"OK": 40, "ERROR": 2, "RUNNING": 1}}',
        "errors": '[{"job": "BACKUP_DB", "app": "NIGHTLY", "status": "ERROR"}]',
    }

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
    ) -> tuple[bool, str]:
        self.calls.append((name, arguments))
        code = arguments.get("code", "")
        if code in self.answers:
            return False, self.answers[code]
        return True, "unknown query"


def _state(tmp_path: Path) -> WebState:
    config = _config(tmp_path)
    llm = ScriptedLLM()
    mcp = DashMCP(config)
    audit = AuditLog(config.audit, model=llm.model)
    agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, None)  # type: ignore[arg-type]
    session = Session(config, llm, mcp, audit, agent, False)  # type: ignore[arg-type]
    mcp.use("vtom_prod")
    return WebState(session=session, messages=Messages("fr"))


async def test_run_widget(tmp_path: Path) -> None:
    state = _state(tmp_path)
    widget = state.session.config.mcp_servers[0].dashboard[1]
    result = await run_widget(state.session.mcp, "vtom_prod", widget)
    assert result.ok and result.data == [["OK", 40], ["ERROR", 2], ["RUNNING", 1]]


async def test_web_dashboard(tmp_path: Path) -> None:
    state = _state(tmp_path)
    await state.refresh_dashboard()
    event = state.dashboard_event()
    assert event["server"] == "vtom_prod"
    assert event["refresh_s"] == 30
    assert [w["ok"] for w in event["widgets"]] == [True, True, True]
    table = event["widgets"][2]
    assert table["ask"] == "Why did job {job} of {app} fail?"
    assert table["data"]["rows"][0]["app"] == "NIGHTLY"  # kept for the question

    # A widget error is audited once, then again only when it changes.
    mcp: Any = state.session.mcp
    mcp.answers = {**DashMCP.answers, "engines": "oops"}  # instance value only
    await state.refresh_dashboard()
    await state.refresh_dashboard()
    assert state.widgets[0]["ok"] is False
    errors = [r for r in _audit(tmp_path) if r["event"] == "dashboard_error"]
    assert len(errors) == 1 and errors[0]["widget"] == "engines"

    async with _client(state) as client:
        bad = await client.post("/api/dashboard/refresh", headers={"X-HFV-Token": "x"})
        assert bad.status_code == 403
        assert (await client.post("/api/dashboard/refresh")).status_code == 200


async def test_dashboard_loop_and_no_widgets(tmp_path: Path) -> None:
    state = _state(tmp_path)
    state.session.mcp.servers["vtom_prod"].config.dashboard.clear()
    await state.refresh_dashboard()
    assert state.dashboard_event()["widgets"] == []
    state.start_dashboard()
    state.wake_dashboard()
    state.stop_dashboard()


def test_dashboard_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch)
    widgets = [
        {"id": "info", "title": "Server", "kind": "table", "tool": "get_server_info"},
        {"id": "bad", "title": "Bad", "kind": "ratio", "tool": "get_server_info"},
    ]
    path = tmp_path / "hfv.yaml"
    data = _config(tmp_path, widgets).model_dump(mode="json")
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = runner.invoke(cli.app, ["dashboard", "-c", str(path), "-s", "vtom_prod", "--no-color"])
    assert result.exit_code == 2, result.output
    assert "ok info Server" in result.output
    assert json.dumps("vtom-mcp") in result.output
    assert "error bad Bad" in result.output
    assert "ratio: expected" in result.output


async def test_widget_timeout_and_empty_code(tmp_path: Path) -> None:
    import asyncio

    from harness_for_vtom.config import WidgetConfig
    from harness_for_vtom.dashboard import run_widget

    class SlowMCP(DashMCP):
        async def call_tool(
            self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
        ) -> tuple[bool, str]:
            await asyncio.sleep(5)
            return False, "{}"

    mcp = SlowMCP(_config(tmp_path))
    widget = WidgetConfig(
        id="w", title="W", kind="ratio", tool="vtom_execute", arguments={"code": "return 1;"}
    )
    result = await run_widget(mcp, "vtom_prod", widget, timeout_s=0.05)
    assert not result.ok and result.error == "no answer after 0.05 s"
    empty = widget.model_copy(update={"arguments": {"code": "  "}})
    result = await run_widget(mcp, "vtom_prod", empty)
    assert not result.ok and result.error == "the code is empty"
    assert mcp.calls == []


async def test_detail_query(tmp_path: Path) -> None:
    from harness_for_vtom.config import WidgetConfig, WidgetDetail
    from harness_for_vtom.dashboard import run_detail, run_widget

    rows = [
        {"job": "A", "status": "ERROR"},
        {"job": "B", "status": "OK"},
        {"job": "C", "status": "ERROR"},
    ]
    DashMCP.answers = {**DashMCP.answers, "all_jobs": json.dumps(rows)}
    mcp = DashMCP(_config(tmp_path))
    widget = WidgetConfig(
        id="job_status",
        title="Jobs",
        kind="counters",
        tool="vtom_execute",
        arguments={"code": "statuses"},
        detail=WidgetDetail(
            arguments={"code": "all_jobs"},
            columns=["job", "status"],
            ask="{job}?",
            ask_bad="Why {job}?",
            on_off=True,
        ),
    )
    assert (await run_widget(mcp, "vtom_prod", widget)).has_detail is True
    result = await run_detail(mcp, "vtom_prod", widget)
    assert result.ok and result.data["total"] == 3 and result.ask == "{job}?"
    assert result.to_dict()["ask_bad"] == "Why {job}?" and result.on_off is True
    result = await run_detail(mcp, "vtom_prod", widget, "ERROR")
    assert [r["job"] for r in result.data["rows"]] == ["A", "C"]
    empty = widget.model_copy(update={"detail": WidgetDetail(arguments={"code": ""})})
    assert (await run_widget(mcp, "vtom_prod", empty)).has_detail is False
    assert (await run_detail(mcp, "vtom_prod", empty)).error == "the detail code is empty"


async def test_detail_endpoint(tmp_path: Path) -> None:
    from test_web import _client

    state = _state(tmp_path)
    async with _client(state) as client:
        r = await client.post("/api/dashboard/detail", json={"widget": "engines"})
        assert r.status_code == 404
        r = await client.post("/api/dashboard/detail", json={"widget": "nope"})
        assert r.status_code == 404


async def test_web_alerts(tmp_path: Path) -> None:
    widgets = [
        {
            "id": "errors",
            "title": "Jobs en erreur",
            "kind": "table",
            "tool": "vtom_execute",
            "arguments": {"code": "alert_rows"},
            "alert": True,
        }
    ]
    config = _config(tmp_path, widgets)

    class AlertMCP(DashMCP):
        answers: ClassVar[dict[str, str]] = {"alert_rows": '[{"job": "A", "env": "PROD"}]'}

    mcp = AlertMCP(config)
    llm = ScriptedLLM()
    audit = AuditLog(config.audit, model=llm.model)
    agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, None)  # type: ignore[arg-type]
    session = Session(config, llm, mcp, audit, agent, False)  # type: ignore[arg-type]
    mcp.use("vtom_prod")
    state = WebState(session=session, messages=Messages("fr"))
    seen: list[dict[str, Any]] = []
    queue: Any = type("Q", (), {"put_nowait": staticmethod(seen.append)})()
    state.subscribers.add(queue)
    await state.refresh_dashboard()
    assert state.alerts == [] and state.widgets[0]["new_rows"] == []
    AlertMCP.answers = {"alert_rows": '[{"job": "A", "env": "PROD"}, {"job": "B", "env": "PROD"}]'}
    await state.refresh_dashboard()
    assert state.widgets[0]["new_rows"] == [1]
    assert [a["text"] for a in state.alerts] == ["Jobs en erreur : 1 nouveau(x) : PROD/B"]
    assert any(e["type"] == "alert" for e in seen)
    assert state.dashboard_event()["alerts"] == state.alerts
    assert [r["event"] for r in _audit(tmp_path)].count("dashboard_alert") == 1

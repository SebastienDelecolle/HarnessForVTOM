"""Ready-made widgets and generation of their query (widget_builder)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_agent import ScriptedLLM, _call

from harness_for_vtom import widget_builder
from harness_for_vtom.config import MaskingConfig, WidgetConfig
from harness_for_vtom.errors import HarnessError
from harness_for_vtom.llm import LLMResponse
from harness_for_vtom.masking import Masker
from harness_for_vtom.mcp_manager import ToolInfo

ENGINES = '{"engines": [{"name": "e1", "status": "ON"}, {"name": "e2", "status": "OFF"}]}'


class State:
    def __init__(self, names: list[str]) -> None:
        self.tools = [ToolInfo(n, f"{n} description", {"type": "object"}) for n in names]

    def tool(self, name: str) -> ToolInfo | None:
        return next((t for t in self.tools if t.name == name), None)


class CodeModeMCP:
    """vtom_execute returns a value chosen by the code text."""

    def __init__(self, names: tuple[str, ...] = ("vtom_search", "vtom_schema", "vtom_execute")):
        self.servers = {"prod": State(list(names))}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
    ) -> tuple[bool, str]:
        self.calls.append((name, arguments))
        if name == "vtom_search":
            return False, "listEngines GET /engines List engines (host srv-01.example.com)"
        if name == "vtom_schema":
            return False, '{"response": {"engines": [{"name": "string", "status": "string"}]}}'
        code = arguments["code"]
        if "BROKEN" in code:
            return False, ENGINES
        return False, '{"value": 1, "total": 2}'


def _builder(llm: ScriptedLLM, mcp: CodeModeMCP) -> widget_builder.WidgetBuilder:
    masker = Masker.from_config(MaskingConfig())
    return widget_builder.WidgetBuilder(llm, mcp, "prod", masker)  # type: ignore[arg-type]


def _widget(kind: str = "ratio") -> WidgetConfig:
    item = widget_builder.preset("engines")
    assert item is not None
    return widget_builder.preset_widget(item, "Moteurs ON", None)


def _code(text: str) -> LLMResponse:
    return LLMResponse(text=f"```javascript\n{text}\n```")


def test_presets() -> None:
    ids = [p.id for p in widget_builder.PRESETS]
    assert ids == ["engines", "agents", "job_status", "jobs_error", "jobs_running"]
    item = widget_builder.preset("jobs_error")
    assert item is not None
    widget = widget_builder.preset_widget(item, "Jobs en erreur", "Pourquoi {job} ?")
    assert widget.kind == "table" and widget.ask == "Pourquoi {job} ?"
    assert widget.columns == ["env", "app", "job", "status", "since"]
    assert widget_builder.goal_for(widget) == item.goal
    custom = WidgetConfig(id="x", title="Load", kind="table", tool="t", columns=["a", "b"])
    assert "'Load'" in widget_builder.goal_for(custom) and "a, b" in widget_builder.goal_for(custom)


def test_extract_and_check_code() -> None:
    assert widget_builder.extract_code("Here:\n```js\nreturn 1;\n```") == "return 1;"
    assert widget_builder.extract_code("return {value: 1};") == "return {value: 1};"
    assert widget_builder.extract_code("I cannot do it.") is None
    assert widget_builder.check_code("return await vtom.listJobs({});") is None
    assert widget_builder.check_code("const s = 'startDate'; return s;") is None
    refused = widget_builder.check_code("await vtom.updateJob({name: 'A'}); return 1;")
    assert refused is not None and "vtom.updateJob" in refused
    assert widget_builder.check_code("await vtom . deleteJob('A')") is not None
    # Operation names with a group prefix, and bracket calls.
    refused = widget_builder.check_code("await vtom.domain_createApplication({});")
    assert refused == "the code calls vtom.domain_createApplication, which may change VTOM"
    assert widget_builder.check_code('vtom["monitoring_rerunJob"]({})') is not None
    for read in ("domain_getJobs", "monitoring_getJobLastLog", "monitoring_getAgentsStatus"):
        assert widget_builder.check_code(f"return await vtom.{read}({{}});") is None


async def test_build_first_try() -> None:
    llm = ScriptedLLM(
        LLMResponse(text=None, tool_calls=[_call("vtom_search", {"query": "engines"})]),
        LLMResponse(text=None, tool_calls=[_call("vtom_schema", {"operation": "listEngines"})]),
        _code("const e = await vtom.listEngines(); return {value: 1, total: 2};"),
    )
    mcp = CodeModeMCP()
    result = await _builder(llm, mcp).build(_widget())
    assert result.ok and result.attempts == 1
    assert result.preview is not None and result.preview["data"] == {"value": 1, "total": 2}
    # The LLM sees only the documentation tools, never vtom_execute.
    names = {t["function"]["name"] for t in llm.tools[0]}
    assert names == {"vtom_search", "vtom_schema"}
    # Tool results are masked before they reach the LLM.
    assert "srv-01.example.com" not in json.dumps(llm.requests[1])
    assert "vtom_execute description" in llm.requests[0][0]["content"]
    assert [c[0] for c in mcp.calls] == ["vtom_search", "vtom_schema", "vtom_execute"]
    assert result.to_dict()["ok"] is True


async def test_build_fixes_shape_error() -> None:
    llm = ScriptedLLM(
        _code("return await vtom.listEngines(); // BROKEN"),
        _code("const e = await vtom.listEngines(); return {value: 1, total: 2};"),
    )
    result = await _builder(llm, CodeModeMCP()).build(_widget())
    assert result.ok and result.attempts == 2
    feedback = llm.requests[1][-1]["content"]
    assert "failed" in feedback and '"engines"' in feedback


async def test_build_refuses_write_code() -> None:
    llm = ScriptedLLM(
        _code("await vtom.rerunJob({job: 'A'}); return {value: 1, total: 1};"),
        LLMResponse(text="no code"),
        _code("await vtom.holdJob({}); return {value: 0, total: 0};"),
    )
    mcp = CodeModeMCP()
    result = await _builder(llm, mcp).build(_widget())
    assert not result.ok and result.attempts == 3
    assert result.error is not None and "vtom.holdJob" in result.error
    assert not [c for c in mcp.calls if c[0] == "vtom_execute"]


async def test_build_needs_code_mode() -> None:
    with pytest.raises(HarnessError, match="Code Mode"):
        _builder(ScriptedLLM(), CodeModeMCP(("list_jobs", "get_job")))


async def test_build_stops_tool_rounds() -> None:
    search = LLMResponse(text=None, tool_calls=[_call("vtom_search", {"query": "x"})])
    llm = ScriptedLLM(*[search] * widget_builder.MAX_ROUNDS, _code("return {value: 1, total: 2};"))
    result = await _builder(llm, CodeModeMCP()).build(_widget())
    assert result.ok
    assert llm.tools[-1] == []


async def test_build_detail() -> None:
    class DetailMCP(CodeModeMCP):
        async def call_tool(
            self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
        ) -> tuple[bool, str]:
            if name == "vtom_execute":
                self.calls.append((name, arguments))
                return False, '[{"env": "PROD", "engine": "e1", "status": "ON"}]'
            return await super().call_tool(name, arguments, server_id=server_id)

    item = widget_builder.preset("engines")
    assert item is not None and item.detail_goal
    widget = widget_builder.preset_widget(item, "Moteurs ON", None, "État de {engine} ?")
    assert widget.detail is not None and widget.detail.ask == "État de {engine} ?"
    assert widget.detail.columns == ["env", "engine", "status", "host"]
    llm = ScriptedLLM(_code("return await vtom.listEngines();"))
    result = await widget_builder.build_detail(_builder(llm, DetailMCP()), widget)
    assert result.ok and result.preview is not None and result.preview["kind"] == "table"
    assert item.detail_goal in llm.requests[0][1]["content"]
    custom = WidgetConfig(id="x", title="Hosts", kind="counters", tool="t")
    assert "'Hosts'" in widget_builder.detail_goal_for(custom)

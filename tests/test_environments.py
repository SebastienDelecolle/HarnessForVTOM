"""Environments watched by the dashboard (SPEC §10.14)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from test_dashboard import DashMCP, _config
from test_web import _client

from harness_for_vtom.agent import Agent, Session
from harness_for_vtom.audit import AuditLog
from harness_for_vtom.dashboard import keep_watched, scoped
from harness_for_vtom.i18n import Messages
from harness_for_vtom.masking import Masker
from harness_for_vtom.web import WebState

ROWS = (
    '[{"job": "J1", "env": "ENV_A", "status": "Error"},'
    ' {"job": "J2", "environment": "ENV_B", "status": "Error"},'
    ' {"job": "J3", "status": "Error"}]'
)


class EnvMCP(DashMCP):
    """Environments ENV_B and ENV_A; the error widget has a row in each and one without."""

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, server_id: str | None = None
    ) -> tuple[bool, str]:
        code = arguments.get("code", "")
        if "domain_getEnvironments" in code:
            self.calls.append((name, arguments))
            return False, '["ENV_B", "ENV_A"]'
        if code.endswith("errors"):
            self.calls.append((name, arguments))
            return False, ROWS
        return await super().call_tool(name, arguments, server_id=server_id)


def _state(tmp_path: Path) -> WebState:
    config = _config(tmp_path)
    llm = __import__("test_agent").ScriptedLLM()
    mcp = EnvMCP(config)
    audit = AuditLog(config.audit, model=llm.model)
    agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, None)  # type: ignore[arg-type]
    session = Session(config, llm, mcp, audit, agent, False)  # type: ignore[arg-type]
    mcp.use("vtom_prod")
    state = WebState(session=session, messages=Messages("fr"))
    state.config_path = tmp_path / "config.yaml"
    return state


def test_scope_helpers() -> None:
    args = {"code": "return 1;"}
    assert scoped("vtom_execute", args, []) is args  # no filter: the code is unchanged
    assert scoped("other", args, ["A"]) is args
    assert scoped("vtom_execute", args, ["A"])["code"] == 'const HFV_ENVS = ["A"];\nreturn 1;'
    rows = [{"env": "A"}, {"environmentName": "B"}, {"job": "x"}, "text"]
    assert keep_watched(rows, ["A"]) == [{"env": "A"}, {"job": "x"}, "text"]
    assert keep_watched(rows, []) is rows
    assert keep_watched({"value": 1}, ["A"]) == {"value": 1}


async def test_environments_api(tmp_path: Path) -> None:
    state = _state(tmp_path)
    async with _client(state) as client:
        r = await client.get("/api/environments")
        assert r.status_code == 200
        assert r.json() == {"all": ["ENV_B", "ENV_A"], "selected": []}
        r = await client.post("/api/environments", json={"selected": "ENV_A"})
        assert r.status_code == 400
        r = await client.post("/api/environments", json={"selected": ["ENV_A", " ENV_A "]})
        assert r.json() == {"ok": True, "selected": ["ENV_A"]}
    # stored in the file and applied without a new session
    saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert saved["mcp_servers"][0]["environments"] == ["ENV_A"]
    assert state.session is not None
    assert state.session.config.mcp_servers[0].environments == ["ENV_A"]
    await state.refresh_dashboard()
    event = state.dashboard_event()
    assert event["environments"] == ["ENV_A"]
    errors = next(w for w in event["widgets"] if w["id"] == "errors")
    assert [r["job"] for r in errors["data"]["rows"]] == ["J1", "J3"]
    sent = [a["code"] for _, a in state.session.mcp.calls if a.get("code", "").endswith("errors")]  # type: ignore[attr-defined]
    assert sent[-1].startswith('const HFV_ENVS = ["ENV_A"];')
    # nothing selected: all environments again
    async with _client(state) as client:
        r = await client.post("/api/environments", json={"selected": []})
        assert r.json()["selected"] == []
    await state.refresh_dashboard()
    errors = next(w for w in state.dashboard_event()["widgets"] if w["id"] == "errors")
    assert [r["job"] for r in errors["data"]["rows"]] == ["J1", "J2", "J3"]

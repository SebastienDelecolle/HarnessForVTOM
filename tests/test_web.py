from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
from test_agent import JOB, FakeMCP, ScriptedLLM, _call, _config

from harness_for_vtom.agent import Agent, Session
from harness_for_vtom.audit import AuditLog
from harness_for_vtom.i18n import Messages
from harness_for_vtom.llm import LLMResponse
from harness_for_vtom.masking import Masker
from harness_for_vtom.web import WebState, create_app, render_markdown

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


def _state(tmp_path: Path, mode: str, *responses: LLMResponse) -> WebState:
    config = _config(tmp_path, mode=mode)
    llm = ScriptedLLM(*responses)
    mcp = FakeMCP(config, result="done")
    audit = AuditLog(config.audit, model=llm.model)
    holder: list[WebState] = []

    async def approve(label: str, mode: str, tool: str, args: dict[str, Any]) -> bool:
        return await holder[0].approve(label, mode, tool, args)

    agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, approve)  # type: ignore[arg-type]
    session = Session(config, llm, mcp, audit, agent, False)  # type: ignore[arg-type]
    state = WebState(session=session, messages=Messages("fr"))
    holder.append(state)
    agent.on_tool = state.on_tool
    agent.on_notice = state.on_notice
    agent._mcp.use("vtom_prod")
    return state


def _client(state: WebState, **headers: str) -> httpx.AsyncClient:
    app = create_app(state, port=PORT)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=BASE,
        headers={"X-HFV-Token": state.token, **headers},
    )


def _types(state: WebState) -> list[str]:
    return [e["type"] for e in state.transcript]


async def _wait_for(predicate: Any) -> None:
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def test_markdown_is_safe() -> None:
    html = render_markdown(
        "**ok** <script>alert(1)</script> [x](javascript:alert(1))\n\n|a|\n|-|\n|1|"
    )
    assert "<strong>ok</strong>" in html
    assert "<script>" not in html
    assert 'href="javascript' not in html
    assert "<table>" in html
    # One line per item, even without a blank line between them.
    assert "<br />" in render_markdown("**Cause**: a.\n**Evidence**: b.")


async def test_security_checks(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only")
    async with _client(state) as client:
        page = await client.get("/")
        assert page.status_code == 200
        assert "default-src 'self'" in page.headers["content-security-policy"]
        # The favicon is inline, so the policy must allow data: images.
        assert 'rel="icon"' in page.text
        assert "img-src 'self' data:" in page.headers["content-security-policy"]
        assert (await client.get("/", headers={"Host": "evil.example:8765"})).status_code == 403
        assert (await client.get("/events")).status_code == 403
        bad_token = {"X-HFV-Token": "wrong"}
        resp = await client.post("/api/ask", json={"text": "x"}, headers=bad_token)
        assert resp.status_code == 403
        evil = {"Origin": "http://evil.example"}
        resp = await client.post("/api/command", json={"name": "clear"}, headers=evil)
        assert resp.status_code == 403
        ok_origin = {"Origin": BASE}
        resp = await client.post("/api/command", json={"name": "clear"}, headers=ok_origin)
        assert resp.status_code == 200


async def test_ask_and_answer(tmp_path: Path) -> None:
    state = _state(
        tmp_path,
        "read_only",
        LLMResponse(text=None, tool_calls=[_call("list_jobs")]),
        LLMResponse(text="**BACKUP_DB** is in error"),
    )
    async with _client(state) as client:
        resp = await client.post("/api/ask", json={"text": "What failed?"})
        assert resp.status_code == 200
        assert state.turn is not None
        await state.turn
    assert _types(state) == ["user", "tool", "answer"]
    assert state.transcript[1]["outcome_text"] == "ok"
    assert "<strong>BACKUP_DB</strong>" in state.transcript[2]["html"]
    assert "2 requête(s)" in state.snapshot()["usage"]


async def test_approval_buttons(tmp_path: Path) -> None:
    state = _state(
        tmp_path,
        "supervised",
        LLMResponse(text=None, tool_calls=[_call("hold_job")]),
        LLMResponse(text="Held."),
    )
    async with _client(state) as client:
        await client.post("/api/ask", json={"text": "hold"})
        await _wait_for(lambda: "approval" in _types(state))
        request = next(e for e in state.transcript if e["type"] == "approval")
        assert request["tool"] == "hold_job"
        assert request["arguments"] == JOB
        busy = await client.post("/api/ask", json={"text": "again"})
        assert busy.status_code == 409
        resp = await client.post("/api/approve", json={"id": request["id"], "approved": True})
        assert resp.status_code == 200
        assert state.turn is not None
        await state.turn
    assert _types(state) == ["user", "approval", "approval_done", "tool", "answer"]
    assert state.transcript[2]["approved"] is True


async def test_stop_denies_pending_approval(tmp_path: Path) -> None:
    state = _state(
        tmp_path,
        "supervised",
        LLMResponse(text=None, tool_calls=[_call("hold_job")]),
        LLMResponse(text="Not held."),
    )
    async with _client(state) as client:
        await client.post("/api/ask", json={"text": "hold"})
        await _wait_for(lambda: "approval" in _types(state))
        await client.post("/api/cancel")
        await _wait_for(lambda: state.turn is None)
    assert "approval_done" in _types(state)
    done = next(e for e in state.transcript if e["type"] == "approval_done")
    assert done["approved"] is False
    assert state.session.agent.history == []  # interrupted turn removed


async def test_commands(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only", LLMResponse(text="hi"))
    async with _client(state) as client:
        await client.post("/api/ask", json={"text": "hello"})
        assert state.turn is not None
        await state.turn
        assert state.transcript
        resp = await client.post("/api/command", json={"name": "clear"})
        assert resp.status_code == 200
        assert _types(state) == ["notice"]
        assert state.session.agent.history == []
        resp = await client.post("/api/command", json={"name": "use", "server": "nope"})
        assert resp.status_code == 409
        resp = await client.post("/api/command", json={"name": "use", "server": "vtom_prod"})
        assert resp.status_code == 200
        empty = await client.post("/api/ask", json={"text": "  "})
        assert empty.status_code == 400


def test_snapshot(tmp_path: Path) -> None:
    snap = _state(tmp_path, "read_only").snapshot()
    assert snap["active"] == "vtom_prod"
    server = snap["servers"][0]
    assert server["production"] is True
    assert server["status_text"] == "en ligne"


async def test_export(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only", LLMResponse(text="All fine"))
    async with _client(state) as client:
        assert (await client.get("/api/export", headers={"X-HFV-Token": "bad"})).status_code == 403
        await client.post("/api/ask", json={"text": "Status?"})
        assert state.turn is not None
        await state.turn
        resp = await client.get("/api/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/markdown")
    assert 'filename="hfv-report-' in resp.headers["content-disposition"]
    assert resp.text.startswith("# Compte rendu de session du harnais VTOM")
    assert "All fine" in resp.text


async def test_service_mode_allowed_hosts(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only")
    state.token = "fixed-token-for-the-service"
    app = create_app(state, port=PORT, extra_hosts=["192.168.1.103", "LXC-IA"])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://192.168.1.103:8765",
        headers={"X-HFV-Token": state.token},
    ) as client:
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/", headers={"Host": "lxc-ia:8765"})).status_code == 200
        assert (await client.get("/", headers={"Host": "127.0.0.1:8765"})).status_code == 200
        assert (await client.get("/", headers={"Host": "evil.example:8765"})).status_code == 403
        lan = {"Origin": "http://192.168.1.103:8765"}
        resp = await client.post("/api/command", json={"name": "clear"}, headers=lan)
        assert resp.status_code == 200
        evil = {"Origin": "http://evil.example:8765"}
        resp = await client.post("/api/command", json={"name": "clear"}, headers=evil)
        assert resp.status_code == 403
        resp = await client.post("/api/ask", json={"text": "x"}, headers={"X-HFV-Token": "no"})
        assert resp.status_code == 403


async def test_service_mode_without_token(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only")
    state.require_token = False
    app = create_app(state, port=PORT, extra_hosts=["192.168.1.103"])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://192.168.1.103:8765"
    ) as client:
        resp = await client.post("/api/command", json={"name": "clear"})
        assert resp.status_code == 200
        bad = {"X-HFV-Token": "no"}
        resp = await client.post("/api/command", json={"name": "clear"}, headers=bad)
        assert resp.status_code == 200
        # The Host and Origin checks stay.
        assert (await client.get("/", headers={"Host": "evil.example:8765"})).status_code == 403
        evil = {"Origin": "http://evil.example:8765"}
        resp = await client.post("/api/command", json={"name": "clear"}, headers=evil)
        assert resp.status_code == 403

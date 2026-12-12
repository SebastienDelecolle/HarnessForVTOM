"""Shift handover: facts from the dashboard and the audit log, one LLM call."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_agent import ScriptedLLM
from test_cli import Script, _write_config, runner
from test_dashboard import _state
from test_web import _client

from harness_for_vtom import cli, handover
from harness_for_vtom.config import MaskingConfig
from harness_for_vtom.i18n import Messages
from harness_for_vtom.llm import LLMResponse
from harness_for_vtom.masking import Masker
from harness_for_vtom.trends import TrendStore

NOW = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
FR = Messages("fr")


def _audit(path: Path) -> None:
    def rec(hours_ago: float, event: str, server: str = "vtom_prod", **kw: Any) -> str:
        ts = (NOW - timedelta(hours=hours_ago)).isoformat()
        return json.dumps({"ts": ts, "event": event, "server_id": server, **kw})

    lines = [
        rec(10, "dashboard_alert", widget="jobs_error", text="too old"),
        rec(
            3,
            "dashboard_alert",
            widget="jobs_error",
            text="new job in error: BACKUP_DB on srv-db01.example.com",
        ),
        rec(2.5, "dashboard_error", widget="engines", error="no answer after 30 s"),
        rec(2, "tool_call", tool="vtom_search", arguments={"query": "jobs"}, result_status="ok"),
        rec(
            1.5, "approval", tool="vtom_execute", arguments={"code": "rerun()"}, decision="rejected"
        ),
        rec(1.4, "approval", tool="vtom_execute", arguments={"code": "x"}, decision="approved"),
        rec(
            1,
            "tool_call",
            tool="vtom_execute",
            arguments={"code": "vtom.rerunJob('BACKUP_DB')"},
            decision="approved",
            result_status="ok",
        ),
        rec(
            0.9,
            "tool_call",
            tool="vtom_execute",
            arguments={"code": "vtom.domain_getJobs({})"},
            result_status="ok",
        ),
        rec(0.8, "tool_call", tool="rerun_job", arguments={"job": "J"}, result_status="error"),
        rec(1, "tool_call", server="other", tool="vtom_execute", arguments={}, result_status="ok"),
        "not json",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


WIDGETS = [
    {
        "id": "engines",
        "title": "Moteurs ON",
        "kind": "ratio",
        "ok": True,
        "data": {"value": 3, "total": 4},
    },
    {
        "id": "job_status",
        "title": "Jobs par statut",
        "kind": "counters",
        "ok": True,
        "data": [["OK", 40], ["Erreur", 2]],
    },
    {
        "id": "jobs_error",
        "title": "Jobs en erreur",
        "kind": "table",
        "ok": True,
        "data": {
            "columns": ["job"],
            "rows": [{"job": "BACKUP_DB", "app": "NIGHTLY", "env": ""}],
            "total": 1,
        },
    },
    {"id": "agents", "title": "Agents", "kind": "ratio", "ok": False, "error": "boom"},
]


def _facts(tmp_path: Path) -> handover.Facts:
    path = tmp_path / "audit.jsonl"
    _audit(path)
    trends = TrendStore()
    trends.add(
        "vtom_prod", "engines", {"value": 4, "total": 4}, now=(NOW - timedelta(hours=6)).timestamp()
    )
    trends.add("vtom_prod", "engines", {"value": 3, "total": 4}, now=NOW.timestamp())
    return handover.collect(
        server_id="vtom_prod",
        server_label="VTOM Production",
        server_mode="supervised",
        audit_path=path,
        widgets=WIDGETS,
        trends=trends,
        hours=8,
        now=NOW,
    )


def test_collect(tmp_path: Path) -> None:
    facts = _facts(tmp_path)
    assert facts.hours == 8
    assert [a["text"] for a in facts.alerts] == [
        "new job in error: BACKUP_DB on srv-db01.example.com"
    ]
    assert facts.errors[0]["text"] == "no answer after 30 s"
    # Changes: the write call in the code, and a classic action tool, whatever the result.
    assert [(a["calls"], a["status"]) for a in facts.actions] == [
        (["vtom.rerunJob"], "ok"),
        (["rerun_job"], "error"),
    ]
    # A rejected call that only reads; a successful read is only counted.
    assert [(a["tool"], a["status"]) for a in facts.failed] == [("vtom_execute", "rejected")]
    assert facts.reads == 1
    assert facts.changes == [("Moteurs ON", {"value": 4, "total": 4}, {"value": 3, "total": 4})]
    text = handover.facts_text(facts)
    assert "- Moteurs ON: 3 / 4" in text and "- Jobs par statut: OK 40, Erreur 2" in text
    assert "job=BACKUP_DB, app=NIGHTLY" in text and "Agents: error: boom" in text
    assert "Moteurs ON: 4 / 4 -> 3 / 4" in text
    assert "[ok] vtom.rerunJob: vtom.rerunJob('BACKUP_DB')" in text
    assert "Successful read calls: 1" in text
    assert not handover.is_action("vtom_search") and handover.is_action("rerun_job")
    assert handover.read_audit(tmp_path / "none.jsonl", NOW, "x") == []


async def test_write_masks_the_facts(tmp_path: Path) -> None:
    facts = _facts(tmp_path)
    masker = Masker.from_config(MaskingConfig())
    llm = ScriptedLLM(LLMResponse(text="**Situation**\n- 3 moteurs sur 4.\n"))
    text, _ = await handover.write(llm, facts, FR, masker)  # type: ignore[arg-type]
    sent = llm.requests[0][0]["content"]
    assert "srv-db01.example.com" not in sent and "Answer in French" in sent
    assert "**À surveiller**" in sent and "{" not in sent.split("Facts:")[0]
    assert text.startswith("# Relève d'équipe : VTOM Production\n")
    assert "Période : du " in text and "(8 h)" in text and "3 moteurs sur 4" in text
    assert "### Alertes et erreurs de widgets (2)" in text
    assert "srv-db01.example.com" in text  # the local document has the real values
    assert "### Modifications sur VTOM (2)" in text and "`vtom.rerunJob` (ok)" in text
    assert "### Appels refusés ou en échec (1)" in text and "`vtom_execute` (rejected)" in text
    assert "Appels de lecture sans erreur : 1." in text


async def test_handover_endpoint(tmp_path: Path) -> None:
    state = _state(tmp_path)
    assert state.session is not None
    state.session.agent._llm = state.session.llm = ScriptedLLM(  # type: ignore[misc]
        LLMResponse(text="**Situation**\n- RAS")
    )
    await state.refresh_dashboard()
    async with _client(state) as client:
        r = await client.post("/api/handover", json={"hours": "x"})
        assert r.status_code == 400
        r = await client.post("/api/handover", json={"hours": 4})
    data = r.json()
    assert data["filename"].startswith("hfv-handover-vtom_prod-")
    assert "<h1>" in data["html"] and "RAS" in data["markdown"]
    sent = state.session.llm.requests[0][0]["content"]  # type: ignore[attr-defined]
    assert "Dashboard now:" in sent and "2 / 3" in sent
    records = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [r["hours"] for r in records if r["event"] == "handover"] == [4]
    assert state.session.agent.usage.requests == 1


def test_handover_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, LLMResponse(text="**Situation**\n- RAS"))
    cfg = _write_config(tmp_path)
    out = tmp_path / "note.md"
    args = ["handover", "-c", str(cfg), "-s", "vtom_test", "--hours", "12", "-o", str(out)]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").startswith("# ")
    assert "(12 h)" in out.read_text(encoding="utf-8")
    assert "Facts:" in script.requests[0][0]["content"]


async def test_handover_endpoint_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from harness_for_vtom.errors import LLMTimeoutError

    state = _state(tmp_path)
    assert state.session is not None
    state.session.llm = ScriptedLLM(LLMTimeoutError("LLM request timed out"))  # type: ignore[misc]
    async with _client(state) as client:
        r = await client.post("/api/handover", json={"hours": 8})
        assert r.status_code == 502 and "timed out" in r.json()["error"]

        def broken(**_: Any) -> None:
            raise KeyError("data")

        monkeypatch.setattr(handover, "collect", broken)
        r = await client.post("/api/handover", json={"hours": 8})
        assert r.status_code == 500 and r.json()["error"] == "KeyError: 'data'"

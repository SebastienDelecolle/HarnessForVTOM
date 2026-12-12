"""Diagnosis of a job in error: prepared question, web endpoint, CLI command."""

from __future__ import annotations

from pathlib import Path

from test_agent import ScriptedLLM
from test_web import _client, _state, _wait_for

from harness_for_vtom.diagnosis import diagnose_prompt, diagnose_title
from harness_for_vtom.i18n import Messages
from harness_for_vtom.llm import LLMResponse


def test_prompt() -> None:
    text = diagnose_prompt("PROD", "NIGHTLY", "BACKUP_DB", Messages("fr"))
    assert "BACKUP_DB of application NIGHTLY in environment PROD" in text
    assert "Answer in French" in text and "**Cause probable**" in text
    assert "Only read" in text and "{" not in text
    assert "80 words at most" in text and "- **Cause probable**" in text
    assert "Answer in English" in diagnose_prompt("", "", "J", Messages("en"))
    assert diagnose_title("PROD", "", "J", Messages("fr")) == (
        "Analyse du job J de l'application ? en PROD"
    )


async def test_diagnose_endpoint(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only", LLMResponse(text="**Cause probable** : disque plein."))
    async with _client(state) as client:
        r = await client.post("/api/diagnose", json={"env": "PROD"})
        assert r.status_code == 400
        r = await client.post(
            "/api/diagnose", json={"env": "PROD", "app": "NIGHTLY", "job": "BACKUP_DB"}
        )
        assert r.json() == {"ok": True}
        await _wait_for(lambda: any(e["type"] == "answer" for e in state.transcript))
    user = [e for e in state.transcript if e["type"] == "user"]
    assert user[0]["text"] == "Analyse du job BACKUP_DB de l'application NIGHTLY en PROD"
    assert state.session is not None
    llm = state.session.agent._llm
    assert isinstance(llm, ScriptedLLM)
    assert "Diagnose the VTOM job BACKUP_DB" in llm.requests[0][-1]["content"]

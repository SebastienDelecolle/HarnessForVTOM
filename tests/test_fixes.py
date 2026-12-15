from __future__ import annotations

from pathlib import Path

from test_agent import _audit, _call
from test_web import _client, _state, _types

from harness_for_vtom.fixes import fix_prompt, split_fix
from harness_for_vtom.llm import LLMResponse

ANSWER = "- **Cause** : agent arrêté.\n- **Action** : relancer le job."
FIX = "Relancer le job ENV/APP/JOB_2"


def test_split_fix() -> None:
    assert split_fix(ANSWER) == (ANSWER, None)
    assert split_fix(f"{ANSWER}\n\n[[FIX: {FIX}]]") == (ANSWER, FIX)
    # Markdown around the line, spaces and case do not matter.
    assert split_fix(f"{ANSWER}\n- `[[ fix : {FIX} ]]`\n") == (ANSWER, FIX)
    # "none" means no correction, but the line is still removed.
    assert split_fix(f"{ANSWER}\n[[FIX: none]]") == (ANSWER, None)
    # A marker inside a sentence is not a FIX line.
    text = "Le harnais lit [[FIX: x]] en fin de réponse."
    assert split_fix(text) == (text, None)
    assert FIX in fix_prompt(FIX)


async def test_fix_button(tmp_path: Path) -> None:
    state = _state(
        tmp_path,
        "autonomous",
        LLMResponse(text=f"{ANSWER}\n[[FIX: {FIX}]]"),
        LLMResponse(text=None, tool_calls=[_call("hold_job")]),
        LLMResponse(text="Job relancé."),
    )
    async with _client(state) as client:
        await client.post("/api/ask", json={"text": "Analyse JOB_2"})
        assert state.turn is not None
        await state.turn
        assert _types(state) == ["user", "answer", "fix"]
        assert "FIX" not in state.transcript[1]["html"]
        offer = state.transcript[2]
        assert offer["text"] == FIX
        assert state.session is not None
        assert state.session.agent.transcript.turns[-1].answer == ANSWER

        resp = await client.post("/api/fix", json={"id": offer["id"], "apply": True})
        assert resp.status_code == 200
        assert state.turn is not None
        await state.turn
        again = await client.post("/api/fix", json={"id": offer["id"], "apply": True})
        assert again.status_code == 404
    assert _types(state)[3:] == ["fix_done", "user", "tool", "answer"]
    assert state.transcript[3]["applied"] is True
    assert state.transcript[4]["text"] == f"Corriger : {FIX}"
    fixes = [r for r in _audit(tmp_path) if r["event"] == "fix"]
    assert [(r["decision"], r["fix"], r["server_id"]) for r in fixes] == [
        ("applied", FIX, "vtom_prod")
    ]


async def test_fix_do_nothing(tmp_path: Path) -> None:
    state = _state(tmp_path, "autonomous", LLMResponse(text=f"{ANSWER}\n[[FIX: {FIX}]]"))
    async with _client(state) as client:
        await client.post("/api/ask", json={"text": "Analyse JOB_2"})
        assert state.turn is not None
        await state.turn
        offer = state.transcript[-1]
        resp = await client.post("/api/fix", json={"id": offer["id"], "apply": False})
        assert resp.status_code == 200
    assert _types(state) == ["user", "answer", "fix", "fix_done"]
    assert state.transcript[-1]["applied"] is False
    assert state.turn is None
    assert not state.fixes


async def test_fix_cleared_with_conversation(tmp_path: Path) -> None:
    state = _state(tmp_path, "autonomous", LLMResponse(text=f"{ANSWER}\n[[FIX: {FIX}]]"))
    async with _client(state) as client:
        await client.post("/api/ask", json={"text": "Analyse JOB_2"})
        assert state.turn is not None
        await state.turn
        offer = next(e for e in state.transcript if e["type"] == "fix")
        await client.post("/api/command", json={"name": "clear"})
        resp = await client.post("/api/fix", json={"id": offer["id"], "apply": True})
        assert resp.status_code == 404

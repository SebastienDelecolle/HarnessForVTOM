"""Late dates widget (SPEC §10.16)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_web import _client, _state, _types

from harness_for_vtom.diagnosis import diagnose_date_prompt, diagnose_date_title
from harness_for_vtom.i18n import Messages
from harness_for_vtom.llm import LLMResponse
from harness_for_vtom.starters import STARTERS
from harness_for_vtom.widget_builder import check_code, preset

NODE = shutil.which("node")

FAKE = """
const vtom = {
  domain_getEnvironments: async () => [{name: "PROD"}, {name: "TEST"}],
  domain_getEnvironmentLinkedDates: async (a) =>
    a.environment === "PROD" ? ["D_PROD", "D_SHARED"] : ["D_TEST", "D_SHARED"],
  domain_getDates: async () => [
    {name: "D_PROD", type: "Auto", value: "2026-12-13", switchTime: "24:00:00"},
    {name: "D_TEST", type: "Manual", value: "14/12/2026", switchTime: "24:00:00"},
    {name: "D_SHARED", type: "Auto", value: "2026-12-15", switchTime: "24:00:00"},
    {name: "D_NIGHT", type: "Auto", value: "2026-12-14", switchTime: "06:00:00"},
    {name: "D_LOOSE", type: "Auto", value: "2026-12-10", switchTime: "24:00:00"},
  ],
};
"""


def run(now: str, envs: list[str] | None = None) -> Any:
    assert NODE is not None
    head = f"const HFV_NOW = {json.dumps(now)};\n"
    if envs is not None:
        head += f"const HFV_ENVS = {json.dumps(envs)};\n"
    script = (
        FAKE
        + head
        + "(async () => {\n"
        + STARTERS["dates_late"]
        + "\n})().then((r) => console.log(JSON.stringify(r)),"
        + " (e) => { console.error(e); process.exit(1); });"
    )
    out = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, timeout=30, env={"TZ": "Europe/Paris"}
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_preset_and_code() -> None:
    item = preset("dates_late")
    assert item is not None and item.kind == "table" and item.ask
    assert "expected" in item.columns
    assert check_code(STARTERS["dates_late"]) is None


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_late_dates() -> None:
    # 15 Dec 03:00: the 06:00 date still has the value of the 14th, so it is not late.
    rows = run("2026-12-15T03:00:00")
    assert [(r["date"], r["late"]) for r in rows] == [("D_LOOSE", 5), ("D_PROD", 2), ("D_TEST", 1)]
    assert rows[1] == {
        "date": "D_PROD",
        "env": "PROD",
        "value": "2026-12-13",
        "expected": "2026-12-15",
        "late": 2,
        "type": "Auto",
    }
    assert rows[0]["env"] == ""
    # After its switch time, the 06:00 date is late too.
    rows = run("2026-12-15T07:00:00")
    assert ("D_NIGHT", 1) in [(r["date"], r["late"]) for r in rows]
    # Watched environments: dates of other environments and unused dates are left out.
    rows = run("2026-12-15T07:00:00", ["TEST"])
    assert [r["date"] for r in rows] == ["D_TEST"]


def test_prompt() -> None:
    values = {"date": "D_PROD", "env": "PROD", "value": "2026-12-13", "expected": "2026-12-15"}
    text = diagnose_date_prompt(values, Messages("fr"))
    assert "D_PROD" in text and "2026-12-13" in text and "French" in text
    assert "{" not in text.replace("[[FIX", "")
    assert diagnose_date_title(values, Messages("fr")) == (
        "Analyse de la date en retard D_PROD (2026-12-13)"
    )


async def test_diagnose_date_endpoint(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only", LLMResponse(text="- **Cause** : moteur arrêté."))
    async with _client(state) as client:
        resp = await client.post("/api/diagnose_date", json={"env": "PROD"})
        assert resp.status_code == 400
        resp = await client.post(
            "/api/diagnose_date",
            json={"date": "D_PROD", "env": "PROD", "value": "2026-12-13", "expected": "2026-12-15"},
        )
        assert resp.status_code == 200
        assert state.turn is not None
        await state.turn
    assert _types(state) == ["user", "answer"]
    assert state.transcript[0]["text"] == "Analyse de la date en retard D_PROD (2026-12-13)"
    assert state.session is not None
    assert "D_PROD" in state.session.agent.transcript.turns[-1].question


def test_column_labels() -> None:
    from harness_for_vtom.widget_builder import PRESETS

    for item in PRESETS:
        for col in (*item.columns, *item.detail_columns):
            assert Messages("fr")("dash_col_" + col), col
    assert Messages("fr")("dash_col_expected") == "Attendue"
    assert Messages("en")("dash_col_late") == "Days late"

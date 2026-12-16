"""API token validity widget (SPEC §10.17)."""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

import pytest

from harness_for_vtom.alerts import BAD_LABEL, compare, row_key
from harness_for_vtom.config import WidgetConfig
from harness_for_vtom.i18n import Messages
from harness_for_vtom.starters import STARTERS
from harness_for_vtom.widget_builder import check_code, preset, preset_widget

NODE = shutil.which("node")

FAKE = """
const vtom = {
  security_getTokens: async () => [
    {name: "claude-mcp", comment: "SECRET-IN-COMMENT", activationDate: "2026-12-12",
     expirationDate: "2027-12-12", enabled: true, strategies: ["All"]},
    {name: "old", comment: "x", activationDate: "2025-01-01", expirationDate: "2026-12-10",
     enabled: true},
    {name: "soon", activationDate: "2026-01-01", expirationDate: "05/01/2027", enabled: true},
    {name: "off", activationDate: "2026-01-01", expirationDate: "2027-06-01", enabled: false},
    {name: "later", activationDate: "2027-01-01", expirationDate: "2028-01-01", enabled: true},
    {name: "forever", activationDate: "2026-01-01", enabled: true},
  ],
};
"""


def run(now: str) -> Any:
    assert NODE is not None
    script = (
        FAKE
        + f"const HFV_NOW = {json.dumps(now)};\n"
        + "(async () => {\n"
        + STARTERS["api_tokens"]
        + "\n})().then((r) => console.log(JSON.stringify(r)),"
        + " (e) => { console.error(e); process.exit(1); });"
    )
    out = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, timeout=30, env={"TZ": "Europe/Paris"}
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_preset_and_code() -> None:
    item = preset("api_tokens")
    assert item is not None and item.kind == "table" and item.ask and item.alert
    assert item.columns == ("token", "status", "expires", "days_left", "activation")
    assert check_code(STARTERS["api_tokens"]) is None


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_validity() -> None:
    rows = run("2026-12-16T10:00:00")
    assert [(r["token"], r["status"], r["days_left"]) for r in rows] == [
        ("old", "Expired", -6),
        ("soon", "Expires soon", 20),
        ("off", "Disabled", 167),
        ("claude-mcp", "Valid", 361),
        ("later", "Pending", 381),
        ("forever", "Valid", ""),
    ]
    assert rows[3] == {
        "token": "claude-mcp",
        "status": "Valid",
        "expires": "2027-12-12",
        "days_left": 361,
        "activation": "2026-12-12",
    }
    # The comment can hold a secret: it is never returned.
    assert "SECRET" not in json.dumps(rows) and all("comment" not in r for r in rows)
    # On the expiration day the token is shown as expired.
    rows = run("2027-12-12T08:00:00")
    assert ("claude-mcp", "Expired") in [(r["token"], r["status"]) for r in rows]


def _widget() -> WidgetConfig:
    item = preset("api_tokens")
    assert item is not None
    return preset_widget(item, "Validité des jetons API", "Le jeton {token} ?")


def _result(*rows: dict[str, Any]) -> dict[str, Any]:
    columns = ["token", "status", "expires", "days_left", "activation"]
    return {"ok": True, "data": {"columns": columns, "rows": list(rows), "total": len(rows)}}


def _row(token: str, status: str, left: int) -> dict[str, Any]:
    return {
        "token": token,
        "status": status,
        "expires": "2027-12-12",
        "days_left": left,
        "activation": "2026-12-12",
    }


def test_alerts() -> None:
    fr = Messages("fr")
    widget = _widget()
    columns = list(widget.columns)
    # days_left changes every day: it is not part of the row key.
    assert row_key(_row("a", "Valid", 30), columns) == row_key(_row("a", "Valid", 29), columns)
    before = _result(_row("a", "Valid", 31))
    alerts, new = compare(widget, before, _result(_row("a", "Valid", 30)), fr, "ia")
    assert alerts == [] and new == []
    # A new valid token: marked new, no alert.
    alerts, new = compare(
        widget, before, _result(_row("a", "Valid", 30), _row("b", "Valid", 365)), fr, "ia"
    )
    assert alerts == [] and new == [1]
    # A token that changes status raises an alert with the question.
    alerts, new = compare(widget, before, _result(_row("a", "Expires soon", 30)), fr, "ia")
    assert new == [0] and len(alerts) == 1 and alerts[0].ask == "Le jeton a ?"


def test_labels() -> None:
    assert all(BAD_LABEL.search(s) for s in ("Expired", "Expiré", "Disabled", "Désactivé"))
    assert not any(BAD_LABEL.search(s) for s in ("Valid", "Valide", "Expires soon", "Pending"))
    fr = Messages("fr")
    assert fr("preset_api_tokens") == "Validité des jetons API"
    assert fr("dash_status_expires_soon") == "Expire bientôt"
    assert fr("dash_col_days_left") == "Jours restants"

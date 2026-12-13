"""Dashboard alerts: changes between two refreshes of a widget."""

from __future__ import annotations

from typing import Any

from harness_for_vtom.alerts import BAD_LABEL, compare, row_key
from harness_for_vtom.config import WidgetConfig
from harness_for_vtom.i18n import Messages

FR = Messages("fr")


def _w(kind: str, alert: bool = True, **kw: Any) -> WidgetConfig:
    return WidgetConfig(id="w", title="Jobs en erreur", kind=kind, tool="t", alert=alert, **kw)


def _table(*jobs: str, since: str = "02:00") -> dict[str, Any]:
    rows = [{"env": "PROD", "app": "NIGHTLY", "job": j, "since": since} for j in jobs]
    return {"ok": True, "data": {"columns": ["env", "app", "job", "since"], "rows": rows}}


def test_row_key_ignores_times() -> None:
    a = {"env": "PROD", "app": "A", "job": "J", "since": "02:00", "status": "ERROR"}
    b = {**a, "since": "03:00", "status": "En erreur"}
    assert row_key(a, []) == row_key(b, [])
    assert row_key({"host": "h", "last": "1"}, ["host", "last"]) == "host=h"


def test_table_new_rows() -> None:
    widget = _w("table", ask="Pourquoi {job} en {env} ? {unknown}")
    alerts, new = compare(widget, None, _table("A"), FR, "prod")
    assert alerts == [] and new == []  # first refresh: baseline only
    alerts, new = compare(widget, _table("A"), _table("A", "B", since="03:00"), FR, "prod")
    assert new == [1] and len(alerts) == 1
    assert alerts[0].text == "Jobs en erreur : 1 nouveau(x) : PROD/NIGHTLY/B"
    assert alerts[0].ask == "Pourquoi B en PROD ? {unknown}"
    alerts, new = compare(widget, _table("A", "B"), _table("B"), FR, "prod")
    assert alerts == [] and new == []
    many = _table("A", "B", "C", "D", "E")
    alerts, _ = compare(widget, _table("A"), many, FR, "prod")
    assert alerts[0].text.endswith("PROD/NIGHTLY/D et 1 autre(s)")


def test_no_alert_flag_still_marks_rows() -> None:
    alerts, new = compare(_w("table", alert=False), _table("A"), _table("A", "B"), FR, "prod")
    assert alerts == [] and new == [1]


def test_ratio_and_counters() -> None:
    ratio = _w("ratio")

    def r(v: int) -> dict[str, Any]:
        return {"ok": True, "data": {"value": v, "total": 4}}

    alerts, _ = compare(ratio, r(4), r(3), FR, "prod")
    assert alerts[0].text == "Jobs en erreur : 3 / 4 (avant 4)"
    assert compare(ratio, r(3), r(4), FR, "prod")[0] == []
    assert compare(ratio, {"ok": False}, r(1), FR, "prod")[0] == []
    assert compare(ratio, r(4), {"ok": False, "error": "x"}, FR, "prod")[0] == []

    counters = _w("counters")
    before = {"ok": True, "data": [["Terminé", 400], ["En erreur", 2]]}
    after = {"ok": True, "data": [["Terminé", 410], ["En erreur", 3], ["Abort", 1]]}
    texts = [a.text for a in compare(counters, before, after, FR, "prod")[0]]
    assert texts == [
        "Jobs en erreur : En erreur 3 (avant 2)",
        "Jobs en erreur : Abort 1 (avant 0)",
    ]


def test_bad_labels() -> None:
    bad = ["Stopped", "Error", "resolvError", "OFF", "Unknown", "Not running", "Arrêté", "Timeout"]
    good = ["Running", "Finished", "Waiting", "OK", "ON", "Started", "Terminé"]
    assert all(BAD_LABEL.search(s) for s in bad)
    assert not any(BAD_LABEL.search(s) for s in good)

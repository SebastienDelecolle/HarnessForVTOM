"""Dashboard trends: the numbers of each widget over the last 24 hours."""

from __future__ import annotations

from pathlib import Path

from test_dashboard import _state

from harness_for_vtom.trends import BUCKETS, MIN_STEP_S, WINDOW_S, TrendStore, values


def test_values() -> None:
    assert values("ratio", {"value": 3, "total": 4}) == {"value": 3, "total": 4}
    assert values("counters", [["OK", 5], ["Error", 1]]) == {"OK": 5, "Error": 1}
    assert values("table", {"columns": [], "rows": [{}], "total": 7}) == {"rows": 7}
    assert values("ratio", None) is None


def test_store_window_buckets_and_file(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "trends.json"
    store = TrendStore(path)
    t0 = 1_000_000
    store.add("s", "w", {"rows": 1}, now=t0)
    store.add("s", "w", {"rows": 2}, now=t0 + MIN_STEP_S - 1)  # replaces the last point
    assert store.points["s/w"] == [(t0, {"rows": 2})]
    for i in range(1, 400):  # one point every 5 minutes, beyond 24 hours
        store.add("s", "w", {"rows": i}, now=t0 + i * 300)
    now = t0 + 399 * 300
    assert store.points["s/w"][0][0] >= now - WINDOW_S
    view = store.view("s", "w", now=now)
    assert len(view) <= BUCKETS and view[-1] == [now, {"rows": 399}]
    store.save()
    again = TrendStore(path)
    assert again.points["s/w"][-1] == (now, {"rows": 399.0})
    again.forget("s", {"other"})
    assert "s/w" not in again.points
    path.write_text("not json", encoding="utf-8")
    assert TrendStore(path).points == {}


async def test_web_trend(tmp_path: Path) -> None:
    state = _state(tmp_path)
    await state.refresh_dashboard()
    await state.refresh_dashboard()
    ratio = state.widgets[0]
    assert len(ratio["trend"]) == 1  # two refreshes in the same minute: one point
    assert set(ratio["trend"][0][1]) == {"value", "total"}

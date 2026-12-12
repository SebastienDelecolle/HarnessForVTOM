"""Dashboard trends (SPEC §10.10): the numbers of each widget over the last 24 hours.

The harness keeps one point per widget and refresh, without the LLM. The points are
kept in a JSON file next to the audit log, so a restart keeps the history."""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any

WINDOW_S = 24 * 3600
MIN_STEP_S = 60
"""Two points of the same widget are at least this far apart."""
BUCKETS = 96
"""Points sent to the page: one per 15 minutes, the last value of each period."""

Point = tuple[int, dict[str, float]]


def values(kind: str, data: Any) -> dict[str, float] | None:
    """The numbers of a widget result, by series name."""
    if kind == "ratio" and isinstance(data, dict):
        return {"value": data["value"], "total": data["total"]}
    if kind == "counters" and isinstance(data, list):
        return {str(label): count for label, count in data}
    if kind == "table" and isinstance(data, dict):
        return {"rows": data.get("total", len(data.get("rows", [])))}
    return None


class TrendStore:
    """Points by server and widget. Not thread-safe: the dashboard loop is the only writer."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.points: dict[str, list[Point]] = {}
        self._dirty = False
        if path is not None and path.is_file():
            with contextlib.suppress(OSError, ValueError, TypeError):
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.points = {
                    key: [(int(t), {str(k): float(v) for k, v in vals.items()}) for t, vals in pts]
                    for key, pts in raw.items()
                }

    @staticmethod
    def key(server_id: str, widget_id: str) -> str:
        return f"{server_id}/{widget_id}"

    def add(
        self, server_id: str, widget_id: str, point: dict[str, float], now: float | None = None
    ) -> None:
        """Keep a point. A point less than MIN_STEP_S after the last one replaces it."""
        t = int(now if now is not None else time.time())
        series = self.points.setdefault(self.key(server_id, widget_id), [])
        if series and t - series[-1][0] < MIN_STEP_S:
            series[-1] = (series[-1][0], point)
        else:
            series.append((t, point))
        while series and series[0][0] < t - WINDOW_S:
            series.pop(0)
        self._dirty = True

    def view(self, server_id: str, widget_id: str, now: float | None = None) -> list[list[Any]]:
        """Points for the page: [[epoch_s, {series: value}], ...], at most BUCKETS."""
        t_now = int(now if now is not None else time.time())
        start = t_now - WINDOW_S
        size = WINDOW_S // BUCKETS
        buckets: dict[int, Point] = {}
        for t, vals in self.points.get(self.key(server_id, widget_id), []):
            if t >= start:
                index = min((t - start) // size, BUCKETS - 1)
                buckets[index] = (t, vals)  # the last point of the period
        return [[t, vals] for _, (t, vals) in sorted(buckets.items())]

    def forget(self, server_id: str, keep: set[str]) -> None:
        """Remove the history of widgets that are no longer on the server."""
        prefix = server_id + "/"
        for key in [
            k for k in self.points if k.startswith(prefix) and k[len(prefix) :] not in keep
        ]:
            del self.points[key]
            self._dirty = True

    def save(self) -> None:
        """Write the file if a point changed. Errors are ignored: trends are not critical."""
        if self.path is None or not self._dirty:
            return
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.points, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.path)
            self._dirty = False

"""JSONL audit log (SPEC §8)."""

from __future__ import annotations

import getpass
import json
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from .config import AuditConfig

Event = Literal[
    "session_start",
    "server_switch",
    "llm_request",
    "tool_call",
    "tool_denied",
    "approval",
    "context_trim",
    "report_export",
    "dashboard_error",
    "widget_build",
    "dashboard_alert",
    "handover",
    "fix",
    "error",
    "session_end",
]


class AuditLog:
    def __init__(self, config: AuditConfig, *, model: str) -> None:
        self._config = config
        self.session_id = str(uuid.uuid4())
        self._model = model
        try:
            self._os_user = getpass.getuser()
        except Exception:
            self._os_user = "unknown"
        if config.enabled:
            config.path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def store_unmasked(self) -> bool:
        return self._config.store_unmasked

    def write(
        self,
        event: Event,
        *,
        server_id: str | None = None,
        server_mode: str | None = None,
        **fields: Any,
    ) -> None:
        if not self._config.enabled:
            return
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "session_id": self.session_id,
            "os_user": self._os_user,
            "event": event,
            "server_id": server_id,
            "server_mode": server_mode,
            "model": self._model,
            **fields,
        }
        with self._config.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

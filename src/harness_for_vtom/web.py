"""Local web interface (SPEC §10.4).

One user, one conversation. By default the server listens on 127.0.0.1 only. Every request
must carry the session token, and the Host and Origin headers must be local or one of the
host names allowed with --allowed-host (service mode, SPEC §10.13)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import uuid
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import (
    alerts,
    dashboard,
    diagnosis,
    fixes,
    handover,
    job_search,
    secret_store,
    starters,
    trends,
    widget_builder,
)
from .agent import Session
from .audit import AuditLog
from .config import (
    HarnessConfig,
    JobQuery,
    LLMConfig,
    MCPServerConfig,
    WidgetConfig,
    dump_config,
    load_yaml,
    parse_config,
    write_config,
)
from .contract import CODE_MODE
from .errors import HarnessError, NoServerError
from .guards import is_production
from .i18n import EN, Messages
from .llm import LLMClient, known_models
from .masking import Masker
from .mcp_manager import MCPManager, ServerStatus
from .report import default_filename
from .trends import TrendStore

KEEPALIVE_S = 15.0
TEMPLATE = HarnessConfig.model_validate(
    {"llm": {"model": "", "api_key_env": "HFV_LLM_API_KEY"}, "mcp_servers": []}
)
"""Values of a new configuration in the settings page."""
MAX_ALERTS = 50
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


logger = logging.getLogger(__name__)


class SetupRequiredError(HarnessError):
    """The web interface has no valid configuration yet."""


LOCAL_HOSTS = ("127.0.0.1", "localhost")

# breaks: a single line break in an answer stays a line break (LLMs often omit blank lines).
_markdown = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table")


def render_markdown(text: str) -> str:
    """Convert an LLM answer to HTML. Raw HTML is escaped, unsafe links are refused."""
    return str(_markdown.render(text))


@dataclass
class WebState:
    """Shared state between the HTTP handlers and the running agent turn."""

    session: Session | None
    """None until a valid configuration is loaded (setup mode)."""
    messages: Messages
    config_path: Path | None = None
    """Configuration file edited by the settings page."""
    setup_error: str | None = None
    """Why no session could be opened."""
    force: bool = False
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    require_token: bool = True
    """False in service mode with HFV_WEB_NO_TOKEN: only the Host and Origin checks stay."""
    transcript: list[dict[str, Any]] = field(default_factory=list)
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    approvals: dict[str, asyncio.Future[bool]] = field(default_factory=dict)
    fixes: dict[str, str] = field(default_factory=dict)
    """Corrections proposed in the chat and not answered yet, by id (SPEC §10.15)."""
    turn: asyncio.Task[None] | None = None
    switching: bool = False
    """True while a server switch asks the LLM for a summary."""
    widgets: list[dict[str, Any]] = field(default_factory=list)
    dashboard_server: str | None = None
    dashboard_updated: str = ""
    dashboard_loading: bool = False
    _dashboard_task: asyncio.Task[None] | None = None
    _dashboard_wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    _widget_errors: dict[str, str] = field(default_factory=dict)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    """Last alerts, newest last (SPEC §10.8)."""
    _baseline: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Last good result of each widget of the dashboard server, to detect changes."""
    trends: TrendStore = field(default_factory=TrendStore)
    """Numbers of the widgets over the last 24 hours (SPEC §10.10)."""

    @property
    def live(self) -> Session:
        """The open session. Raise SetupRequiredError in setup mode."""
        if self.session is None:
            raise SetupRequiredError(self.setup_error or "no configuration")
        return self.session

    @property
    def busy(self) -> bool:
        return self.switching or (self.turn is not None and not self.turn.done())

    # -- events -----------------------------------------------------------------

    def publish(self, event: dict[str, Any], *, keep: bool = True) -> None:
        """Send an event to every open page. Kept events are replayed on reload."""
        if keep:
            self.transcript.append(event)
        for queue in list(self.subscribers):
            queue.put_nowait(event)

    def snapshot(self) -> dict[str, Any]:
        """Current state of servers, active server and usage."""
        active = None
        servers: list[dict[str, Any]] = []
        if self.session is None:
            return {
                "type": "state",
                "servers": servers,
                "active": None,
                "busy": False,
                "usage": "",
                "setup_error": self.setup_error or "no configuration",
            }
        mcp = self.session.mcp
        with contextlib.suppress(NoServerError):
            active = mcp.active.config.id
        for sid, state in mcp.servers.items():
            cfg = state.config
            servers.append(
                {
                    "id": sid,
                    "label": cfg.label,
                    "mode": cfg.mode.value,
                    "status": state.status.value,
                    "status_text": self.messages("status_" + state.status.value),
                    "reason": state.reason or "",
                    "profile": state.profile.name if state.profile else "",
                    "code_mode": state.profile is CODE_MODE,
                    "production": is_production(sid, cfg.label),
                    "vtom_version": state.vtom_version or "",
                    "tools": len(state.tools),
                }
            )
        return {
            "type": "state",
            "servers": servers,
            "active": active,
            "busy": self.busy,
            "usage": self.usage_text(),
            "setup_error": None,
        }

    # -- dashboard (SPEC §10.5) ---------------------------------------------------

    def dashboard_event(self) -> dict[str, Any]:
        return {
            "type": "dashboard",
            "server": self.dashboard_server,
            "widgets": self.widgets,
            "updated": self.dashboard_updated,
            "loading": self.dashboard_loading,
            "refresh_s": self._refresh_s(),
            "alerts": self.alerts,
            "job_search": self._job_queries(),
            "environments": self._watched(),
        }

    def _watched(self) -> list[str]:
        """Environments watched on the dashboard server (SPEC §10.14). Empty: all."""
        if self.session is None or self.dashboard_server not in self.session.mcp.servers:
            return []
        return list(self.session.mcp.servers[self.dashboard_server].config.environments)

    def set_watched(self, server_id: str, environments: list[str]) -> HarnessConfig:
        """New configuration with the watched environments of a server, applied without
        a new session (the conversation stays)."""
        assert self.session is not None
        servers = [
            s.model_copy(update={"environments": environments}) if s.id == server_id else s
            for s in self.session.config.mcp_servers
        ]
        config = self.session.config.model_copy(update={"mcp_servers": servers})
        self.session.config = config
        state = self.session.mcp.servers[server_id]
        state.config = next(s for s in servers if s.id == server_id)
        if self.dashboard_server == server_id:
            self._baseline = {}  # new scope: the next refresh is the alert baseline
        self.wake_dashboard()
        return config

    def _job_queries(self) -> dict[str, bool]:
        """Which job queries the dashboard server has (SPEC §10.11)."""
        if self.session is None or self.dashboard_server not in self.session.mcp.servers:
            return {"search": False, "log": False, "history": False}
        cfg = self.session.mcp.servers[self.dashboard_server].config
        return {
            "search": not job_search.empty(cfg.job_search),
            "log": not job_search.empty(cfg.job_log),
            "history": not job_search.empty(cfg.job_history),
        }

    def start_dashboard(self) -> None:
        if self._dashboard_task is None:
            self._dashboard_task = asyncio.create_task(self._dashboard_loop())

    def stop_dashboard(self) -> None:
        if self._dashboard_task is not None:
            self._dashboard_task.cancel()
            self._dashboard_task = None

    def wake_dashboard(self) -> None:
        self._dashboard_wakeup.set()

    async def _dashboard_loop(self) -> None:
        while True:
            self._dashboard_wakeup.clear()
            try:
                await self.refresh_dashboard()
            except Exception as exc:  # keep the loop alive
                self.publish({"type": "notice", "text": f"dashboard: {exc}"}, keep=False)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._dashboard_wakeup.wait(), self._refresh_s())

    def _refresh_s(self) -> int:
        return self.session.config.dashboard.refresh_s if self.session else 60

    async def refresh_dashboard(self) -> None:
        """Run the widgets of the active server and publish the results."""
        if self.session is None:
            self.widgets, self.dashboard_server = [], None
            self.publish(self.dashboard_event(), keep=False)
            return
        mcp = self.session.mcp
        server_id = mcp.active.config.id if mcp.has_active else None
        if server_id != self.dashboard_server:
            self.widgets = []
            self.dashboard_updated = ""
            self._baseline = {}  # a new server: its first refresh is the baseline
        self.dashboard_server = server_id
        if server_id is None or not mcp.servers[server_id].config.dashboard:
            self.widgets = []
            self.publish(self.dashboard_event(), keep=False)
            return
        self.dashboard_loading = True
        self.publish(self.dashboard_event(), keep=False)
        widgets = mcp.servers[server_id].config.dashboard
        order = {w.id: i for i, w in enumerate(widgets)}
        current = {w["id"]: w for w in self.widgets}
        results: list[dashboard.WidgetResult] = []
        try:
            # One query at a time: some servers do not answer parallel vtom_execute calls.
            for widget in widgets:
                result = await dashboard.run_widget(mcp, server_id, widget)
                if self.dashboard_server != server_id:
                    return  # the server changed during the refresh
                # Show each widget as soon as its result arrives.
                results.append(result)
                current[result.id] = self._add_trend(
                    server_id, widget, self._check_alerts(server_id, widget, result.to_dict())
                )
                self.widgets = sorted(
                    (w for w in current.values() if w["id"] in order),
                    key=lambda w: order[w["id"]],
                )
                self.publish(self.dashboard_event(), keep=False)
        finally:
            self.dashboard_loading = False
            if self.dashboard_server == server_id:
                if results:
                    self._audit_widget_errors(server_id, results)
                    self.dashboard_updated = max(r.updated for r in results)
                self.trends.forget(server_id, set(order))
                self.trends.save()
                self.publish(self.dashboard_event(), keep=False)

    def _check_alerts(
        self, server_id: str, widget: WidgetConfig, result: dict[str, Any]
    ) -> dict[str, Any]:
        """Compare with the previous result, publish alerts, mark the new rows."""
        found, new_rows = alerts.compare(
            widget, self._baseline.get(widget.id), result, self.messages, server_id
        )
        if result.get("ok"):
            self._baseline[widget.id] = result
        result["new_rows"] = new_rows
        session = self.live
        mode = session.mcp.servers[server_id].config.mode.value
        for alert in found:
            event = alert.to_dict()
            self.alerts = [*self.alerts, event][-MAX_ALERTS:]
            session.audit.write(
                "dashboard_alert",
                server_id=server_id,
                server_mode=mode,
                widget=alert.widget,
                text=alert.text,
            )
            self.publish({"type": "alert", **event}, keep=False)
        return result

    def _add_trend(
        self, server_id: str, widget: WidgetConfig, result: dict[str, Any]
    ) -> dict[str, Any]:
        """Keep the numbers of a good result and attach the history to the result."""
        point = trends.values(widget.kind, result.get("data")) if result.get("ok") else None
        if point is not None:
            self.trends.add(server_id, widget.id, point)
        result["trend"] = self.trends.view(server_id, widget.id)
        return result

    def _audit_widget_errors(self, server_id: str, results: list[dashboard.WidgetResult]) -> None:
        """Write an audit record when the error of a widget appears or changes."""
        session = self.live
        state = session.mcp.servers[server_id]
        for result in results:
            key = f"{server_id}/{result.id}"
            previous = self._widget_errors.get(key)
            if result.error and result.error != previous:
                session.audit.write(
                    "dashboard_error",
                    server_id=server_id,
                    server_mode=state.config.mode.value,
                    widget=result.id,
                    error=result.error,
                )
            if result.error:
                self._widget_errors[key] = result.error
            else:
                self._widget_errors.pop(key, None)

    def usage_text(self) -> str:
        return self.live.agent.usage.text(self.messages)

    # -- agent callbacks --------------------------------------------------------

    async def approve(self, label: str, mode: str, tool: str, arguments: dict[str, Any]) -> bool:
        """Ask the page for approval and wait for the answer (SPEC §6.2)."""
        approval_id = uuid.uuid4().hex
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.approvals[approval_id] = future
        self.publish(
            {
                "type": "approval",
                "id": approval_id,
                "label": label,
                "mode": mode,
                "tool": tool,
                "arguments": arguments,
                "production": is_production("", label),
            }
        )
        try:
            approved = await future
        except asyncio.CancelledError:
            # Stopped by the user: show the request as denied, then stop the turn.
            self.publish({"type": "approval_done", "id": approval_id, "approved": False})
            raise
        finally:
            self.approvals.pop(approval_id, None)
        self.publish({"type": "approval_done", "id": approval_id, "approved": approved})
        return approved

    def on_tool(self, tool: str, outcome: str, detail: str) -> None:
        self.publish(
            {
                "type": "tool",
                "tool": tool,
                "outcome": outcome,
                "outcome_text": self.messages("outcome_" + outcome),
                "detail": detail,
            }
        )

    def on_notice(self, message: str) -> None:
        self.publish({"type": "notice", "text": message})

    # -- actions ----------------------------------------------------------------

    def start_turn(self, text: str, display: str | None = None) -> None:
        """Run one question. display: what the chat shows, if not the question itself."""
        self.publish({"type": "user", "text": display or text})
        self.turn = asyncio.create_task(self._run_turn(text))
        self.publish(self.snapshot(), keep=False)

    async def _run_turn(self, text: str) -> None:
        try:
            answer = await self.live.agent.run(text)
            self.publish({"type": "answer", "html": render_markdown(answer)})
            fix = self.live.agent.last_fix
            if fix:
                fix_id = uuid.uuid4().hex
                self.fixes[fix_id] = fix
                self.publish({"type": "fix", "id": fix_id, "text": fix})
        except asyncio.CancelledError:
            self.publish({"type": "notice", "text": self.messages("interrupted")})
        except HarnessError as exc:
            self.publish({"type": "error", "text": str(exc)})
        except Exception as exc:  # keep the server alive on unexpected errors
            self.publish({"type": "error", "text": f"{type(exc).__name__}: {exc}"})
        finally:
            self.turn = None
            self.publish(self.snapshot(), keep=False)
            self.wake_dashboard()  # show the effect of actions at once

    def answer_fix(self, fix_id: str, apply: bool) -> bool:
        """Fix or Do nothing on a proposed correction. False if it is unknown or answered."""
        fix = self.fixes.pop(fix_id, None)
        if fix is None:
            return False
        self.publish({"type": "fix_done", "id": fix_id, "applied": apply})
        if self.session is not None:
            mcp = self.session.mcp
            active = mcp.active.config.id if mcp.has_active else None
            self.session.audit.write(
                "fix", server_id=active, decision="applied" if apply else "skipped", fix=fix
            )
        if apply:
            self.start_turn(fixes.fix_prompt(fix), fixes.fix_title(fix, self.messages))
        return True

    def cancel_turn(self) -> None:
        for future in list(self.approvals.values()):
            if not future.done():
                future.set_result(False)
        if self.turn is not None:
            self.turn.cancel()

    async def use_server(self, server_id: str) -> None:
        mcp = self.live.mcp
        state = mcp.servers.get(server_id)
        if state is None:
            raise NoServerError(f"unknown or disabled server: {server_id}")
        if state.status is ServerStatus.OFFLINE:
            await mcp.connect(server_id)
        self.switching = True
        self.publish(self.snapshot(), keep=False)
        try:
            result = await self.live.agent.switch_server(server_id)
        finally:
            self.switching = False
        self.transcript.clear()
        self.fixes.clear()
        self.publish({"type": "clear"}, keep=False)
        if result.summary is not None:
            self.publish(
                {
                    "type": "summary",
                    "title": self.messages("summary_kept"),
                    "html": render_markdown(result.summary),
                }
            )
        elif result.error is not None:
            self.publish(
                {"type": "notice", "text": self.messages("summary_failed", error=result.error)}
            )
        self.wake_dashboard()

    # -- session lifecycle (settings page) -----------------------------------------

    async def open_session(self, config: HarnessConfig, server: str | None = None) -> None:
        """Open a session. On failure, stay in setup mode with the reason."""
        self.messages = Messages(config.ui.language)
        secret_store.load_into_environ(config.required_env_vars())
        try:
            session = await Session.open(
                config, approve=self.approve, force=self.force or config.llm.force_unknown_model
            )
        except HarnessError as exc:
            self.session, self.setup_error = None, str(exc)
            return
        self.session, self.setup_error = session, None
        trend_path = config.audit.path.parent / "trends.json"
        if self.trends.path != trend_path:
            self.trends.save()
            self.trends = TrendStore(trend_path)
        session.agent.on_tool = self.on_tool
        session.agent.on_notice = self.on_notice
        online = [
            sid for sid, st in session.mcp.servers.items() if st.status is ServerStatus.ONLINE
        ]
        wanted = server or config.default_server or (online[0] if len(online) == 1 else None)
        if wanted is not None:
            with contextlib.suppress(NoServerError):
                await session.agent.switch_server(wanted)

    async def close_session(self) -> None:
        self.cancel_turn()
        if self.session is not None:
            session, self.session = self.session, None
            await session.close()

    async def reload(self, config: HarnessConfig) -> None:
        """Apply a new configuration: close the session and open a new one."""
        await self.close_session()
        self.transcript.clear()
        self.widgets, self.dashboard_server, self._widget_errors = [], None, {}
        await self.open_session(config)
        # The page reloads to get labels in the new language and the new state.
        self.publish({"type": "reload"}, keep=False)
        self.wake_dashboard()

    def clear(self) -> None:
        self.live.agent.reset()
        self.transcript.clear()
        self.fixes.clear()
        self.publish({"type": "clear"}, keep=False)
        self.publish({"type": "notice", "text": self.messages("cleared")})


UI_KEYS = (
    "web_title",
    "web_placeholder",
    "web_send",
    "web_stop",
    "web_clear",
    "web_export",
    "web_server",
    "dash_title",
    "dash_refresh",
    "dash_updated",
    "dash_loading",
    "dash_empty",
    "dash_no_server",
    "dash_health",
    "dash_rows",
    "dash_ask_hint",
    "dash_chat",
    "status_online",
    "web_approve",
    "web_deny",
    "web_approved",
    "web_denied",
    "web_fix_title",
    "web_fix",
    "web_fix_skip",
    "web_fix_done",
    "web_fix_skipped",
    "web_disconnected",
    "web_busy",
    "web_no_server",
    "approval_arguments",
    "tool",
    "error",
)


def create_app(state: WebState, *, port: int, extra_hosts: Iterable[str] = ()) -> Starlette:
    """Build the Starlette application.

    extra_hosts: host names or addresses, besides the local ones, that a browser may use
    to reach the page (Host and Origin headers)."""
    names = [*LOCAL_HOSTS, *(h.strip().lower() for h in extra_hosts if h.strip())]
    allowed_hosts = {f"{host}:{port}" for host in names}
    allowed_origins = {f"http://{host}" for host in allowed_hosts}

    def guard(
        request: Request, *, token_in_query: bool = False, need_token: bool = True
    ) -> Response | None:
        """Refuse foreign hosts and origins and requests without the session token."""
        if request.headers.get("host", "").lower() not in allowed_hosts:
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and origin.lower() not in allowed_origins:
            return JSONResponse({"error": "forbidden origin"}, status_code=403)
        if not need_token or not state.require_token:
            return None
        token = (
            request.query_params.get("token", "")
            if token_in_query
            else request.headers.get("x-hfv-token", "")
        )
        if not secrets.compare_digest(token, state.token):
            return JSONResponse({"error": "invalid token"}, status_code=403)
        return None

    async def index(request: Request) -> Response:
        # The page holds no data. The token is checked on /events and /api/*.
        refused = guard(request, need_token=False)
        if refused is not None:
            return refused
        page = (resources.files("harness_for_vtom") / "static" / "index.html").read_text("utf-8")
        headers = {
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        }
        return HTMLResponse(page, headers=headers)

    async def events(request: Request) -> Response:
        refused = guard(request, token_in_query=True)
        if refused is not None:
            return refused
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def stream() -> AsyncIterator[str]:
            labels = {key: state.messages(key) for key in UI_KEYS}
            labels.update(
                {k: state.messages(k) for k in EN if k.startswith(("set_", "web_", "dash_"))}
            )
            first = [
                {"type": "hello", "labels": labels, "language": state.messages.language},
                state.snapshot(),
                state.dashboard_event(),
                *state.transcript,
            ]
            state.subscribers.add(queue)
            try:
                for event in first:
                    yield _sse(event)
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_S)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield _sse(event)
            finally:
                state.subscribers.discard(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def body(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    async def ask(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        text = str((await body(request)).get("text", "")).strip()
        if not text:
            return JSONResponse({"error": "empty message"}, status_code=400)
        if state.busy:
            return JSONResponse({"error": state.messages("web_busy")}, status_code=409)
        try:
            state.live.mcp.active  # noqa: B018 - raises if no server is active
        except SetupRequiredError:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        except NoServerError:
            return JSONResponse({"error": state.messages("web_no_server")}, status_code=409)
        state.start_turn(text)
        return JSONResponse({"ok": True})

    async def diagnose(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        job = str(data.get("job") or "").strip()
        env = str(data.get("env") or "").strip()
        app_name = str(data.get("app") or "").strip()
        if not job:
            return JSONResponse({"error": "no job"}, status_code=400)
        if state.busy:
            return JSONResponse({"error": state.messages("web_busy")}, status_code=409)
        try:
            state.live.mcp.active  # noqa: B018 - raises if no server is active
        except SetupRequiredError:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        except NoServerError:
            return JSONResponse({"error": state.messages("web_no_server")}, status_code=409)
        state.start_turn(
            diagnosis.diagnose_prompt(env, app_name, job, state.messages),
            diagnosis.diagnose_title(env, app_name, job, state.messages),
        )
        return JSONResponse({"ok": True})

    async def diagnose_date(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        values = {k: str(data.get(k, "")).strip()[:200] for k in diagnosis.DATE_FIELDS}
        if not values["date"]:
            return JSONResponse({"error": "missing date"}, status_code=400)
        if state.busy:
            return JSONResponse({"error": state.messages("web_busy")}, status_code=409)
        try:
            state.live.mcp.active  # noqa: B018 - raises if no server is active
        except SetupRequiredError:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        except NoServerError:
            return JSONResponse({"error": state.messages("web_no_server")}, status_code=409)
        state.start_turn(
            diagnosis.diagnose_date_prompt(values, state.messages),
            diagnosis.diagnose_date_title(values, state.messages),
        )
        return JSONResponse({"ok": True})

    async def approve(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        future = state.approvals.get(str(data.get("id", "")))
        if future is None or future.done():
            return JSONResponse({"error": "unknown approval"}, status_code=404)
        future.set_result(data.get("approved") is True)
        return JSONResponse({"ok": True})

    async def fix(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        fix_id, apply = str(data.get("id", "")), data.get("apply") is True
        if fix_id not in state.fixes:
            return JSONResponse({"error": "unknown correction"}, status_code=404)
        if apply and state.busy:
            return JSONResponse({"error": state.messages("web_busy")}, status_code=409)
        state.answer_fix(fix_id, apply)
        return JSONResponse({"ok": True})

    async def cancel(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        state.cancel_turn()
        return JSONResponse({"ok": True})

    async def export(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        masked = request.query_params.get("masked") == "1"
        if state.session is None:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        text = state.session.report(state.messages, masked=masked)
        state.session.audit.write("report_export", file=None, masked=masked)
        return Response(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{default_filename()}"',
                "Cache-Control": "no-store",
            },
        )

    async def refresh(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        state.wake_dashboard()
        return JSONResponse({"ok": True})

    # -- settings (SPEC §10.6) ------------------------------------------------------

    def secret_status(names: list[str]) -> dict[str, str | None]:
        return {n: secret_store.source(n) for n in names if ENV_NAME_RE.match(n)}

    async def settings_get(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        path = state.config_path
        text = path.read_text(encoding="utf-8") if path and path.is_file() else ""
        config = state.session.config if state.session else None
        if config is None and text:
            with contextlib.suppress(HarnessError):
                config = parse_config(load_yaml(text))
        return JSONResponse(
            {
                "path": str(path) if path else "",
                "exists": bool(path and path.is_file()),
                "yaml": text,
                "config": config.model_dump(mode="json") if config else None,
                "error": state.setup_error,
                "keyring": secret_store.available(),
                "secret_backend": secret_store.backend(),
                "secrets": secret_status(config.required_env_vars() if config else []),
                "template": TEMPLATE.model_dump(mode="json"),
                "presets": presets(),
                "starters": starters.STARTERS,
                "models": known_models(),
            }
        )

    async def settings_save(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        if state.busy:
            return JSONResponse({"error": state.messages("web_busy")}, status_code=409)
        if state.config_path is None:
            return JSONResponse({"error": "no configuration path"}, status_code=409)
        data = await body(request)
        try:
            if isinstance(data.get("yaml"), str):
                text = data["yaml"]
                config = parse_config(load_yaml(text))
            else:
                config = parse_config(data.get("config"))
                text = dump_config(config)
        except HarnessError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        try:
            write_config(state.config_path, text)
        except OSError as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        await state.reload(config)
        return JSONResponse({"ok": True, "error": state.setup_error})

    async def secret_set(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        name = str(data.get("name", ""))
        if not ENV_NAME_RE.match(name):
            return JSONResponse({"error": "invalid variable name"}, status_code=400)
        try:
            secret_store.set_secret(name, str(data.get("value", "")))
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"ok": True, "source": secret_store.source(name)})

    def detail_ask_bad(preset_id: str) -> str | None:
        try:
            return state.messages("preset_detail_ask_bad_" + preset_id)
        except KeyError:  # no special question for this preset
            return None

    def preset_ask(preset_id: str) -> str:
        """The row question of a preset: its own one, or the jobs in error one."""
        own = "preset_ask_" + preset_id
        return state.messages(own) if own in EN else state.messages("preset_ask")

    def presets() -> list[dict[str, Any]]:
        out = []
        for item in widget_builder.PRESETS:
            widget = widget_builder.preset_widget(
                item,
                state.messages("preset_" + item.id),
                preset_ask(item.id) if item.ask else None,
                state.messages("preset_detail_ask_" + item.id) if item.detail_goal else None,
                detail_ask_bad(item.id) if item.detail_goal else None,
            )
            out.append(widget.model_dump(mode="json"))
        return out

    @contextlib.asynccontextmanager
    async def probe(data: dict[str, Any]) -> AsyncIterator[tuple[HarnessConfig, MCPManager, str]]:
        """Connect to one server of the configuration sent by the page (not the saved file)."""
        config = parse_config(data.get("config"))
        server_id = str(data.get("server_id", ""))
        servers = [s for s in config.mcp_servers if s.id == server_id]
        if not servers:
            raise HarnessError(f"unknown server: {server_id}")
        config = config.model_copy(update={"mcp_servers": servers, "default_server": None})
        secret_store.load_into_environ(config.required_env_vars())
        missing = [n for n in config.required_env_vars() if n not in os.environ]
        if missing:
            raise HarnessError(f"missing secret: {', '.join(missing)}")
        mcp = MCPManager(config, retry_interval_s=None)
        try:
            await mcp.connect_all()
            st = mcp.servers[server_id]
            if st.status is not ServerStatus.ONLINE:
                raise HarnessError(f"server {st.config.label} is {st.status}: {st.reason or ''}")
            yield config, mcp, server_id
        finally:
            await mcp.close()

    def widget_of(data: dict[str, Any]) -> WidgetConfig:
        try:
            return WidgetConfig.model_validate(data.get("widget"))
        except ValidationError as exc:
            raise HarnessError(_first_error(exc)) from None

    async def widget_test(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        try:
            widget = widget_of(data)
            async with probe(data) as (_, mcp, server_id):
                if data.get("part") == "detail":
                    result = await dashboard.run_detail(mcp, server_id, widget)
                else:
                    result = await dashboard.run_widget(mcp, server_id, widget)
        except HarnessError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        return JSONResponse(result.to_dict())

    async def widget_build(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        try:
            widget = widget_of(data)
            async with probe(data) as (config, mcp, server_id):
                llm = LLMClient(config.llm)
                builder = widget_builder.WidgetBuilder(
                    llm, mcp, server_id, Masker.from_config(config.masking)
                )
                if data.get("part") == "detail":
                    result = await widget_builder.build_detail(builder, widget)
                else:
                    result = await builder.build(widget)
        except HarnessError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        server = config.mcp_servers[0]
        AuditLog(config.audit, model=config.llm.model).write(
            "widget_build",
            server_id=server.id,
            server_mode=server.mode.value,
            widget=widget.id,
            part="detail" if data.get("part") == "detail" else "main",
            ok=result.ok,
            attempts=result.attempts,
            error=result.error,
            code=result.code,
            cost_usd=result.cost_usd,
        )
        return JSONResponse(result.to_dict())

    async def dashboard_detail(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        try:
            mcp = state.live.mcp
            server = mcp.active
        except SetupRequiredError:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        except NoServerError:
            return JSONResponse({"error": state.messages("web_no_server")}, status_code=409)
        widget = next((w for w in server.config.dashboard if w.id == data.get("widget")), None)
        if widget is None or widget.detail is None:
            return JSONResponse({"error": "no detail query for this widget"}, status_code=404)
        label = data.get("label")
        result = await dashboard.run_detail(
            mcp, server.config.id, widget, str(label) if label is not None else None
        )
        return JSONResponse(result.to_dict())

    def active_server() -> tuple[MCPManager, MCPServerConfig] | Response:
        try:
            mcp = state.live.mcp
            return mcp, mcp.active.config
        except SetupRequiredError:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        except NoServerError:
            return JSONResponse({"error": state.messages("web_no_server")}, status_code=409)

    async def jobs_search(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        found = active_server()
        if isinstance(found, Response):
            return found
        mcp, server = found
        if job_search.empty(server.job_search):
            return JSONResponse({"error": "no job search query"}, status_code=404)
        result = await job_search.run_search(
            mcp, server.id, server.job_search, str(data.get("query", ""))
        )
        return JSONResponse(result.to_dict())

    async def environments_get(request: Request) -> Response:
        """All environments of the active server and the watched ones (SPEC §10.14)."""
        refused = guard(request)
        if refused is not None:
            return refused
        found = active_server()
        if isinstance(found, Response):
            return found
        mcp, server = found
        try:
            is_error, text = await asyncio.wait_for(
                mcp.call_tool("vtom_execute", {"code": starters.ENVIRONMENTS}, server_id=server.id),
                dashboard.WIDGET_TIMEOUT_S,
            )
        except Exception as exc:
            is_error, text = True, f"{type(exc).__name__}: {exc}"
        names: list[str] = []
        if not is_error:
            with contextlib.suppress(ValueError):
                value = json.loads(text)
                if isinstance(value, list):
                    names = [str(v) for v in value if isinstance(v, str) and v]
        if is_error or not names:
            error = text[:300] if is_error else state.messages("dash_env_none")
            return JSONResponse({"error": error, "selected": server.environments}, status_code=502)
        return JSONResponse({"all": names, "selected": server.environments})

    async def environments_save(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        if state.config_path is None:
            return JSONResponse({"error": "no configuration path"}, status_code=409)
        found = active_server()
        if isinstance(found, Response):
            return found
        _, server = found
        selected = (await body(request)).get("selected")
        if not isinstance(selected, list) or not all(isinstance(x, str) for x in selected):
            return JSONResponse({"error": "selected must be a list of names"}, status_code=400)
        names = sorted({x.strip() for x in selected if x.strip()})
        config = state.set_watched(server.id, names)
        try:
            write_config(state.config_path, dump_config(config))
        except OSError as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse({"ok": True, "selected": names})

    def job_of(data: dict[str, Any]) -> dict[str, str]:
        return {k: str(data.get(k) or "") for k in ("env", "app", "job")}

    async def jobs_log(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        found = active_server()
        if isinstance(found, Response):
            return found
        mcp, server = found
        if job_search.empty(server.job_log):
            return JSONResponse({"error": "no job log query"}, status_code=404)
        job = job_of(data)
        if not job["job"]:
            return JSONResponse({"error": "job is required"}, status_code=400)
        return JSONResponse(await job_search.run_log(mcp, server.id, server.job_log, job))

    async def jobs_history(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        found = active_server()
        if isinstance(found, Response):
            return found
        mcp, server = found
        if job_search.empty(server.job_history):
            return JSONResponse({"error": "no job history query"}, status_code=404)
        job = job_of(data)
        if not job["job"]:
            return JSONResponse({"error": "job is required"}, status_code=400)
        result = await job_search.run_history(mcp, server.id, server.job_history, job)
        return JSONResponse(result.to_dict())

    def server_of(config: HarnessConfig) -> MCPServerConfig:
        return config.mcp_servers[0]  # probe() keeps only the tested server

    async def sample_job(
        mcp: MCPManager, server: MCPServerConfig, data: dict[str, Any]
    ) -> dict[str, str]:
        """The job given by the page, else the first job found with the test text."""
        job = job_of(data)
        if job["job"]:
            return job
        found = await job_search.run_search(
            mcp, server.id, server.job_search, str(data.get("query", ""))
        )
        rows = found.data["rows"] if found.ok else []
        if not rows:
            raise HarnessError(state.messages("set_js_need_job"))
        return {k: str(rows[0].get(k, "")) for k in ("env", "app", "job")}

    async def jobs_test(request: Request) -> Response:
        """Test the job search or job log query of the configuration sent by the page."""
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        try:
            async with probe(data) as (config, mcp, server_id):
                server = server_of(config)
                if data.get("part") == "log":
                    job = await sample_job(mcp, server, data)
                    log = await job_search.run_log(mcp, server_id, server.job_log, job)
                    return JSONResponse({**log, "job": job})
                if data.get("part") == "history":
                    job = await sample_job(mcp, server, data)
                    runs = await job_search.run_history(mcp, server_id, server.job_history, job)
                    return JSONResponse({**runs.to_dict(), "job": job})
                result = await job_search.run_search(
                    mcp, server_id, server.job_search, str(data.get("query", ""))
                )
        except HarnessError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        return JSONResponse(result.to_dict())

    async def jobs_build(request: Request) -> Response:
        """Write the job search or job log query with the assistant."""
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        part = data.get("part") if data.get("part") in ("log", "history") else "search"
        sample = str(data.get("query", ""))
        try:
            async with probe(data) as (config, mcp, server_id):
                server = server_of(config)
                builder = widget_builder.WidgetBuilder(
                    LLMClient(config.llm), mcp, server_id, Masker.from_config(config.masking)
                )
                if part == "search":
                    result = await widget_builder.build_search(
                        builder, server.job_search or JobQuery(), sample
                    )
                elif part == "log":  # a real job for the test runs
                    result = await widget_builder.build_log(
                        builder, await sample_job(mcp, server, data)
                    )
                else:
                    result = await widget_builder.build_history(
                        builder, await sample_job(mcp, server, data)
                    )
        except HarnessError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        AuditLog(config.audit, model=config.llm.model).write(
            "widget_build",
            server_id=server.id,
            server_mode=server.mode.value,
            widget=f"job_{part}",
            part="main",
            ok=result.ok,
            attempts=result.attempts,
            error=result.error,
            code=result.code,
            cost_usd=result.cost_usd,
        )
        return JSONResponse(result.to_dict())

    async def handover_post(request: Request) -> Response:
        """Write the shift handover note of the active server (SPEC §10.12)."""
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        try:
            hours = max(1, min(48, int(data.get("hours", 8))))
        except (TypeError, ValueError):
            return JSONResponse({"error": "hours must be a number"}, status_code=400)
        found = active_server()
        if isinstance(found, Response):
            return found
        _, server = found
        try:
            return await make_handover(server, hours)
        except HarnessError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        except Exception as exc:  # show the cause in the page, not an endless wait
            logger.exception("handover failed")
            return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    async def make_handover(server: MCPServerConfig, hours: int) -> Response:
        session = state.live
        facts = handover.collect(
            server_id=server.id,
            server_label=server.label,
            server_mode=server.mode.value,
            audit_path=session.config.audit.path,
            widgets=state.widgets if state.dashboard_server == server.id else [],
            trends=state.trends,
            hours=hours,
        )
        masker = Masker.from_config(session.config.masking)
        markdown, response = await handover.write(session.llm, facts, state.messages, masker)
        session.agent.usage.add(response)
        state.publish(state.snapshot(), keep=False)
        session.audit.write(
            "handover",
            server_id=server.id,
            server_mode=server.mode.value,
            hours=hours,
            alerts=len(facts.alerts),
            actions=len(facts.actions),
            cost_usd=response.usage.cost_usd,
        )
        stamp = facts.end.astimezone().strftime("%Y%m%d-%H%M")
        return JSONResponse(
            {
                "markdown": markdown,
                "html": render_markdown(markdown),
                "filename": f"hfv-handover-{server.id}-{stamp}.md",
            }
        )

    async def secret_status_post(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        names = (await body(request)).get("names")
        names = [str(n) for n in names] if isinstance(names, list) else []
        return JSONResponse({"secrets": secret_status(names)})

    async def test_llm(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        try:
            llm_config = LLMConfig.model_validate((await body(request)).get("llm"))
        except ValidationError as exc:
            return JSONResponse({"ok": False, "error": _first_error(exc)})
        if llm_config.api_key_env:
            secret_store.load_into_environ([llm_config.api_key_env])
            if llm_config.api_key_env not in os.environ:
                missing = f"missing secret: {llm_config.api_key_env}"
                return JSONResponse({"ok": False, "error": missing})
        client = LLMClient(llm_config)
        declared = not client.check_function_calling(force=True)
        try:
            reply = await client.complete(
                [{"role": "user", "content": "Reply with the single word OK."}], []
            )
        except HarnessError as exc:
            return JSONResponse({"ok": False, "error": str(exc), "function_calling": declared})
        return JSONResponse(
            {"ok": True, "function_calling": declared, "answer": (reply.text or "")[:200]}
        )

    async def test_server(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        server = (await body(request)).get("server")
        try:
            config = parse_config({"llm": {"model": "test"}, "mcp_servers": [server]})
        except HarnessError as exc:
            return JSONResponse({"ok": False, "error": str(exc)})
        server_config = config.mcp_servers[0]
        secret_store.load_into_environ(config.required_env_vars())
        missing = [n for n in config.required_env_vars() if n not in os.environ]
        if missing:
            return JSONResponse({"ok": False, "error": f"missing secret: {', '.join(missing)}"})
        mcp = MCPManager(config, retry_interval_s=None)
        try:
            await mcp.connect_all()
            st = mcp.servers[server_config.id]
            return JSONResponse(
                {
                    "ok": st.status is ServerStatus.ONLINE,
                    "status": st.status.value,
                    "error": st.reason,
                    "profile": st.profile.name if st.profile else "",
                    "tools": len(st.discovered_tools),
                    "vtom_version": st.vtom_version or "",
                }
            )
        finally:
            await mcp.close()

    async def command(request: Request) -> Response:
        refused = guard(request)
        if refused is not None:
            return refused
        data = await body(request)
        name = data.get("name")
        if state.busy:
            return JSONResponse({"error": state.messages("web_busy")}, status_code=409)
        try:
            if name == "use":
                await state.use_server(str(data.get("server", "")))
            elif name == "clear":
                state.clear()
            else:
                return JSONResponse({"error": "unknown command"}, status_code=400)
        except SetupRequiredError:
            return JSONResponse({"error": state.messages("web_setup")}, status_code=409)
        except HarnessError as exc:
            state.publish(state.snapshot(), keep=False)
            return JSONResponse({"error": str(exc)}, status_code=409)
        state.publish(state.snapshot(), keep=False)
        return JSONResponse({"ok": True})

    return Starlette(
        routes=[
            Route("/", index),
            Route("/events", events),
            Route("/api/ask", ask, methods=["POST"]),
            Route("/api/diagnose", diagnose, methods=["POST"]),
            Route("/api/diagnose_date", diagnose_date, methods=["POST"]),
            Route("/api/approve", approve, methods=["POST"]),
            Route("/api/fix", fix, methods=["POST"]),
            Route("/api/cancel", cancel, methods=["POST"]),
            Route("/api/command", command, methods=["POST"]),
            Route("/api/export", export),
            Route("/api/dashboard/refresh", refresh, methods=["POST"]),
            Route("/api/dashboard/detail", dashboard_detail, methods=["POST"]),
            Route("/api/environments", environments_get, methods=["GET"]),
            Route("/api/environments", environments_save, methods=["POST"]),
            Route("/api/settings", settings_get),
            Route("/api/settings", settings_save, methods=["POST"]),
            Route("/api/secret", secret_set, methods=["POST"]),
            Route("/api/secrets", secret_status_post, methods=["POST"]),
            Route("/api/test/llm", test_llm, methods=["POST"]),
            Route("/api/test/server", test_server, methods=["POST"]),
            Route("/api/widget/test", widget_test, methods=["POST"]),
            Route("/api/widget/build", widget_build, methods=["POST"]),
            Route("/api/handover", handover_post, methods=["POST"]),
            Route("/api/jobs/search", jobs_search, methods=["POST"]),
            Route("/api/jobs/log", jobs_log, methods=["POST"]),
            Route("/api/jobs/history", jobs_history, methods=["POST"]),
            Route("/api/jobs/test", jobs_test, methods=["POST"]),
            Route("/api/jobs/build", jobs_build, methods=["POST"]),
        ]
    )


def _first_error(exc: ValidationError) -> str:
    first = exc.errors()[0]
    return f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}"


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"

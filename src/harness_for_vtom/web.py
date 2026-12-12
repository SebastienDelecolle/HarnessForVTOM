"""Local web interface (SPEC §10.4).

One user, one conversation. The server listens on 127.0.0.1 only. Every request must
carry the random session token, and the Host and Origin headers must be local."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

from markdown_it import MarkdownIt
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import dashboard
from .agent import Session
from .contract import CODE_MODE
from .errors import HarnessError, NoServerError
from .guards import is_production
from .i18n import Messages
from .mcp_manager import ServerStatus
from .report import default_filename

KEEPALIVE_S = 15.0
LOCAL_HOSTS = ("127.0.0.1", "localhost")

_markdown = MarkdownIt("commonmark", {"html": False}).enable("table")


def render_markdown(text: str) -> str:
    """Convert an LLM answer to HTML. Raw HTML is escaped, unsafe links are refused."""
    return str(_markdown.render(text))


@dataclass
class WebState:
    """Shared state between the HTTP handlers and the running agent turn."""

    session: Session
    messages: Messages
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    transcript: list[dict[str, Any]] = field(default_factory=list)
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    approvals: dict[str, asyncio.Future[bool]] = field(default_factory=dict)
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
        mcp = self.session.mcp
        active = None
        with contextlib.suppress(NoServerError):
            active = mcp.active.config.id
        servers = []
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
        }

    # -- dashboard (SPEC §10.5) ---------------------------------------------------

    def dashboard_event(self) -> dict[str, Any]:
        return {
            "type": "dashboard",
            "server": self.dashboard_server,
            "widgets": self.widgets,
            "updated": self.dashboard_updated,
            "loading": self.dashboard_loading,
            "refresh_s": self.session.config.dashboard.refresh_s,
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
                await asyncio.wait_for(
                    self._dashboard_wakeup.wait(), self.session.config.dashboard.refresh_s
                )

    async def refresh_dashboard(self) -> None:
        """Run the widgets of the active server and publish the results."""
        mcp = self.session.mcp
        server_id = mcp.active.config.id if mcp.has_active else None
        if server_id != self.dashboard_server:
            self.widgets = []
            self.dashboard_updated = ""
        self.dashboard_server = server_id
        if server_id is None or not mcp.servers[server_id].config.dashboard:
            self.widgets = []
            self.publish(self.dashboard_event(), keep=False)
            return
        self.dashboard_loading = True
        self.publish(self.dashboard_event(), keep=False)
        try:
            results = await dashboard.refresh(mcp, server_id)
        finally:
            self.dashboard_loading = False
        if self.dashboard_server != server_id:
            return  # the server changed during the refresh
        self._audit_widget_errors(server_id, results)
        self.widgets = [r.to_dict() for r in results]
        self.dashboard_updated = max((r.updated for r in results), default="")
        self.publish(self.dashboard_event(), keep=False)

    def _audit_widget_errors(self, server_id: str, results: list[dashboard.WidgetResult]) -> None:
        """Write an audit record when the error of a widget appears or changes."""
        state = self.session.mcp.servers[server_id]
        for result in results:
            key = f"{server_id}/{result.id}"
            previous = self._widget_errors.get(key)
            if result.error and result.error != previous:
                self.session.audit.write(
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
        return self.session.agent.usage.text(self.messages)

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

    def start_turn(self, text: str) -> None:
        self.publish({"type": "user", "text": text})
        self.turn = asyncio.create_task(self._run_turn(text))
        self.publish(self.snapshot(), keep=False)

    async def _run_turn(self, text: str) -> None:
        try:
            answer = await self.session.agent.run(text)
            self.publish({"type": "answer", "html": render_markdown(answer)})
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

    def cancel_turn(self) -> None:
        for future in list(self.approvals.values()):
            if not future.done():
                future.set_result(False)
        if self.turn is not None:
            self.turn.cancel()

    async def use_server(self, server_id: str) -> None:
        mcp = self.session.mcp
        state = mcp.servers.get(server_id)
        if state is None:
            raise NoServerError(f"unknown or disabled server: {server_id}")
        if state.status is ServerStatus.OFFLINE:
            await mcp.connect(server_id)
        self.switching = True
        self.publish(self.snapshot(), keep=False)
        try:
            result = await self.session.agent.switch_server(server_id)
        finally:
            self.switching = False
        self.transcript.clear()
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

    def clear(self) -> None:
        self.session.agent.reset()
        self.transcript.clear()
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
    "web_disconnected",
    "web_busy",
    "web_no_server",
    "approval_arguments",
    "tool",
    "error",
)


def create_app(state: WebState, *, port: int) -> Starlette:
    """Build the Starlette application."""
    allowed_hosts = {f"{host}:{port}" for host in LOCAL_HOSTS}
    allowed_origins = {f"http://{host}" for host in allowed_hosts}

    def guard(
        request: Request, *, token_in_query: bool = False, need_token: bool = True
    ) -> Response | None:
        """Refuse foreign hosts and origins and requests without the session token."""
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            return JSONResponse({"error": "forbidden origin"}, status_code=403)
        if not need_token:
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
            state.session.mcp.active  # noqa: B018 - raises if no server is active
        except NoServerError:
            return JSONResponse({"error": state.messages("web_no_server")}, status_code=409)
        state.start_turn(text)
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
            Route("/api/approve", approve, methods=["POST"]),
            Route("/api/cancel", cancel, methods=["POST"]),
            Route("/api/command", command, methods=["POST"]),
            Route("/api/export", export),
            Route("/api/dashboard/refresh", refresh, methods=["POST"]),
        ]
    )


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"

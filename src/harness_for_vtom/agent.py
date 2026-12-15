"""Agent loop (SPEC §9)."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from . import guards
from .audit import AuditLog
from .config import HarnessConfig, check_env_vars
from .contract import CLASSIC, CODE_MODE
from .errors import HarnessError, LLMError
from .fixes import split_fix
from .guards import Decision
from .i18n import Messages
from .llm import LLMClient, LLMResponse, ToolCall, mcp_tool_to_openai
from .masking import Masker
from .mcp_manager import MCPManager, ServerState
from .report import Action, Transcript, Turn, now, render_report, write_report

# Called with (server_label, server_mode, tool_name, unmasked_arguments). Returns approval.
ApprovalCallback = Callable[[str, str, str, dict[str, Any]], Awaitable[bool]]

# Called with a short message when the history is trimmed, for display only.
NoticeCallback = Callable[[str], None]

SUMMARY_RESULT_CHARS = 2_000  # tool result size in the text sent for a summary
FALLBACK_CONTEXT_TOKENS = 32_000  # used when LiteLLM does not know the model
REMOVED_RESULT = "[result removed to fit the context window]"


@dataclass
class SessionUsage:
    """Cumulated LLM usage of a session."""

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_known: bool = True
    """False if the price of at least one request is unknown."""

    def add(self, response: LLMResponse) -> None:
        self.requests += 1
        self.input_tokens += response.usage.input_tokens
        self.output_tokens += response.usage.output_tokens
        if response.usage.cost_usd is None:
            self.cost_known = False
        else:
            self.cost_usd += response.usage.cost_usd

    def text(self, messages: Messages, *, label: bool = True) -> str:
        """One line with the totals, in the interface language."""
        if self.cost_known:
            cost = messages("cost_known", cost=self.cost_usd)
        elif self.cost_usd:
            cost = messages("cost_partial", cost=self.cost_usd)
        else:
            cost = messages("cost_unknown")
        values = messages(
            "usage_values",
            requests=self.requests,
            input=self.input_tokens,
            output=self.output_tokens,
            cost=cost,
        )
        return messages("usage_line", values=values) if label else values


@dataclass
class SwitchResult:
    """Result of a server switch (SPEC §5.2)."""

    summary: str | None = None
    """Unmasked summary kept for the new server, if any."""
    error: str | None = None
    """Why no summary could be made, if the LLM call failed."""


# Called with (tool_name, outcome, detail) after each tool call, for display only.
# outcome: "ok", "error", "denied" or "rejected".
ToolCallback = Callable[[str, str, str], None]


def load_system_prompt(name: str = "system.md") -> str:
    return (resources.files("harness_for_vtom") / "prompts" / name).read_text("utf-8")


class Agent:
    def __init__(
        self,
        config: HarnessConfig,
        llm: LLMClient,
        mcp: MCPManager,
        masker: Masker,
        audit: AuditLog,
        approve: ApprovalCallback | None,
    ) -> None:
        self._config = config
        self._llm = llm
        self._mcp = mcp
        self._masker = masker
        self._audit = audit
        self._approve = approve  # None = non-interactive: ASK becomes DENY
        self.history: list[dict[str, Any]] = []
        self.on_tool: ToolCallback | None = None
        self.on_notice: NoticeCallback | None = None
        self.last_fix: str | None = None
        """Correction proposed by the last answer and not made (SPEC §10.15)."""
        self.usage = SessionUsage()
        self.transcript = Transcript()
        self._carry_over: tuple[str, str] | None = None
        """(previous server label, unmasked summary) for the next system message."""
        """Record of the whole session for the report. Not cleared by reset()."""
        self.context_budget = self._compute_budget()

    def _compute_budget(self) -> int:
        """Token budget for the history (SPEC §9.1)."""
        configured = self._config.agent.max_context_tokens
        if configured is not None:
            return configured
        window = self._llm.context_window() or FALLBACK_CONTEXT_TOKENS
        # Keep room for the answer and a 10 % margin for token count errors.
        return max(2_000, int(window * 0.9) - self._config.llm.max_tokens)

    def context_tokens(self, state: ServerState | None = None) -> int:
        """Current size of the history plus the tool definitions, in tokens."""
        state = state or self._mcp.active
        return self._llm.count_tokens(self.history, self._tools(state))

    @staticmethod
    def _tools(state: ServerState) -> list[dict[str, Any]]:
        return [mcp_tool_to_openai(t.name, t.description, t.input_schema) for t in state.tools]

    def reset(self) -> None:
        """Clear history, summary and masking map (server switch, /clear)."""
        self.history.clear()
        self._carry_over = None
        self._masker.reset()

    async def switch_server(self, server_id: str) -> SwitchResult:
        """Make a server active (SPEC §5.2). Raise NoServerError if it is not online.

        With on_server_switch: summary, a summary of the conversation is kept."""
        previous = self._mcp.active if self._mcp.has_active else None
        state = self._mcp.use(server_id)
        result = SwitchResult()
        wanted = (
            self._config.agent.on_server_switch == "summary"
            and previous is not None
            and previous.config.id != state.config.id
            and any(m["role"] == "user" for m in self.history)
        )
        if wanted:
            assert previous is not None
            try:
                result.summary = await self._summarise(previous)
            except LLMError as exc:
                result.error = str(exc)
                self._audit_event("error", previous, error=str(exc), error_type=type(exc).__name__)
        self.reset()
        if result.summary and previous is not None:
            self._carry_over = (previous.config.label, result.summary)
        self._audit.write(
            "server_switch",
            server_id=state.config.id,
            server_mode=state.config.mode.value,
            previous_server_id=previous.config.id if previous else None,
            summary=result.summary is not None,
        )
        return result

    def _conversation_text(self) -> str:
        """History as plain masked text, for the summary request."""
        lines: list[str] = []
        for message in self.history:
            role = message["role"]
            content = str(message.get("content") or "")
            if role == "user":
                lines.append(f"Operator: {content}")
            elif role == "assistant":
                if content:
                    lines.append(f"Assistant: {content}")
                for call in message.get("tool_calls") or []:
                    function = call.get("function", {})
                    lines.append(
                        f"Tool call: {function.get('name')} {function.get('arguments', '')}"
                    )
            elif role == "tool":
                if len(content) > SUMMARY_RESULT_CHARS:
                    content = content[:SUMMARY_RESULT_CHARS] + " [cut]"
                lines.append(f"Tool result: {content}")
        return "\n\n".join(lines)

    async def _summarise(self, previous: ServerState) -> str | None:
        """Ask the LLM for a summary of the conversation. Return it unmasked."""
        text = self._conversation_text()
        prompt = load_system_prompt("summary.md").rstrip()
        # Keep the newest part if the text is larger than the budget (4 chars per token).
        limit = max(4_000, self.context_budget * 3)
        if len(text) > limit:
            text = "[older part cut]\n" + text[-limit:]
        messages = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": f"Conversation on server {previous.config.label}:\n\n{text}",
            },
        ]
        started = time.monotonic()
        response = await self._llm.complete(messages, [])
        self.usage.add(response)
        self._audit_event(
            "llm_request",
            previous,
            purpose="summary",
            messages=len(messages),
            tools=0,
            tool_calls=len(response.tool_calls),
            duration_ms=_elapsed_ms(started),
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=response.usage.cost_usd,
        )
        summary = (response.text or "").strip()
        return self._masker.unmask(summary) if summary else None

    def _system_message(self, state: ServerState) -> dict[str, Any]:
        cfg = state.config
        lines = [
            load_system_prompt().rstrip(),
            "",
            f"Active server: {self._masker.mask(cfg.label)}",
            f"Mode: {cfg.mode.value}",
        ]
        if state.vtom_version:
            lines.append(f"VTOM version: {state.vtom_version}")
        if state.profile is CODE_MODE:
            lines += ["", load_system_prompt("code_mode.md").rstrip()]
        if self._carry_over is not None:
            label, summary = self._carry_over
            lines += [
                "",
                f"Summary of the previous conversation, on server {self._masker.mask(label)}.",
                "These facts describe objects of that server, not of the active server.",
                "Check an object on the active server before any action on it.",
                "",
                self._masker.mask(summary),
            ]
        return {"role": "system", "content": "\n".join(lines)}

    async def run(self, user_message: str) -> str:
        """Run one user turn and return the unmasked final answer (SPEC §9).

        On an LLM or harness error the turn is removed from the history, an audit
        record is written and the error is raised to the caller."""
        state = self._mcp.active
        cfg = state.config
        turn = Turn(now(), cfg.id, cfg.label, cfg.mode.value, user_message)
        self.transcript.turns.append(turn)
        first_turn = not self.history
        user = {"role": "user", "content": self._masker.mask(user_message)}
        self.last_fix = None
        try:
            answer, self.last_fix = split_fix(await self._run_turn(state, user))
            turn.answer = answer
            return answer
        except HarnessError as exc:
            self._rollback(user, first_turn)
            self._audit_event("error", state, error=str(exc), error_type=type(exc).__name__)
            turn.error = str(exc)
            raise
        except Exception as exc:
            self._rollback(user, first_turn)
            turn.error = f"{type(exc).__name__}: {exc}"
            raise
        except BaseException:
            # Interrupted (Ctrl+C or Stop): keep the history consistent.
            self._rollback(user, first_turn)
            turn.interrupted = True
            raise
        finally:
            turn.ended = now()

    def _rollback(self, user: dict[str, Any], first_turn: bool) -> None:
        """Remove the current turn. Trimming may have moved it, so find it by identity."""
        if first_turn:
            self.history.clear()
            return
        for index, message in enumerate(self.history):
            if message is user:
                del self.history[index:]
                return

    async def _run_turn(self, state: ServerState, user: dict[str, Any]) -> str:
        # Steps 1-2: mask the message (done by the caller) and append it to the history.
        if not self.history:
            self.history.append(self._system_message(state))
        self.history.append(user)

        tools = self._tools(state)
        max_iterations = self._config.agent.max_tool_iterations
        iterations = 0
        while True:
            # Step 3: call the LLM with the history and the active server tools.
            self._fit_context(state, tools)
            started = time.monotonic()
            response = await self._llm.complete(self.history, tools)
            self.usage.add(response)
            self._audit_event(
                "llm_request",
                state,
                messages=len(self.history),
                tools=len(tools),
                tool_calls=len(response.tool_calls),
                duration_ms=_elapsed_ms(started),
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cost_usd=response.usage.cost_usd,
            )
            self.history.append(response.to_message())

            # Step 4: text only = final answer.
            if not response.tool_calls:
                return self._masker.unmask(response.text or "")

            # Step 5: run each tool call and append its result.
            for call in response.tool_calls:
                content = await self._run_tool(state, call)
                self.history.append({"role": "tool", "tool_call_id": call.id, "content": content})

            # Step 6: limit the number of tool rounds.
            iterations += 1
            if iterations >= max_iterations:
                message = (
                    f"Stopped: the maximum number of tool iterations ({max_iterations}) "
                    "was reached before a final answer."
                )
                self.history.append({"role": "assistant", "content": message})
                self._audit_event("error", state, error=message, error_type="MaxIterations")
                return message
            # Step 7: loop.

    def _fit_context(self, state: ServerState, tools: list[dict[str, Any]]) -> None:
        """Keep the history inside the token budget (SPEC §9.1).

        1. Remove the oldest complete turns. The system message and the current turn stay.
        2. Then replace the oldest tool results of the current turn with a short note.
        3. If the request is still too large, raise LLMError."""
        budget = self.context_budget
        before = self._llm.count_tokens(self.history, tools)
        if before <= budget:
            return
        tokens = before
        dropped_turns = 0
        removed_results = 0

        user_indexes = [i for i, m in enumerate(self.history) if m["role"] == "user"]
        while tokens > budget and len(user_indexes) > 1:
            end = user_indexes[1]
            del self.history[user_indexes[0] : end]
            dropped_turns += 1
            user_indexes = [i for i, m in enumerate(self.history) if m["role"] == "user"]
            tokens = self._llm.count_tokens(self.history, tools)

        for message in self.history:
            if tokens <= budget:
                break
            if message["role"] == "tool" and message["content"] != REMOVED_RESULT:
                message["content"] = REMOVED_RESULT
                removed_results += 1
                tokens = self._llm.count_tokens(self.history, tools)

        self._audit_event(
            "context_trim",
            state,
            tokens_before=before,
            tokens_after=tokens,
            budget=budget,
            dropped_turns=dropped_turns,
            removed_results=removed_results,
        )
        if tokens > budget:
            raise LLMError(
                f"the request needs about {tokens} tokens, more than the context budget "
                f"({budget}). Shorten the message or start a new conversation with /clear."
            )
        parts = []
        if dropped_turns:
            parts.append(f"{dropped_turns} oldest exchange(s) removed")
        if removed_results:
            parts.append(f"{removed_results} old tool result(s) removed")
        notice = f"Context limit reached: {', '.join(parts)}."
        if self.transcript.current is not None:
            self.transcript.current.notices.append(notice)
        if self.on_notice is not None:
            self.on_notice(notice)

    def _notify(
        self,
        tool: str,
        outcome: str,
        detail: str,
        arguments: dict[str, Any] | None,
        *,
        approved: bool = False,
        result: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        """Record the action for the report and show it to the user."""
        turn = self.transcript.current
        if turn is not None:
            turn.actions.append(
                Action(now(), tool, arguments, outcome, detail, approved, result, duration_ms)
            )
        if self.on_tool is not None:
            self.on_tool(tool, outcome, detail)

    async def _run_tool(self, state: ServerState, call: ToolCall) -> str:
        """Steps 5a-5g. Return the masked text sent back to the LLM."""
        cfg = state.config
        if call.arguments is None:
            self._audit_tool("tool_denied", state, call, {}, "deny", reason="invalid JSON")
            self._notify(call.name, "error", "invalid JSON arguments", None)
            return "Error: invalid arguments: the arguments must be a JSON object."

        # a. Unmask arguments.
        arguments: dict[str, Any] = self._masker.unmask_obj(call.arguments)

        tool = state.tool(call.name)
        if tool is None:
            self._audit_tool("tool_denied", state, call, arguments, "deny", reason="unknown tool")
            self._notify(call.name, "error", "unknown tool", arguments)
            return f"Error: tool {call.name} does not exist on server {cfg.label}."

        # b. Validate arguments against the tool schema.
        error = guards.validate_arguments(arguments, tool.input_schema)
        if error is not None:
            self._audit_tool("tool_denied", state, call, arguments, "deny", reason=error)
            self._notify(call.name, "error", error, arguments)
            return f"Error: {self._masker.mask(error)}"

        # c. Apply guards. Ask approval if needed.
        interactive = self._approve is not None
        profile = state.profile or CLASSIC
        decision = guards.decide(call.name, cfg.mode, interactive=interactive, profile=profile)
        audit_decision = "allow"
        if decision is Decision.DENY:
            if guards.decide(call.name, cfg.mode, profile=profile) is Decision.ASK:
                reason = "approval required but no interactive terminal"
                message = (
                    f"Tool {call.name} needs user approval on server {cfg.label}, "
                    "but no interactive terminal is available. The call was not made."
                )
            else:
                reason = f"{cfg.mode.value} mode"
                message = (
                    f"Tool {call.name} is not allowed in {cfg.mode.value} mode "
                    f"on server {cfg.label}."
                )
            self._audit_tool("tool_denied", state, call, arguments, "deny", reason=reason)
            self._notify(call.name, "denied", reason, arguments)
            return message
        if decision is Decision.ASK:
            assert self._approve is not None
            approved = await self._approve(cfg.label, cfg.mode.value, call.name, arguments)
            audit_decision = "approved" if approved else "rejected"
            self._audit_tool("approval", state, call, arguments, audit_decision)
            if not approved:
                self._notify(call.name, "rejected", "rejected by the user", arguments)
                return f"The user rejected the call to tool {call.name}. The call was not made."

        # d. Call the tool on the active server.
        started = time.monotonic()
        is_error, text = await self._mcp.call_tool(call.name, arguments)
        duration_ms = _elapsed_ms(started)

        # e. Truncate the result.
        limit = self._config.agent.max_tool_result_chars
        if len(text) > limit:
            omitted = len(text) - limit
            text = f"{text[:limit]}\n[truncated: {omitted} characters omitted]"
        if is_error:
            text = f"Error: {text}"

        # g. Write the audit record.
        self._audit_tool(
            "tool_call",
            state,
            call,
            arguments,
            audit_decision,
            result_status="error" if is_error else "ok",
            duration_ms=duration_ms,
        )
        self._notify(
            call.name,
            "error" if is_error else "ok",
            f"{duration_ms} ms",
            arguments,
            approved=audit_decision == "approved",
            result=text,
            duration_ms=duration_ms,
        )
        # f. Mask the result (appended to the history by the caller).
        return self._masker.mask(text)

    def _audit_event(self, event: Any, state: ServerState, **fields: Any) -> None:
        self._audit.write(
            event, server_id=state.config.id, server_mode=state.config.mode.value, **fields
        )

    def _audit_tool(
        self,
        event: Any,
        state: ServerState,
        call: ToolCall,
        arguments: dict[str, Any],
        decision: str,
        **fields: Any,
    ) -> None:
        if self._audit.store_unmasked:
            logged: Any = arguments
        else:
            logged = json.loads(self._masker.mask(json.dumps(arguments, ensure_ascii=False)))
        self._audit_event(
            event, state, tool=call.name, arguments=logged, decision=decision, **fields
        )


@dataclass
class Session:
    """All components of one harness session."""

    config: HarnessConfig
    llm: LLMClient
    mcp: MCPManager
    audit: AuditLog
    agent: Agent
    forced_model: bool
    """True if the model does not declare function calling and --force was used."""

    @classmethod
    async def open(
        cls, config: HarnessConfig, *, approve: ApprovalCallback | None, force: bool = False
    ) -> Session:
        """Check the environment and the model, then connect to all servers.

        Raise ConfigError or LLMIncompatibleError before any connection."""
        check_env_vars(config)
        llm = LLMClient(config.llm)
        forced = llm.check_function_calling(force=force)
        mcp = MCPManager(config)
        audit = AuditLog(config.audit, model=llm.model)
        agent = Agent(config, llm, mcp, Masker.from_config(config.masking), audit, approve)
        audit.write("session_start", forced_model=forced)
        await mcp.connect_all()
        return cls(config, llm, mcp, audit, agent, forced)

    def report(self, messages: Messages, *, masked: bool = False) -> str:
        """Markdown report of the session (SPEC §9.3)."""
        masker = Masker.from_config(self.config.masking) if masked else None
        return render_report(
            self.agent.transcript,
            messages,
            model=self.llm.model,
            usage_line=self.agent.usage.text(messages, label=False),
            masker=masker,
        )

    def export_report(self, path: Path, messages: Messages, *, masked: bool = False) -> Path:
        """Write the report to a file and audit it. Return the absolute path."""
        written = write_report(path, self.report(messages, masked=masked))
        self.audit.write("report_export", file=str(written), masked=masked)
        return written

    async def close(self) -> None:
        self.audit.write("session_end")
        await self.mcp.close()


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)

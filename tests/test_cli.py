from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from harness_for_vtom import cli
from harness_for_vtom.llm import LLMClient, LLMResponse, ToolCall

FAKE_SERVER = str(Path(__file__).parent / "fixtures" / "fake_vtom_server.py")
runner = CliRunner()


class Script:
    """Replace LLMClient.complete with prepared responses."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *responses: LLMResponse) -> None:
        self.responses = list(responses)
        self.requests: list[list[dict[str, Any]]] = []

        async def complete(
            _self: LLMClient, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
        ) -> LLMResponse:
            self.requests.append(json.loads(json.dumps(messages)))
            return self.responses.pop(0)

        monkeypatch.setattr(LLMClient, "complete", complete)
        monkeypatch.setattr(LLMClient, "check_function_calling", lambda _self, force=False: False)


def _write_config(tmp_path: Path, mode: str = "read_only", **extra: Any) -> Path:
    data: dict[str, Any] = {
        "llm": {"model": "test/scripted"},
        "mcp_servers": [
            {
                "id": "vtom_test",
                "label": "VTOM Test",
                "transport": "stdio",
                "command": [sys.executable, FAKE_SERVER],
                "mode": mode,
            },
            {
                "id": "vtom_down",
                "label": "VTOM Down",
                "transport": "stdio",
                "command": ["/nonexistent/vtom-mcp"],
            },
        ],
        "audit": {"path": str(tmp_path / "audit.jsonl")},
        **extra,
    }
    path = tmp_path / "hfv.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _call(name: str, arguments: dict[str, Any]) -> ToolCall:
    return ToolCall(id="c1", name=name, arguments=arguments, raw_arguments=json.dumps(arguments))


def _events(tmp_path: Path) -> list[str]:
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["event"] for line in lines]


def test_ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(
        monkeypatch,
        LLMResponse(text=None, tool_calls=[_call("list_jobs", {"environment": "PROD"})]),
        LLMResponse(text="BACKUP_DB is in error on <HOST_1>."),
    )
    cfg = _write_config(tmp_path)
    result = runner.invoke(cli.app, ["ask", "What failed?", "-c", str(cfg), "-s", "vtom_test"])
    assert result.exit_code == 0, result.output
    assert "BACKUP_DB is in error on srv-db01.example.com." in result.stdout
    assert "srv-db01" not in json.dumps(script.requests)
    events = _events(tmp_path)
    assert events[0] == "session_start"
    assert "tool_call" in events
    assert events[-1] == "session_end"


def test_ask_uses_default_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch, LLMResponse(text="ok"))
    cfg = _write_config(tmp_path, default_server="vtom_test")
    result = runner.invoke(cli.app, ["ask", "hi", "-c", str(cfg)])
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "ok"


def test_ask_without_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch)
    result = runner.invoke(cli.app, ["ask", "hi", "-c", str(_write_config(tmp_path))])
    assert result.exit_code == 2


def test_ask_offline_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch)
    cfg = _write_config(tmp_path)
    result = runner.invoke(cli.app, ["ask", "hi", "-c", str(cfg), "-s", "vtom_down"])
    assert result.exit_code == 4


def test_ask_denies_approval_without_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = {"environment": "PROD", "application": "NIGHTLY", "job": "BACKUP_DB"}
    script = Script(
        monkeypatch,
        LLMResponse(text=None, tool_calls=[_call("hold_job", job)]),
        LLMResponse(text="Not done."),
    )
    cfg = _write_config(tmp_path, mode="supervised")
    result = runner.invoke(cli.app, ["ask", "hold", "-c", str(cfg), "-s", "vtom_test"])
    assert result.exit_code == 0, result.output
    tool_message = next(m for m in script.requests[1] if m["role"] == "tool")
    assert "no interactive terminal" in tool_message["content"]


def test_ask_missing_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch)
    monkeypatch.delenv("HFV_TEST_MISSING", raising=False)
    cfg = _write_config(tmp_path, llm={"model": "x/y", "api_key_env": "HFV_TEST_MISSING"})
    result = runner.invoke(cli.app, ["ask", "hi", "-c", str(cfg), "-s", "vtom_test"])
    assert result.exit_code == 2
    assert "HFV_TEST_MISSING" in result.output


def test_chat_with_piped_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch, LLMResponse(text="First answer"), LLMResponse(text="Second answer"))
    cfg = _write_config(tmp_path, default_server="vtom_test")
    commands = "\n".join(
        [
            "/help",
            "/servers",
            "question one",
            "/usage",
            f"/export --masked {tmp_path / 'chat-report.md'}",
            "/export --bad",
            "/clear",
            "/use vtom_down",
            "/nope",
            "question two",
        ]
    )
    result = runner.invoke(cli.app, ["chat", "-c", str(cfg), "--no-color"], input=commands + "\n")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Active server: VTOM Test (read_only)" in out
    assert "/use <id>" in out
    assert "First answer" in out
    assert "Second answer" in out
    assert "Conversation cleared." in out
    assert "vtom_down is offline" in out
    assert "Unknown command: /nope" in out
    assert "LLM usage: 1 request(s)" in out
    assert "budget" in out
    assert "LLM usage: 2 request(s)" in out  # summary at the end
    assert "Report written:" in out
    assert "Usage: /export" in out
    report = (tmp_path / "chat-report.md").read_text(encoding="utf-8")
    assert "> question one" in report and "First answer" in report
    assert "report_export" in _events(tmp_path)


def test_ask_writes_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(
        monkeypatch,
        LLMResponse(text=None, tool_calls=[_call("list_jobs", {"environment": "PROD"})]),
        LLMResponse(text="BACKUP_DB is in error on <HOST_1>."),
    )
    cfg = _write_config(tmp_path, default_server="vtom_test")
    out = tmp_path / "ask.md"
    result = runner.invoke(cli.app, ["ask", "What failed?", "-c", str(cfg), "--report", str(out)])
    assert result.exit_code == 0, result.output
    report = out.read_text(encoding="utf-8")
    assert "`list_jobs`" in report
    assert "BACKUP_DB is in error on srv-db01.example.com." in report


def test_chat_asks_for_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch, LLMResponse(text="Hello"))
    cfg = _write_config(tmp_path)
    result = runner.invoke(
        cli.app, ["chat", "-c", str(cfg), "--no-color"], input="wrong\nvtom_test\nhi\n/exit\n"
    )
    assert result.exit_code == 0, result.output
    assert "unknown or disabled server: wrong" in result.output
    assert "Hello" in result.output


def test_servers_and_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch)
    cfg = _write_config(tmp_path)
    result = runner.invoke(cli.app, ["servers", "-c", str(cfg), "--no-color"])
    assert result.exit_code == 0, result.output
    assert "online" in result.output
    assert "offline" in result.output
    result = runner.invoke(cli.app, ["check", "-c", str(cfg), "--no-color"])
    assert result.exit_code == 0, result.output


def test_tools_lists_rejected_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch)
    monkeypatch.setenv("FAKE_VTOM_DROP", "get_job_log")
    cfg = _write_config(tmp_path)
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    data["mcp_servers"][0]["env_passthrough"] = ["FAKE_VTOM_DROP"]
    cfg.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = runner.invoke(cli.app, ["tools", "vtom_test", "-c", str(cfg), "--no-color"])
    assert result.exit_code == 0, result.output
    assert "rejected" in result.output
    assert "hold_job" in result.output
    assert "missing get_job_log" in result.output


def test_chat_in_french(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Script(monkeypatch, LLMResponse(text="Bonjour"))
    cfg = _write_config(tmp_path, default_server="vtom_test", ui={"language": "fr"})
    result = runner.invoke(
        cli.app, ["chat", "-c", str(cfg), "--no-color"], input="/help\nsalut\n/clear\n/exit\n"
    )
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Serveur actif : VTOM Test (read_only)" in out
    assert "Serveurs MCP VTOM" in out
    assert "hors" in out  # "hors ligne", wrapped in the 80-column table
    assert "Termine la session" in out
    assert "Conversation effacée." in out
    assert "Usage LLM : 1 requête(s)" in out


def test_diagnose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(monkeypatch, LLMResponse(text="**Probable cause**: disk full."))
    cfg = _write_config(tmp_path)
    args = ["diagnose", "BACKUP_DB", "--env", "PROD", "--app", "NIGHTLY", "-c", str(cfg)]
    result = runner.invoke(cli.app, [*args, "-s", "vtom_test"])
    assert result.exit_code == 0, result.output
    assert "disk full" in result.stdout
    question = script.requests[0][-1]["content"]
    assert "Diagnose the VTOM job BACKUP_DB of application NIGHTLY in environment PROD" in question


def test_web_options_default_is_local() -> None:
    options = cli.web_options("127.0.0.1", [], {})
    assert options.host == "127.0.0.1"
    assert options.extra_hosts == ()
    assert options.token is None
    assert options.require_token
    assert options.url_host == "127.0.0.1"


def test_web_options_without_token() -> None:
    env = {"HFV_WEB_ALLOWED_HOSTS": "lxc-ia", "HFV_WEB_NO_TOKEN": "1"}
    assert not cli.web_options("0.0.0.0", [], env).require_token
    assert not cli.web_options("0.0.0.0", ["lxc-ia"], {}, no_token=True).require_token
    off = {"HFV_WEB_ALLOWED_HOSTS": "lxc-ia", "HFV_WEB_NO_TOKEN": "0"}
    assert cli.web_options("0.0.0.0", [], off).require_token


def test_web_options_service_mode() -> None:
    env = {"HFV_WEB_ALLOWED_HOSTS": "192.168.1.103, LXC-IA,", "HFV_WEB_TOKEN": "x" * 20}
    options = cli.web_options("0.0.0.0", ["vtom-ia.local"], env)
    assert options.host == "0.0.0.0"
    assert options.extra_hosts == ("vtom-ia.local", "192.168.1.103", "lxc-ia")
    assert options.token == "x" * 20
    assert options.url_host == "vtom-ia.local"
    # A specific listen address is allowed as a host name too.
    assert cli.web_options("10.0.0.5", [], {}).extra_hosts == ("10.0.0.5",)


def test_web_options_refuses_bad_values() -> None:
    from harness_for_vtom.errors import ConfigError

    with pytest.raises(ConfigError, match="allowed-host"):
        cli.web_options("0.0.0.0", [], {})
    with pytest.raises(ConfigError, match="HFV_WEB_TOKEN"):
        cli.web_options("127.0.0.1", [], {"HFV_WEB_TOKEN": "short"})

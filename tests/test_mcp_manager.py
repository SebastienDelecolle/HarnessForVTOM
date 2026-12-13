from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from harness_for_vtom.config import parse_config
from harness_for_vtom.errors import NoServerError
from harness_for_vtom.mcp_manager import MCPManager, ServerStatus

FAKE_SERVER = str(Path(__file__).parent / "fixtures" / "fake_vtom_server.py")


def _server(server_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": server_id,
        "label": server_id.upper(),
        "transport": "stdio",
        "command": [sys.executable, FAKE_SERVER],
        "mode": "read_only",
        **extra,
    }


def _manager(*servers: dict[str, Any]) -> MCPManager:
    config = parse_config({"llm": {"model": "openai/gpt-test"}, "mcp_servers": list(servers)})
    return MCPManager(config, connect_timeout_s=20, retry_interval_s=None)


async def test_connect_call_and_close() -> None:
    mcp = _manager(_server("vtom_test"))
    try:
        await mcp.connect_all()
        state = mcp.servers["vtom_test"]
        assert state.status is ServerStatus.ONLINE, state.reason
        assert state.contract_version == "1.0"
        assert state.vtom_version == "7.3"
        assert {"list_jobs", "get_job_log", "hold_job"} <= {t.name for t in state.tools}

        mcp.use("vtom_test")
        is_error, text = await mcp.call_tool(
            "get_job_log", {"environment": "P", "application": "A", "job": "J"}
        )
        assert not is_error
        assert "connection refused" in text

        is_error, text = await mcp.call_tool("fail", {})
        assert is_error
        assert "boom" in text
    finally:
        await mcp.close()
    assert mcp.servers["vtom_test"].status is ServerStatus.OFFLINE


async def test_failures_do_not_block_other_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp = _manager(
        _server("good"),
        _server("missing_cmd", command=["/nonexistent/vtom-mcp"]),
        # Only this process receives the variable (env_passthrough).
        _server("bad_contract", env_passthrough=["FAKE_VTOM_CONTRACT"]),
    )
    monkeypatch.setenv("FAKE_VTOM_CONTRACT", "other")
    try:
        await mcp.connect_all()
        assert mcp.servers["good"].status is ServerStatus.ONLINE
        assert mcp.servers["missing_cmd"].status is ServerStatus.OFFLINE
        assert mcp.servers["missing_cmd"].reason
        bad = mcp.servers["bad_contract"]
        assert bad.status is ServerStatus.REJECTED
        assert "vtom-mcp" in (bad.reason or "")
        assert bad.tools == []
        with pytest.raises(NoServerError):
            mcp.use("bad_contract")
        with pytest.raises(NoServerError):
            mcp.use("missing_cmd")
    finally:
        await mcp.close()


async def test_missing_required_tool_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_VTOM_DROP", "get_job_log")
    mcp = _manager(_server("vtom_test", env_passthrough=["FAKE_VTOM_DROP"]))
    try:
        await mcp.connect_all()
        state = mcp.servers["vtom_test"]
        assert state.status is ServerStatus.REJECTED
        assert "get_job_log" in (state.reason or "")
    finally:
        await mcp.close()


async def test_reconnect_after_close() -> None:
    mcp = _manager(_server("vtom_test"))
    try:
        await mcp.connect_all()
        await mcp.connect("vtom_test")
        assert mcp.servers["vtom_test"].status is ServerStatus.ONLINE
    finally:
        await mcp.close()


def test_no_active_server() -> None:
    mcp = _manager(_server("vtom_test"))
    with pytest.raises(NoServerError):
        _ = mcp.active


@pytest.fixture
def http_server() -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, FAKE_SERVER, "--http", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


async def test_http_transport(http_server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_VTOM_AUTH", "Bearer test")
    server = {
        "id": "vtom_http",
        "label": "HTTP",
        "transport": "http",
        "url": http_server,
        "headers_env": {"Authorization": "TEST_VTOM_AUTH"},
    }
    mcp = _manager(server)
    try:
        for _ in range(50):  # wait for the server process to listen
            await mcp.connect("vtom_http")
            if mcp.servers["vtom_http"].status is ServerStatus.ONLINE:
                break
            await asyncio.sleep(0.2)
        state = mcp.servers["vtom_http"]
        assert state.status is ServerStatus.ONLINE, state.reason
        mcp.use("vtom_http")
        is_error, text = await mcp.call_tool("list_environments", {})
        assert not is_error
        assert "PROD" in text
    finally:
        await mcp.close()


def test_authorization_header_gets_bearer() -> None:
    from harness_for_vtom.mcp_manager import header_value

    assert header_value("Authorization", "abc123") == "Bearer abc123"
    assert header_value("authorization", " abc123\n") == "Bearer abc123"
    assert header_value("Authorization", "Bearer abc123") == "Bearer abc123"
    assert header_value("Authorization", "Basic dXNlcjpwdw==") == "Basic dXNlcjpwdw=="
    assert header_value("X-API-KEY", "abc123") == "abc123"

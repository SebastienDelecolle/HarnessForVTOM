"""Job search and job log: value tokens, result shapes, web endpoints, generation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_dashboard import DashMCP
from test_dashboard import _state as _dash_state
from test_settings import _code_mode_config, _state
from test_web import _client

from harness_for_vtom.config import JobQuery
from harness_for_vtom.dashboard import WidgetError
from harness_for_vtom.job_search import (
    MAX_LOG_CHARS,
    fill,
    log_text,
    run_history,
    run_log,
    run_search,
    shape_log,
)


def test_fill() -> None:
    values = {"query": 'BA"CK', "env": "PROD"}
    out = fill({"code": "f($QUERY, $ENV, $APP)", "name": "$QUERY*", "n": 3}, values)
    assert out == {"code": 'f("BA\\"CK", "PROD", "")', "name": 'BA"CK*', "n": 3}
    assert fill({"code": "const x = $QUERYX;"}, values)["code"] == "const x = $QUERYX;"


def test_log_shapes() -> None:
    assert log_text({"lines": ["a", "b"]}) == "a\nb"
    assert log_text("x") == "x" and log_text(None) == ""
    assert shape_log("plain text log", None) == "plain text log"
    assert shape_log(json.dumps({"result": {"text": "t"}}), "result") == "t"
    long = shape_log(json.dumps("x" * (MAX_LOG_CHARS + 10)), None)
    assert long.startswith("…\n") and len(long) == MAX_LOG_CHARS + 2
    with pytest.raises(WidgetError, match="empty"):
        shape_log('""', None)


async def test_run_queries(tmp_path: Path) -> None:
    state = _dash_state(tmp_path)
    mcp: Any = state.session.mcp
    mcp.answers = {
        **DashMCP.answers,
        'search("BACK")': json.dumps([{"env": "PROD", "app": "A", "job": "BACKUP"}]),
        'log("PROD", "A", "BACKUP")': json.dumps({"log": "ok\nERROR boom"}),
    }
    search = JobQuery(arguments={"code": "search($QUERY)"})
    result = await run_search(mcp, "vtom_prod", search, "BACK")
    assert result.ok and result.data["rows"][0]["job"] == "BACKUP"
    assert result.data["columns"] == ["env", "app", "job", "status", "last"]
    assert (await run_search(mcp, "vtom_prod", JobQuery(), "x")).error == "the search code is empty"
    log = JobQuery(arguments={"code": "log($ENV, $APP, $JOB)"})
    out = await run_log(mcp, "vtom_prod", log, {"env": "PROD", "app": "A", "job": "BACKUP"})
    assert out["ok"] and out["text"] == "ok\nERROR boom"
    history = JobQuery(arguments={"code": "runs($JOB)"})
    mcp.answers['runs("BACKUP")'] = json.dumps([{"start": "02:00", "duration": 61, "status": "OK"}])
    runs = await run_history(mcp, "vtom_prod", history, {"job": "BACKUP"})
    assert runs.ok and runs.data["rows"][0]["duration"] == "61"
    assert runs.data["columns"] == ["start", "end", "duration", "status", "exit"]
    empty = await run_history(mcp, "vtom_prod", None, {"job": "BACKUP"})
    assert empty.error == "the history code is empty"
    out = await run_log(mcp, "vtom_prod", log, {"job": "NOPE"})
    assert not out["ok"] and out["error"] == "unknown query"


async def test_web_job_endpoints(tmp_path: Path) -> None:
    state = _dash_state(tmp_path)
    mcp: Any = state.session.mcp
    async with _client(state) as client:
        r = await client.post("/api/jobs/search", json={"query": "B"})
        assert r.status_code == 404
        st = mcp.servers["vtom_prod"]
        st.config = st.config.model_copy(
            update={
                "job_search": JobQuery(arguments={"code": "errors"}),
                "job_log": JobQuery(arguments={"code": "log"}),
                "job_history": JobQuery(arguments={"code": "runs"}),
            }
        )
        mcp.answers = {**DashMCP.answers, "log": '"the log"', "runs": '[{"start": "1"}]'}
        await state.refresh_dashboard()
        assert state.dashboard_event()["job_search"] == {
            "search": True,
            "log": True,
            "history": True,
        }
        r = await client.post("/api/jobs/history", json={"job": "BACKUP_DB"})
        assert r.json()["data"]["rows"][0]["start"] == "1"
        assert (await client.post("/api/jobs/history", json={})).status_code == 400
        r = await client.post("/api/jobs/search", json={"query": "B"})
        assert r.json()["data"]["rows"][0]["job"] == "BACKUP_DB"
        r = await client.post("/api/jobs/log", json={"env": "PROD"})
        assert r.status_code == 400
        r = await client.post("/api/jobs/log", json={"job": "BACKUP_DB"})
        assert r.json()["text"] == "the log"


async def test_job_build_and_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_agent import ScriptedLLM

    from harness_for_vtom import web
    from harness_for_vtom.llm import LLMResponse

    llm = ScriptedLLM(
        LLMResponse(text="```js\nreturn await vtom.searchJobs($QUERY);\n```"),
        LLMResponse(text="```js\nreturn await vtom.jobLog($ENV, $APP, $JOB);\n```"),
        LLMResponse(text="```js\nreturn await vtom.jobHistory($ENV, $APP, $JOB);\n```"),
    )
    monkeypatch.setattr(web, "LLMClient", lambda config: llm)
    state = _state(tmp_path, "read_only")
    config = _code_mode_config(tmp_path)
    async with _client(state) as client:
        r = await client.post(
            "/api/jobs/build", json={"config": config, "server_id": "cm", "query": "B"}
        )
        search = r.json()
        assert search["ok"] and search["code"] == "return await vtom.searchJobs($QUERY);"
        assert "$QUERY" in llm.requests[0][1]["content"]
        config["mcp_servers"][0]["job_search"] = {"arguments": {"code": search["code"]}}
        r = await client.post(
            "/api/jobs/build", json={"config": config, "server_id": "cm", "part": "log"}
        )
        log = r.json()
        assert log["ok"] and "disk full" in log["preview"]["data"]
        config["mcp_servers"][0]["job_log"] = {"arguments": {"code": log["code"]}}
        r = await client.post(
            "/api/jobs/test", json={"config": config, "server_id": "cm", "part": "log"}
        )
        tested = r.json()
        assert tested["ok"] and tested["job"]["job"] == "BACKUP_DB"
        assert '"PROD", "NIGHTLY", "BACKUP_DB"' in tested["text"]  # the values, as literals
        r = await client.post("/api/jobs/test", json={"config": config, "server_id": "cm"})
        assert r.json()["data"]["total"] == 1
        r = await client.post(
            "/api/jobs/build", json={"config": config, "server_id": "cm", "part": "history"}
        )
        history = r.json()
        assert history["ok"] and history["preview"]["data"]["total"] == 2
        config["mcp_servers"][0]["job_history"] = {"arguments": {"code": history["code"]}}
        r = await client.post(
            "/api/jobs/test", json={"config": config, "server_id": "cm", "part": "history"}
        )
        assert r.json()["ok"] and r.json()["job"]["job"] == "BACKUP_DB"
    records = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [r["widget"] for r in records if r["event"] == "widget_build"] == [
        "job_search",
        "job_log",
        "job_history",
    ]

"""Web settings page: configuration file, keyring secrets, setup mode and reload."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from keyring.backend import KeyringBackend
from test_agent import FAKE_SERVER, _config
from test_web import _client, _state

from harness_for_vtom import secret_store
from harness_for_vtom.config import dump_config, load_yaml, parse_config, write_config
from harness_for_vtom.i18n import Messages
from harness_for_vtom.web import WebState

SECRET = "s3cr3t-value-never-shown"


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        from keyring.errors import PasswordDeleteError

        if self.store.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


@pytest.fixture
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    monkeypatch.delenv("HFV_TEST_KEY", raising=False)
    try:
        yield backend
    finally:
        keyring.set_keyring(previous)
        os.environ.pop("HFV_TEST_KEY", None)


def test_dump_config_round_trip(tmp_path: Path) -> None:
    config = _config(tmp_path)
    text = dump_config(config)
    assert parse_config(load_yaml(text)) == config
    assert "temperature" not in text  # default values are left out


def test_write_config_keeps_backup(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.yaml"
    write_config(path, "first: 1\n")
    write_config(path, "second: 2\n")
    assert path.read_text(encoding="utf-8") == "second: 2\n"
    assert (tmp_path / "sub" / "config.yaml.bak").read_text(encoding="utf-8") == "first: 1\n"


def test_secret_store(memory_keyring: MemoryKeyring) -> None:
    assert secret_store.available()
    assert secret_store.source("HFV_TEST_KEY") is None
    secret_store.set_secret("HFV_TEST_KEY", SECRET)
    assert memory_keyring.store[(secret_store.SERVICE, "HFV_TEST_KEY")] == SECRET
    assert secret_store.source("HFV_TEST_KEY") == "keyring"
    assert os.environ["HFV_TEST_KEY"] == SECRET
    os.environ.pop("HFV_TEST_KEY")
    secret_store.load_into_environ(["HFV_TEST_KEY"])
    assert os.environ["HFV_TEST_KEY"] == SECRET
    secret_store.set_secret("HFV_TEST_KEY", "")
    assert secret_store.source("HFV_TEST_KEY") is None
    assert "HFV_TEST_KEY" not in os.environ


def _with_file(state: WebState, tmp_path: Path) -> Path:
    assert state.session is not None
    path = tmp_path / "config.yaml"
    write_config(path, "# my comment\n" + dump_config(state.session.config))
    state.config_path = path
    return path


async def test_settings_get_hides_values(tmp_path: Path, memory_keyring: MemoryKeyring) -> None:
    state = _state(tmp_path, "read_only")
    _with_file(state, tmp_path)
    secret_store.set_secret("HFV_TEST_KEY", SECRET)
    async with _client(state) as client:
        r = await client.get("/api/settings")
        assert r.status_code == 200
        data = r.json()
        assert data["exists"] and "# my comment" in data["yaml"]
        assert data["config"]["mcp_servers"][0]["id"] == "vtom_prod"
        assert data["template"]["llm"]["api_key_env"] == "HFV_LLM_API_KEY"
        assert data["keyring"] is True
        assert "deepseek/deepseek-chat" in data["models"]
        r = await client.post("/api/secrets", json={"names": ["HFV_TEST_KEY", "HFV_NONE"]})
        assert r.json()["secrets"] == {"HFV_TEST_KEY": "keyring", "HFV_NONE": None}
        assert SECRET not in r.text
        r = await client.get("/api/settings", headers={"X-HFV-Token": "wrong"})
        assert r.status_code == 403


async def test_secret_endpoint(tmp_path: Path, memory_keyring: MemoryKeyring) -> None:
    state = _state(tmp_path, "read_only")
    async with _client(state) as client:
        r = await client.post("/api/secret", json={"name": "BAD NAME", "value": "x"})
        assert r.status_code == 400
        r = await client.post("/api/secret", json={"name": "HFV_TEST_KEY", "value": SECRET})
        assert r.json() == {"ok": True, "source": "keyring"}
        assert SECRET not in r.text
    assert memory_keyring.store[(secret_store.SERVICE, "HFV_TEST_KEY")] == SECRET


async def test_settings_save_invalid_keeps_file(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only")
    path = _with_file(state, tmp_path)
    before = path.read_text(encoding="utf-8")
    async with _client(state) as client:
        r = await client.post("/api/settings", json={"yaml": "llm: {model: x}\nmcp_servers: 3\n"})
        assert r.status_code == 400 and r.json()["error"]
        r = await client.post("/api/settings", json={"config": {"llm": {}}})
        assert r.status_code == 400
    assert path.read_text(encoding="utf-8") == before


async def test_settings_save_reloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _state(tmp_path, "read_only")
    path = _with_file(state, tmp_path)
    opened: list[Any] = []

    async def fake_open(config: Any, server: str | None = None) -> None:
        opened.append(config)
        state.setup_error = "LLM unreachable"

    monkeypatch.setattr(state, "open_session", fake_open)
    seen: list[str] = []

    def publish(event: dict[str, Any], *, keep: bool = True) -> None:
        seen.append(event["type"])

    monkeypatch.setattr(state, "publish", publish)
    assert state.session is not None
    data = state.session.config.model_dump(mode="json")
    data["llm"]["model"] = "deepseek/deepseek-chat"
    data["ui"]["language"] = "fr"
    async with _client(state) as client:
        r = await client.post("/api/settings", json={"config": data})
    assert r.json() == {"ok": True, "error": "LLM unreachable"}
    assert state.session is None
    assert opened[0].llm.model == "deepseek/deepseek-chat"
    assert "reload" in seen
    assert "deepseek/deepseek-chat" in path.read_text(encoding="utf-8")
    assert "# my comment" in path.with_suffix(".yaml.bak").read_text(encoding="utf-8")


async def test_setup_mode(tmp_path: Path) -> None:
    state = WebState(
        session=None,
        messages=Messages("en"),
        config_path=tmp_path / "new.yaml",
        setup_error="no configuration",
    )
    snapshot = state.snapshot()
    assert snapshot["setup_error"] == "no configuration" and snapshot["servers"] == []
    async with _client(state) as client:
        r = await client.post("/api/ask", json={"text": "hello"})
        assert r.status_code == 409
        r = await client.post("/api/command", json={"name": "clear"})
        assert r.status_code == 409
        r = await client.get("/api/settings")
        data = r.json()
        assert data["exists"] is False and data["config"] is None
        assert data["template"]["mcp_servers"] == []
        r = await client.get("/")
        assert r.status_code == 200 and "set-tabs" in r.text


async def test_test_llm_missing_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HFV_ABSENT_KEY", raising=False)
    monkeypatch.setattr(secret_store, "get", lambda name: None)
    state = _state(tmp_path, "read_only")
    async with _client(state) as client:
        r = await client.post(
            "/api/test/llm", json={"llm": {"model": "x/y", "api_key_env": "HFV_ABSENT_KEY"}}
        )
        assert r.json() == {"ok": False, "error": "missing secret: HFV_ABSENT_KEY"}
        r = await client.post("/api/test/llm", json={"llm": {"temperature": 9}})
        assert r.json()["ok"] is False


async def test_test_server(tmp_path: Path) -> None:
    import sys

    state = _state(tmp_path, "read_only")
    server = {
        "id": "probe",
        "label": "Probe",
        "transport": "stdio",
        "command": [sys.executable, FAKE_SERVER],
    }
    async with _client(state) as client:
        r = await client.post("/api/test/server", json={"server": server})
        data = r.json()
        assert data["ok"] is True and data["tools"] > 0
        r = await client.post("/api/test/server", json={"server": {"id": "x"}})
        assert r.json()["ok"] is False


def _code_mode_config(tmp_path: Path) -> dict[str, Any]:
    import sys

    fixture = str(Path(FAKE_SERVER).with_name("fake_code_mode_server.py"))
    return {
        "llm": {"model": "test/scripted"},
        "mcp_servers": [
            {
                "id": "cm",
                "label": "Code",
                "transport": "stdio",
                "command": [sys.executable, fixture],
            },
        ],
        "audit": {"path": str(tmp_path / "audit.jsonl")},
    }


COUNTERS = {"id": "job_status", "title": "Jobs", "kind": "counters", "tool": "vtom_execute"}


async def test_widget_test_endpoint(tmp_path: Path) -> None:
    state = _state(tmp_path, "read_only")
    config = _code_mode_config(tmp_path)
    widget = {**COUNTERS, "arguments": {"code": "return jobs;"}}
    async with _client(state) as client:
        r = await client.post(
            "/api/widget/test", json={"config": config, "server_id": "cm", "widget": widget}
        )
        data = r.json()  # the fake returns {"BACKUP_DB": "ERROR"}: not a number
        assert data["ok"] is False and data["kind"] == "counters" and "BACKUP_DB" in data["error"]
        r = await client.post(
            "/api/widget/test", json={"config": config, "server_id": "nope", "widget": widget}
        )
        assert r.json() == {"ok": False, "error": "unknown server: nope"}


async def test_widget_build_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from test_agent import ScriptedLLM

    from harness_for_vtom import web
    from harness_for_vtom.llm import LLMResponse

    llm = ScriptedLLM(*[LLMResponse(text="```js\nreturn await vtom.listJobs();\n```")] * 3)
    monkeypatch.setattr(web, "LLMClient", lambda config: llm)
    state = _state(tmp_path, "read_only")
    config = _code_mode_config(tmp_path)
    widget = {**COUNTERS, "arguments": {"code": ""}}
    async with _client(state) as client:
        r = await client.post(
            "/api/widget/build", json={"config": config, "server_id": "cm", "widget": widget}
        )
        data = r.json()
        r = await client.get("/api/settings")
        presets = r.json()["presets"]
    assert data["code"] == "return await vtom.listJobs();"
    assert data["ok"] is False and data["attempts"] == 3 and "BACKUP_DB" in data["error"]
    assert [p["id"] for p in presets][:2] == ["engines", "agents"]
    assert presets[0]["title"] == "Moteurs démarrés"
    detail = presets[0]["detail"]
    assert detail["ask"] == "Depuis quand le moteur de l'environnement {env} est-il allumé ?"
    assert detail["ask_bad"] == (
        "Pourquoi le moteur de l'environnement {env} est-il en état {status} ?"
    )
    assert presets[1]["detail"]["ask_bad"] == "Pourquoi l'agent {agent} est-il en état {status} ?"
    assert [p["detail"]["on_off"] for p in presets[:2]] == [True, True]
    assert presets[2]["id"] == "jobs_error" and presets[2]["detail"] is None
    assert presets[3]["id"] == "dates_late" and presets[3]["title"] == "Dates en retard"
    assert presets[3]["ask"] == (
        "Pourquoi la date {date} est-elle en retard ({value} au lieu de {expected}) ?"
    )
    assert "{job}" in presets[2]["ask"]
    assert presets[4]["id"] == "api_tokens"
    assert presets[4]["title"] == "Validité des jetons API"
    assert "{token}" in presets[4]["ask"] and "{expires}" in presets[4]["ask"]
    records = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    build = [r for r in records if r["event"] == "widget_build"]
    assert build and build[0]["widget"] == "job_status" and build[0]["server_id"] == "cm"


def test_secret_file_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "state" / "secrets.env"
    monkeypatch.setenv(secret_store.FILE_ENV, str(path))
    monkeypatch.delenv("HFV_TEST_KEY", raising=False)
    assert secret_store.backend() == "file" and secret_store.available()
    assert secret_store.source("HFV_TEST_KEY") is None
    secret_store.set_secret("HFV_TEST_KEY", SECRET + "=x")
    secret_store.set_secret("HFV_OTHER", "other")
    if os.name != "nt":  # Windows has no Unix file modes
        assert path.stat().st_mode & 0o777 == 0o600
    assert f"HFV_TEST_KEY={SECRET}=x" in path.read_text(encoding="utf-8")
    assert secret_store.get("HFV_TEST_KEY") == SECRET + "=x"
    assert secret_store.source("HFV_TEST_KEY") == "file"
    assert os.environ["HFV_TEST_KEY"] == SECRET + "=x"
    os.environ.pop("HFV_TEST_KEY")
    secret_store.load_into_environ(["HFV_TEST_KEY"])
    assert os.environ["HFV_TEST_KEY"] == SECRET + "=x"
    secret_store.set_secret("HFV_TEST_KEY", "")
    assert secret_store.source("HFV_TEST_KEY") is None
    assert secret_store.get("HFV_OTHER") == "other"
    with pytest.raises(RuntimeError):
        secret_store.set_secret("HFV_TEST_KEY", "two\nlines")
    os.environ.pop("HFV_OTHER", None)


async def test_secret_endpoint_file_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(secret_store.FILE_ENV, str(tmp_path / "secrets.env"))
    monkeypatch.delenv("HFV_TEST_KEY", raising=False)
    state = _state(tmp_path, "read_only")
    _with_file(state, tmp_path)
    async with _client(state) as client:
        data = (await client.get("/api/settings")).json()
        assert data["keyring"] is True and data["secret_backend"] == "file"
        r = await client.post("/api/secret", json={"name": "HFV_TEST_KEY", "value": SECRET})
        assert r.json() == {"ok": True, "source": "file"}
        assert SECRET not in r.text
    os.environ.pop("HFV_TEST_KEY", None)

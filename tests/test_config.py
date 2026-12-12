from pathlib import Path
from typing import Any

import pytest
import yaml

from harness_for_vtom.config import Mode, check_env_vars, load_config, parse_config
from harness_for_vtom.errors import ConfigError

EXAMPLE = Path(__file__).parent.parent / "config.example.yaml"


def _minimal(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "llm": {"model": "ollama/qwen3"},
        "mcp_servers": [
            {"id": "a", "label": "A", "transport": "http", "url": "http://localhost/mcp"}
        ],
    }
    data.update(overrides)
    return data


def test_example_config_is_valid() -> None:
    cfg = load_config(EXAMPLE)
    assert cfg.default_server == "vtom_test"
    assert cfg.server("vtom_prod").mode is Mode.READ_ONLY


def test_default_mode_is_read_only() -> None:
    assert parse_config(_minimal()).mcp_servers[0].mode is Mode.READ_ONLY


def test_secret_in_file_is_rejected() -> None:
    data = _minimal()
    data["llm"]["api_key"] = "sk-123"
    with pytest.raises(ConfigError, match=r"llm\.api_key"):
        parse_config(data)


def test_duplicate_ids_rejected() -> None:
    server = {"id": "a", "label": "A", "transport": "http", "url": "http://x"}
    with pytest.raises(ConfigError, match="duplicate"):
        parse_config(_minimal(mcp_servers=[server, server]))


def test_default_server_must_exist() -> None:
    with pytest.raises(ConfigError, match="default_server"):
        parse_config(_minimal(default_server="nope"))


def test_http_requires_url() -> None:
    with pytest.raises(ConfigError, match="requires 'url'"):
        parse_config(_minimal(mcp_servers=[{"id": "a", "label": "A", "transport": "http"}]))


def test_invalid_regex_rejected() -> None:
    masking = {"custom": [{"name": "x", "pattern": "(", "placeholder": "X"}]}
    with pytest.raises(ConfigError, match="regular expression"):
        parse_config(_minimal(masking=masking))


def test_missing_env_var_reported_without_value() -> None:
    cfg = parse_config(yaml.safe_load(EXAMPLE.read_text()))
    with pytest.raises(ConfigError, match="HFV_LLM_API_KEY"):
        check_env_vars(cfg, environ={})


def test_duplicate_key_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "hfv.yaml"
    path.write_text(
        "llm: {model: x/y}\n"
        "mcp_servers:\n"
        "  - id: s\n"
        "    label: S\n"
        "    transport: http\n"
        "    url: http://h/mcp\n"
        "    headers_env:\n"
        "      Authorization: A\n"
        "    headers_env:\n"
        "      X-API-KEY: B\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="duplicate key 'headers_env'"):
        load_config(path)

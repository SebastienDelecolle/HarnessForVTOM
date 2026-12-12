# Harness for VTOM

> **Independent project.** Harness for VTOM is **not affiliated with, endorsed by, or supported by Absyss**. "Visual TOM" and "VTOM" are trademarks of Absyss.

LLM-agnostic command-line AI agent for VTOM operators.

- Connects to **one or more external VTOM MCP servers**. This project does not contain an MCP server.
- Works with **any LLM supported by [LiteLLM](https://github.com/BerriAI/litellm)** that supports function calling (cloud or local).
- Enforces safety **in code**: read-only, supervised (human approval) and autonomous modes per server.
- Masks sensitive data (IPs, host names, e-mails, custom patterns) before it reaches the LLM.
- Writes a local JSONL audit log.

**Status:** pre-alpha. See [docs/SPEC.md](docs/SPEC.md).

French version: [README.fr.md](README.fr.md).

## Install

```bash
uv tool install harness-for-vtom
# or
pipx install harness-for-vtom
```

## Configure

1. Copy `config.example.yaml` to `hfv.yaml`.
2. Set the LLM model and the MCP servers.
3. Export the secrets as environment variables. The config file holds only variable **names**.

```bash
export HFV_LLM_API_KEY=...
export HFV_VTOM_TEST_AUTH="Bearer ..."
hfv check
```

## Use

```bash
hfv chat --server vtom_test
hfv ask "Why did job BACKUP_DB fail last night?" --server vtom_prod
hfv servers
```

In a chat session: `/use <id>`, `/servers`, `/clear`, `/help`, `/exit`.

## VTOM MCP server contract

Any MCP server that implements the **VTOM MCP contract** works with this harness. See [docs/SPEC.md §5.3](docs/SPEC.md#53-vtom-mcp-contract).

## Safety

- Start with `mode: read_only` on production servers.
- Use a dedicated VTOM service account with minimal rights.
- Masking reduces exposure. It does not guarantee that no sensitive data reaches the LLM provider.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

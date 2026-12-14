# Harness for VTOM

> **Independent project.** Harness for VTOM is **not affiliated with, endorsed by, or supported by Absyss**. "Visual TOM" and "VTOM" are trademarks of Absyss.

LLM-agnostic command-line AI agent for VTOM operators.

- Connects to **one or more external VTOM MCP servers**. This project does not contain an MCP server.
- Works with **any LLM supported by [LiteLLM](https://github.com/BerriAI/litellm)** that supports function calling (cloud or local).
- Enforces safety **in code**: read-only, supervised (human approval) and autonomous modes per server.
- Masks sensitive data (IPs, host names, e-mails, custom patterns) before it reaches the LLM.
- Writes a local JSONL audit log.

**Status:** alpha. See [docs/SPEC.md](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/docs/SPEC.md).

French version: [README.fr.md](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/README.fr.md).

## Install

The package is not published on PyPI. Install it from GitHub. Git is not necessary: replace the `git+https` URL with `https://github.com/SebastienDelecolle/HarnessForVTOM/archive/refs/heads/main.zip`.

You do not need Python on the machine: [uv](https://docs.astral.sh/uv/) downloads its own managed Python.

### Linux and macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install --python 3.12 git+https://github.com/SebastienDelecolle/HarnessForVTOM@main
hfv --help
```

### Windows (PowerShell)

No administrator rights are necessary.

1. Install uv:
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
2. Close PowerShell and open a new window.
3. Install the harness:
   ```powershell
   uv tool install --python 3.12 git+https://github.com/SebastienDelecolle/HarnessForVTOM@main
   ```
4. If `hfv` is not found, run `uv tool update-shell`, then open a new window.
5. Check the installation: `hfv --help`.

Behind a corporate proxy, set `HTTPS_PROXY` before step 3. If the proxy replaces TLS certificates, add `--native-tls` to the command.

### Update and uninstall

```bash
uv tool install --python 3.12 --reinstall --refresh git+https://github.com/SebastienDelecolle/HarnessForVTOM@main
uv tool uninstall harness-for-vtom
```

With pipx and an existing Python 3.11+: `pipx install git+https://github.com/SebastienDelecolle/HarnessForVTOM@main`.

### Fixed version

The `main` branch gets every change. To install one tagged version, for example `v0.2.0`:

```bash
uv tool install --python 3.12 --reinstall git+https://github.com/SebastienDelecolle/HarnessForVTOM@v0.2.0
```

Release notes: [CHANGELOG.md](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/CHANGELOG.md).

## Configure

1. Copy `config.example.yaml` to `hfv.yaml` (current folder), or to `%APPDATA%\harness-for-vtom\config.yaml` on Windows, or to `~/.config/harness-for-vtom/config.yaml` on Linux and macOS.
2. Set the LLM model and the MCP servers.
3. Export the secrets as environment variables. The config file holds only variable **names**.

```bash
export HFV_LLM_API_KEY=...
export HFV_VTOM_TEST_AUTH="Bearer ..."
hfv check
```

On Windows (PowerShell):

```powershell
$env:HFV_LLM_API_KEY = "..."
$env:HFV_VTOM_TEST_AUTH = "Bearer ..."
hfv check
```

To keep a variable across sessions, use `setx NAME "value"`, then open a new window.

## Use

```bash
hfv chat --server vtom_test
hfv ask "Why did job BACKUP_DB fail last night?" --server vtom_prod
hfv servers
hfv web            # local web interface in the browser
```

`hfv web` opens a page on `http://127.0.0.1:8765`: a VTOM dashboard (engines, agents, jobs per status, jobs in error...) next to the chat. The widgets are queries in the configuration file; see [docs/DASHBOARD.md](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/docs/DASHBOARD.md). `hfv dashboard` tests them in the terminal. The page listens on this computer only and needs the random token in the start URL. Options: `--port`, `--server`, `--no-browser`. Ctrl+C in the terminal stops it.

The **Settings** button edits the whole configuration: language model, VTOM servers and their headers, widgets, safety, interface, raw YAML. **Test** buttons check the model and each server before you save. Secret values go to the keyring of the operating system (Windows Credential Manager), never to the file. `hfv web` also starts without a configuration file: create it from the page. The theme button switches between light and dark mode.

**Environments** in the dashboard header chooses the environments to watch; the choice is saved in the configuration. **Settings > Dashboard > Add the recommended widgets** creates the engines, agents and jobs in error widgets: the assistant reads the VTOM API, writes each query and tests it (Code Mode servers). A click on engines, agents or a job status shows the list of the objects. The bell reports new jobs in error and stopped engines or agents, with optional desktop notifications. **Analyse** on a job in error gives the probable cause and the proposed action (also `hfv diagnose JOB --env ENV --app APP`). Each widget shows a curve of the last 24 hours. **Search a job** finds a job by name and shows its last runs and the log of the last run. **Handover** writes the shift handover note (also `hfv handover`).

In a chat session: `/use <id>`, `/servers`, `/usage`, `/export`, `/clear`, `/help`, `/exit`. Ctrl+C stops the current answer.

`/use <id>` (or the server list of `hfv web`) keeps a short summary of the conversation for the new server. The LLM writes it from the masked conversation. Set `agent.on_server_switch: clear` to start from an empty conversation instead.

Long sessions stay inside the context window of the model: the oldest exchanges are removed first, with a notice. `/usage` shows the tokens, the cost and the context size.

`/export [--masked] [FILE]` writes a Markdown report of the session: questions, actions with their arguments and results, approvals, answers. Use it for an incident report. The report contains real values; `--masked` replaces host names, IP addresses and e-mail addresses with placeholders. Also: `hfv ask ... --report FILE` and the **Export** button of `hfv web`.

On a `supervised` server, every action tool (for example `hold_job`) shows an approval prompt: `[y] approve once / [n] deny`.

`hfv ask` can run in scripts. Without an interactive terminal, every action that needs approval is denied. Exit codes: `0` success, `1` unexpected error, `2` configuration error or no server selected, `3` LLM not compatible, `4` no VTOM server available, `5` evaluation failed.

Set `ui.language: fr` in the configuration for French CLI messages. LLM answers follow the language of the question.

Options: `--config PATH`, `--server ID`, `--force` (accept a model that does not declare function calling), `--no-color`, `--verbose`.

### Run as a service (Linux)

To start the web interface at boot on a shared server (systemd), from a clone of the repository:

```bash
sudo ./deploy/install-service.sh --allowed-host 192.168.1.10 --allowed-host vtom-ia
```

The script prints the page URL with its fixed token. Configuration and secrets (API keys): the **Settings** page, stored in `/var/lib/harness-for-vtom/config.yaml` and `secrets.env`. Network settings and access token: `/etc/harness-for-vtom/hfv.env`; `HFV_WEB_NO_TOKEN=1` there opens the page without a token (trusted network only). `systemctl restart harness-for-vtom` applies a change; `journalctl -u harness-for-vtom` shows the logs. Run the script again to update. The page uses plain HTTP: keep it on a trusted network or behind a TLS reverse proxy. Details: [SPEC §10.13](docs/SPEC.md).

## VTOM MCP server contract

Any MCP server that implements the **VTOM MCP contract** works with this harness. See [docs/SPEC.md §5.3](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/docs/SPEC.md#53-vtom-mcp-contract).

Servers in **Code Mode** (tools `vtom_search`, `vtom_schema`, `vtom_execute`) are also accepted. With `mode: autonomous`, only the rights of the VTOM token limit what the agent can do. See [docs/SPEC.md §5.4](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/docs/SPEC.md#54-code-mode-profile).

`hfv tools <id>` lists all tools of a server, even when it is rejected.

## Safety

- Start with `mode: read_only` on production servers.
- Use a dedicated VTOM service account with minimal rights.
- Masking reduces exposure. It does not guarantee that no sensitive data reaches the LLM provider.

## Evaluate a model

`hfv eval` runs anonymised VTOM incidents with your LLM and a simulated VTOM server, then checks the tool calls and the answers. Use it to compare models: `hfv eval --model provider/model --repeat 3 --report eval.md`. Each run costs tokens. Guide and scenario format: [docs/EVALUATION.md](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/docs/EVALUATION.md).

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run mypy
```

## Licence

Apache License 2.0. See [LICENSE](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/LICENSE) and [NOTICE](https://github.com/SebastienDelecolle/HarnessForVTOM/blob/main/NOTICE).

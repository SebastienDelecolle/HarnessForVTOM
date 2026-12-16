# Harness for VTOM — Technical Specification

- **Status:** Draft 0.1
- **Licence:** Apache 2.0
- **Language:** Python 3.11+

> Harness for VTOM is an independent open-source project. It is **not affiliated with, endorsed by, or supported by Absyss**. "Visual TOM" and "VTOM" are trademarks of Absyss.

---

## 1. Purpose

Harness for VTOM is a command-line AI agent for VTOM operators.

- It connects to **one or more external VTOM MCP servers**.
- It uses **any LLM** that LiteLLM supports and that supports function calling.
- It enforces safety rules **in code**, not in prompts.

### 1.1 In scope (v1)

- CLI interface (one-shot and interactive).
- Multiple MCP server connections, one **active server** at a time.
- LLM provider selection through configuration.
- Safety guards per server (`read_only`, `supervised`, `autonomous`).
- Reversible data masking before data goes to the LLM.
- JSONL audit log.

### 1.2 Out of scope (v1)

- An MCP server implementation. The harness contains **only the client side**.
- MCP servers that are not VTOM servers.
- LLMs without native function calling.
- Remote web, Teams or other interfaces. A **local** web interface is in scope (§10.4).

---

## 2. Architecture

```
┌────────────────────────────────────────────────┐
│ CLI (Typer + prompt_toolkit + Rich)            │
└───────────────────────┬────────────────────────┘
                        │
┌───────────────────────▼────────────────────────┐
│ Agent loop                                     │
│  ├─ Guards      (tool tiers, modes, approval)  │
│  ├─ Masking     (reversible, both directions)  │
│  └─ Audit       (JSONL)                        │
└──────────┬──────────────────────────┬──────────┘
           │                          │
┌──────────▼──────────┐   ┌───────────▼──────────┐
│ LLM adapter         │   │ MCP manager          │
│ (LiteLLM only here) │   │ (N connections,      │
└──────────┬──────────┘   │  1 active server)    │
           │              └───┬───────┬──────┬───┘
  Any provider with           │       │      │
  function calling        VTOM MCP  VTOM MCP  ...
                          (PROD)   (TEST)
```

### 2.1 Module boundaries

| Module | Responsibility | May import |
|---|---|---|
| `config` | Load and validate the YAML configuration | — |
| `llm` | Wrap LiteLLM. Normalise errors and responses | `config`, `errors` |
| `mcp_manager` | Open connections, check the contract, route tool calls | `config`, `contract`, `errors` |
| `contract` | Define the VTOM MCP contract and tool tiers | — |
| `guards` | Decide if a tool call is allowed, needs approval or is denied | `config`, `contract` |
| `masking` | Mask and unmask sensitive values | `config` |
| `audit` | Write audit records | `config` |
| `agent` | Run the conversation loop | all of the above |
| `cli` | User interface | `agent`, `config` |
| `web` | Local web interface, dashboard and settings (§10.4–10.6) | `agent`, `config`, `i18n`, `secret_store` |
| `evaluation` | Evaluation scenarios and checks (§11.1) | `agent`, `config`, `contract`, `llm`, `mcp_manager` |
| `report` | Session record and Markdown report (§9.3) | `i18n`, `masking` |
| `dashboard` | Dashboard widgets (§10.5) | `config`, `mcp_manager` |
| `secret_store` | Secret values in the operating-system keyring (§3.2) | — |
| `alerts` | Dashboard alerts (§10.8) | `config`, `i18n` |
| `diagnosis` | Prepared question to diagnose a job (§10.9) | `agent`, `i18n` |
| `trends` | Numbers of the widgets over 24 hours, `trends.json` (§10.10) | — |
| `job_search` | Job search and job log queries (§10.11) | `config`, `dashboard`, `mcp_manager` |
| `handover` | Shift handover note (§10.12) | `audit` records, `trends`, `llm`, `masking` |
| `widget_builder` | Recommended widgets and query generation (§10.7) | `dashboard`, `llm`, `masking`, `mcp_manager` |

**Rule:** only `llm` imports `litellm`. Only `mcp_manager` imports `mcp`. Only `secret_store` imports `keyring`.

---

## 3. Configuration

### 3.1 Location

The harness reads the first file found, in this order:

1. Path given with `--config`.
2. Environment variable `HFV_CONFIG`.
3. `./hfv.yaml`.
4. User config directory: `~/.config/harness-for-vtom/config.yaml` (Linux/macOS), `%APPDATA%\harness-for-vtom\config.yaml` (Windows).

### 3.2 Secrets

- The configuration file **never** contains secrets.
- Secret fields end with `_env`. They hold the **name** of an environment variable.
- The loader rejects keys named `api_key`, `token`, `password` or `secret` with an explicit error.
- A value comes from the environment, or else from the **operating-system keyring** (service `harness-for-vtom`, user = variable name): Windows Credential Manager, macOS Keychain, Secret Service on Linux. An environment value wins.
- The web settings page (§10.6) writes values to the keyring only, or to the `HFV_SECRETS_FILE` file in service mode (§10.13). It never returns a value: it shows only where it comes from (`keyring`, `file`, `env` or missing).

### 3.3 Schema

```yaml
llm:
  model: mistral/mistral-large-latest   # LiteLLM model string (provider/model)
  api_base: null                        # required for ollama, vllm, openai-compatible
  api_key_env: HFV_LLM_API_KEY          # null for local models without key
  temperature: 0.1
  max_tokens: 4096
  timeout_s: 120
  force_unknown_model: false            # see §4.2

mcp_servers:
  - id: vtom_prod                       # [a-z0-9_]+, unique
    label: "VTOM Production"
    transport: http                     # http | stdio
    url: https://mcp-vtom-prod.example.local/mcp
    headers_env:                        # header name -> env var name; Authorization: a bare
                                        # token gets "Bearer " (a value with a scheme is kept)
      Authorization: HFV_VTOM_PROD_AUTH
    verify_tls: true
    mode: read_only                     # read_only | supervised | autonomous
    enabled: true

  - id: vtom_test
    label: "VTOM Test"
    transport: stdio
    command: ["vtom-mcp-server", "--config", "./vtom-test.yaml"]
    env_passthrough: [VTOM_USER, VTOM_PASSWORD]
    mode: supervised
    enabled: true

default_server: vtom_test               # optional

agent:
  max_tool_iterations: 25
  max_tool_result_chars: 20000
  max_context_tokens: null              # null: computed from the model (§9.1)
  on_server_switch: summary             # summary or clear (§5.2)

masking:
  enabled: true
  builtin: [ipv4, ipv6, email, hostname_fqdn]
  custom:
    - name: internal_host
      pattern: '\bsrv-[a-z0-9-]+\b'
      placeholder: HOST

audit:
  enabled: true
  path: ./logs/audit.jsonl
  store_unmasked: true                  # audit file stays local

ui:
  language: en                          # en | fr: language of the CLI messages
  color: true

dashboard:
  refresh_s: 60                         # web dashboard refresh, seconds (minimum 10)
```

Each server can also have a `dashboard` list of widgets (§10.5).

### 3.4 Validation rules

| Rule | Error if violated |
|---|---|
| `mcp_servers[].id` unique | Startup refused |
| `default_server` matches an enabled server id | Startup refused |
| `transport: http` requires `url` | Startup refused |
| `transport: stdio` requires `command` | Startup refused |
| `mode` in allowed values | Startup refused |
| Every `*_env` variable exists at startup | Startup refused, variable name shown, value never shown |
| Custom masking `pattern` compiles | Startup refused |

---

## 4. LLM layer

### 4.1 Adapter

- Use `litellm.acompletion` with the `tools` parameter (OpenAI tool format).
- Convert MCP tool definitions to OpenAI tool format in the adapter.
- Normalise all provider errors to `LLMError` subclasses: `LLMAuthError`, `LLMRateLimitError`, `LLMTimeoutError`, `LLMBadToolCallError`.
- Pin dependencies with `uv.lock` (exact versions and hashes).

### 4.2 Function-calling check

At startup:

1. Call `litellm.supports_function_calling(model=...)`.
2. If the result is `True`: continue.
3. If the result is `False` or unknown, and `force_unknown_model` is `false`: stop with exit code **3** and this message:
   `Model <name> does not declare function calling support. Harness for VTOM requires it.`
4. If `force_unknown_model` is `true` (or `--force` on the CLI): continue and show a **warning** on every session start.

---

## 5. MCP layer

### 5.1 Connections

- Each enabled server gets one connection, opened at startup **in parallel**.
- A failed connection marks the server **offline**. Other servers stay usable.
- The manager retries offline servers every 60 s (configurable later).
- Transports: Streamable HTTP and stdio.

### 5.2 Active server (option B)

- Exactly **one** server is active at a time.
- Only the active server's tools are sent to the LLM.
- Tool names are sent **without prefix** to the LLM.
- Audit records always carry the server `id`.

Selection order at startup:

1. `--server <id>` CLI option.
2. `default_server` from configuration.
3. Interactive mode: ask the user. One-shot mode: exit code **2**.

On `/use <id>`:

1. Refuse if the server is offline or unknown.
2. With `on_server_switch: summary` (default) and a conversation in progress, ask the LLM for a short summary of it (§5.2.1).
3. Clear the conversation history and the masking map.
4. Reload the tool list.
5. Show the summary, if any, then: `Active server: <label> (<mode>)`.

#### 5.2.1 Summary on server switch

- The harness sends the conversation as plain text, **masked** and without tools, with the prompt `prompts/summary.md`. Each tool result is cut to 2,000 characters. The oldest part is cut if the text is larger than the context budget.
- The summary is unmasked with the old masking map, then masked again with the new one.
- The next system message contains the summary, marked as facts of the **previous** server. The LLM must check objects on the active server before any action.
- `/clear` removes the summary.
- If the LLM call fails, the harness clears the conversation and shows why. The switch is done.
- The request counts in the usage (§9.2). Audit: `llm_request` with `purpose: summary`, then `server_switch` with `summary: true|false`.
- `on_server_switch: clear` keeps the v1 behaviour: no summary.

### 5.3 VTOM MCP contract

A server is accepted **only if** it satisfies the contract. This is how the harness enforces "VTOM only".

**Contract version:** `1.0`

#### Required tools

| Tool | Tier | Purpose | Main inputs |
|---|---|---|---|
| `get_server_info` | read | Return contract and VTOM versions | — |
| `list_environments` | read | List VTOM environments | — |
| `list_applications` | read | List applications | `environment` |
| `list_jobs` | read | List jobs with status | `environment`, `application?`, `status?`, `name_filter?`, `limit?` |
| `get_job` | read | Return a job definition | `environment`, `application`, `job` |
| `get_job_log` | read | Return job output (stdout/stderr) | `environment`, `application`, `job`, `max_lines?` |

`get_server_info` must return JSON with at least:

```json
{
  "contract": "vtom-mcp",
  "contract_version": "1.0",
  "vtom_version": "7.3",
  "server_name": "example-vtom-mcp",
  "server_version": "0.1.0"
}
```

#### Optional tools (action tier)

| Tool | Tier | Purpose |
|---|---|---|
| `rerun_job` | action | Restart a job |
| `hold_job` | action | Put a job on hold |
| `release_job` | action | Release a held job |

#### Acceptance check

1. Call `list_tools`.
2. Check that all required tools exist.
3. Call `get_server_info`.
4. Check `contract == "vtom-mcp"` and the major version of `contract_version` equals the harness's major version.
5. If any check fails: mark the server **rejected**, show the reason, do not expose its tools.

#### Unknown tools

A server may expose extra tools. The harness treats every tool **not listed in the contract** as **action tier**. Rationale: deny by default.

MCP tool annotations (`readOnlyHint`, `destructiveHint`) are **informative only**. The harness never lowers a tier based on them.

### 5.4 Code Mode profile

A VTOM MCP server in **Code Mode** exposes the whole VTOM API through three generic tools. The LLM writes JavaScript that calls the API.

| Tool | Tier | Purpose |
|---|---|---|
| `vtom_search` | read | Find API operations by keywords |
| `vtom_schema` | read | Return the parameters of one operation |
| `vtom_execute` | action | Run JavaScript that calls `await vtom.<operation>(args)` |

Profile detection, at connection:

1. If all tools of §5.3 exist: profile `vtom-mcp` (with the `get_server_info` check).
2. Else, if all tools above exist: profile `vtom-code-mode`. No `get_server_info` call.
3. Else: the server is **rejected**. The reason lists the missing tools of each profile.

Rules:

- The harness cannot know if a code is a read or a write. `vtom_execute` is always **action** tier.
- `read_only`: only `vtom_search` and `vtom_schema` are allowed.
- `supervised`: each `vtom_execute` call shows the code and asks for approval.
- `autonomous`: every call is allowed. The **rights of the VTOM token** are the only limit.
- The system prompt adds Code Mode instructions (`prompts/code_mode.md`).
- Masked values inside the code are unmasked before the call.

---

## 6. Guards

### 6.1 Decision table

| Tool tier | `read_only` | `supervised` | `autonomous` |
|---|---|---|---|
| read | allow | allow | allow |
| action | **deny** | **ask user** | allow |

- A denied call returns an error message to the LLM: `Tool <name> is not allowed in read_only mode on server <label>.`
- The mode is set **only** in configuration. No runtime command changes it.

### 6.2 Approval prompt

The prompt shows, in this order:

1. Server label and mode, in **bold** and colour (red for servers whose id or label contains `prod`).
2. Tool name.
3. Arguments, **unmasked** (the user sees real values).
4. Choice: `[y] approve once` / `[n] deny`.

No "approve all" option in v1. In one-shot mode without a TTY, every "ask user" decision becomes **deny**.

### 6.3 Argument validation

Before any call:

1. Validate the arguments against the tool's JSON Schema.
2. Reject on failure and return the validation error to the LLM.

---

## 7. Masking

### 7.1 Data flow

```
user input ──mask──► LLM
tool result ──mask──► LLM
LLM tool call args ──unmask──► guards / approval / MCP server
LLM final answer ──unmask──► terminal
```

### 7.2 Rules

- Placeholders have the form `<TYPE_N>`, for example `<HOST_1>`, `<IP_3>`.
- The same real value always maps to the same placeholder **within one session**.
- The mapping lives **in memory only**. It is cleared on server switch and session end.
- Built-in types: `ipv4`, `ipv6`, `email`, `hostname_fqdn`.
- Custom rules: regular expression + placeholder type.
- Matching order: custom rules first, then built-in rules. Longest match wins.

### 7.3 Limits (documented to users)

- Masking reduces exposure. It does not guarantee that no sensitive data reaches the LLM.
- Job and application names are **not** masked by default. The LLM needs them to call tools.

---

## 8. Audit

One JSON object per line. Fields:

| Field | Description |
|---|---|
| `ts` | ISO 8601 timestamp, UTC |
| `session_id` | UUID per session |
| `os_user` | Operating-system user name |
| `event` | `session_start`, `server_switch`, `llm_request`, `tool_call`, `tool_denied`, `approval`, `context_trim`, `report_export`, `dashboard_error`, `widget_build`, `dashboard_alert`, `handover`, `fix`, `error`, `session_end` |
| `server_id` | Active server id |
| `server_mode` | Mode of the active server |
| `model` | LLM model string |
| `tool` | Tool name (tool events) |
| `arguments` | Tool arguments (unmasked if `store_unmasked`) |
| `decision` | `allow`, `deny`, `approved`, `rejected` |
| `result_status` | `ok` or `error` |
| `duration_ms` | Duration of the call |
| `input_tokens`, `output_tokens` | Tokens of one LLM request (`llm_request`) |
| `cost_usd` | Cost of one LLM request, `null` if the price is unknown (`llm_request`) |
| `tokens_before`, `tokens_after`, `budget`, `dropped_turns`, `removed_results` | History trimming (`context_trim`) |
| `purpose` | `summary` for the summary request on server switch (`llm_request`) |
| `previous_server_id`, `summary` | Previous server and summary kept (`server_switch`) |
| `widget`, `error` | Dashboard widget in error (`dashboard_error`) |
| `file`, `masked` | Report file (`null` for a web download) and masking (`report_export`) |

The audit log **never** contains LLM API keys or MCP authentication headers.

---

## 9. Agent loop

```
1. Receive user message.
2. Mask message. Append to history.
3. Call LLM with history + active server tools.
4. If the LLM returns text only: unmask, display, stop.
5. For each tool call:
   a. Unmask arguments.
   b. Validate arguments (§6.3).
   c. Apply guards (§6.1). Ask approval if needed.
   d. Call MCP tool on the active server.
   e. Truncate result to max_tool_result_chars.
   f. Mask result. Append to history.
   g. Write audit record.
6. Increase iteration counter. If counter > max_tool_iterations: stop with a message.
7. Go to step 3.
```

The system prompt is stored in `src/harness_for_vtom/prompts/system.md` and is versioned with the code.

### 9.1 Context budget

Before each LLM call (step 3), the agent keeps the request inside a token budget.

- Budget: `agent.max_context_tokens` if set. Else 90 % of the model input window (from LiteLLM) minus `llm.max_tokens`. If LiteLLM does not know the model, the window is 32 000 tokens.
- Token count: `litellm.token_counter` on the history and the tool definitions.

If the request is over the budget:

1. Remove the oldest complete exchanges. The system message and the current exchange stay.
2. Replace the oldest tool results of the current exchange with `[result removed to fit the context window]`.
3. If the request is still over the budget: stop the turn with an error. The user shortens the message or runs `/clear`.

Each trim writes a `context_trim` audit record and shows a notice to the user.

### 9.2 Usage and cost

- Each LLM response gives its input and output tokens. LiteLLM computes the cost from its price table.
- The agent adds them up for the session. `/usage` shows the totals and the context size. `chat` shows the totals at the end. `ask --verbose` shows them on stderr.

### 9.3 Session report

- The agent records each turn: time, server, question, actions, notices, answer or error.
- Each action keeps the tool name, the real (unmasked) arguments, the approval, the outcome, the duration and the result as sent to the LLM.
- The record covers the whole session. `/clear` and server changes do not remove it.
- The report is Markdown, in the `ui.language` language: a summary table, then one section per question.
- Multi-line arguments (Code Mode code) are shown as code blocks. Each result is cut to 4,000 characters.
- By default the report contains the **real values**. With the masked option, the masking rules (§7.2) replace sensitive values with placeholders.
- Each export writes a `report_export` audit record.
- Export: `/export [--masked] [FILE]` in `chat`, `ask --report FILE [--report-masked]`, **Export** button in `hfv web`. Default file name: `hfv-report-YYYYMMDD-HHMMSS.md` in the current directory.

---

## 10. CLI

### 10.1 Commands

| Command | Description |
|---|---|
| `hfv chat [--server ID]` | Start an interactive session |
| `hfv ask "QUESTION" [--server ID] [--report FILE]` | Ask one question, print the answer, exit |
| `hfv servers` | Show servers: status, contract version, tool count |
| `hfv check` | Validate config, env variables, LLM capability, server contracts |
| `hfv web [--server ID] [--port N] [--host ADDR] [--allowed-host NAME]` | Start the web interface (§10.4, §10.13) |
| `hfv eval [PATHS] [--model M] [--repeat N]` | Run the evaluation scenarios (§11.1) |
| `hfv dashboard [--server ID]` | Run the dashboard widgets once (§10.5) |
| `hfv diagnose JOB [--env ENV] [--app APP] [--server ID]` | Diagnose a job in error, change nothing (§10.9) |
| `hfv handover [--hours 8] [--server ID] [-o FILE]` | Write the shift handover note (§10.12) |
| `hfv --version` | Show version |

Global options: `--config PATH`, `--force`, `--no-color`, `--verbose`.

### 10.2 Slash commands (interactive mode)

| Command | Action |
|---|---|
| `/use <id>` | Change active server and keep a summary (§5.2) |
| `/servers` | Show servers |
| `/usage` | Show LLM tokens, cost and context size |
| `/clear` | Clear history, summary and masking map |
| `/export [--masked] [FILE]` | Write the session report (§9.3) |
| `/help` | Show commands |
| `/exit` | End session |

### 10.3 Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Unexpected error |
| 2 | Configuration error or no active server |
| 3 | LLM not compatible |
| 4 | No VTOM server available |
| 5 | Evaluation: at least one run failed (`hfv eval`) |

### 10.4 Local web interface

`hfv web [--server ID] [--port 8765] [--no-browser]` starts a web page for the same agent.

- By default the server listens on **127.0.0.1** only. Other computers cannot connect. Service mode (§10.13) opens it to the network.
- At each start, the harness creates a random **token** and opens `http://127.0.0.1:PORT/?token=...`. The page keeps the token in the browser for this address (`localStorage`), so a bookmark or a new tab without `?token=` works. A token in the URL replaces the kept one.
- Every request to `/events` and `/api/*` must carry the token. The `Host` header must be `127.0.0.1:PORT` or `localhost:PORT`, and an `Origin` header, if present, must match. Other requests get **403**.
- One user and one conversation. A page reload shows the conversation again.
- Events go to the page with Server-Sent Events. Actions use `POST` with JSON.
- Answers are converted from Markdown to HTML on the server, with raw HTML disabled.
- The chat shows the questions, the answers, the approvals, the notices and the errors. Tool calls are hidden: a line under the question counts them while the answer runs. A browser preference (`localStorage`, **Settings > Interface**) shows them again.
- The left edge of the chat can be dragged to change its width (320 px to the window width minus 420 px). The browser keeps it (`localStorage`). Double-click restores 440 px.
- Approval (§6.2) uses two buttons: approve once, deny. **Stop** cancels the answer and denies a pending approval.
- The page uses no external resource (no CDN). It works without Internet access.
- **Export** downloads the session report (§9.3) from `GET /api/export` (token required).
- Ctrl+C in the terminal stops the server and closes the session.

### 10.5 Dashboard

The web page shows a VTOM dashboard on the left and the chat on the right.

- A built-in card shows each server: status, mode, VTOM version.
- The other cards are **widgets** of the active server, from `mcp_servers[].dashboard`. Each widget has `id`, `title`, `kind`, `tool`, `arguments`, and optional `path`, `columns`, `ask`, `ask_bad`, `max_rows`. `ask` is the question put in the chat on a row click; `ask_bad`, if set, replaces it for a row whose status is abnormal (red). `on_off: true` shows the status column as Started / Stopped in the interface language (abnormal = Stopped, running or OK = Started, the raw status in the tooltip); the questions use the shown value. The `detail` query has the same three fields; the engines and agents presets set `on_off` on their detail.
- A widget runs one MCP tool call **without the LLM**. The result must be JSON. `path` selects a part of it (dotted, numbers for list items).
- Kinds and data:
  - `ratio`: `{"value": N, "total": M}` or `[N, M]`. Example: engines ON / engines.
  - `counters`: `{"label": N, ...}` or `[{"status": ..., "count": N}, ...]`. Example: jobs per status.
  - `table`: a list of objects. `columns` selects the keys. A click on a row with `ask` puts the question in the chat input, with `{key}` replaced by the row value. The user sends it.
- The widgets of the active server run one at a time (some servers do not answer parallel calls), each one stopped after 30 s, and each card shows as soon as its result arrives. A widget with an empty `code` is not run. They run at start, every `dashboard.refresh_s` seconds, on **Refresh** (`POST /api/dashboard/refresh`), after a server change and after each chat answer.
- Widget queries come from the configuration file, written by the operator. They run **without approval, in every mode**, because no LLM writes them. They **must only read** VTOM data: the harness cannot check JavaScript code.
- **Detail on click.** A `ratio` or `counters` widget can have a `detail` query (`tool`, `arguments`, `path`, `columns`, `filter_key`, `ask`, `max_rows` up to 2000). It returns a list of objects (the engines, the agents, the jobs). A click on the widget opens a panel with this list and a text filter. A click on a counters label (or a bar segment) keeps the rows whose `filter_key` (default `status`) equals the label. A click on a row puts `ask` in the chat input. `POST /api/dashboard/detail {widget, label}` runs the query on the active server, with the same rules as a widget. Without a `detail` query, a click puts a question about the widget in the chat input.
- Tables whose columns contain `job` show as a job list: job name, time, environment and application, a coloured edge for the status.
- Widget results are not sent to the LLM and are not masked.
- Audit: a `dashboard_error` record (`widget`, `error`) when the error of a widget appears or changes. Successful refreshes are not audited.
- `hfv dashboard [--server ID]` runs the widgets once in the terminal and shows their data or errors. Exit code 2 if a widget fails.

### 10.6 Settings and theme

The **Settings** button opens a panel that edits the whole configuration file.

- Tabs: language model, VTOM servers (with HTTP headers), dashboard widgets, safety and audit (agent limits, masking, audit), interface, YAML file.
- The file is the first one found (§3.1), else `--config`, else the per-user file. `hfv web` starts also without a file or with an invalid file: the page then shows **Configuration required** and the settings.
- `GET /api/settings` returns the path, the YAML text, the parsed configuration, a template, the keyring availability and the source of each secret.
- The model field suggests the LiteLLM chat models of the main providers (Anthropic, OpenAI, Mistral, DeepSeek, Gemini, xAI, Groq) that declare function calling (`models` in `GET /api/settings`, `provider/model` names). Any other LiteLLM model string can still be typed.
- `POST /api/settings` takes `{"config": ...}` (forms) or `{"yaml": "..."}` (YAML tab). The harness validates it with the rules of §3.4, keeps the previous file as `<file>.bak`, writes the new file, closes the session and opens a new one. The page then reloads. Saving from the forms writes the file without comments. Refused while an answer runs.
- `POST /api/secret {"name", "value"}` stores a value in the keyring. An empty value deletes it. `POST /api/secrets {"names"}` returns the sources.
- `POST /api/test/llm` sends one short request to a model. `POST /api/test/server` connects to one server and lists its tools. Both use the settings shown, not the saved file.
- `POST /api/widget/test {config, server_id, widget}` runs one widget once, without saving.
- Theme: **auto** (system), **light** or **dark**. The choice stays in the browser (`localStorage`), not in the configuration file.


### 10.7 Recommended widgets

The harness has five ready-made widgets: engines ON (`ratio`), agents OK (`ratio`), jobs in error (`table` with `ask`), late dates (`table`, §10.16), API token validity (`table`, §10.17). The dashboard shows problems only, except the API tokens, which are all listed with their validity: no widget for running jobs or for counts per job status (jobs in error already lists them). The query of a widget depends on the VTOM API of the server, so the LLM writes it.

- **Add the recommended widgets** adds the missing ones to a server, then writes the query of each widget that has an empty `code`, and the `detail` query of engines, agents and jobs per status. **Write with the assistant** does it for one widget, also a custom one (the LLM uses its title and columns).
- Starter code first (`starters.py`): for engines ON (one engine per environment: `engineStatus` of `monitoring_getEnvironmentStatus`, detail = one row per environment), agents OK (with its detail query), jobs in error, and the three job queries (§10.11), the harness has code that uses the `domain_*` and `monitoring_*` operations of the VTOM API in Code Mode (`monitoring_getDomainJobsStatus`, `monitoring_getAgentsStatus`, `monitoring_getJobLastLog`, `monitoring_getJobLogs`). It accepts several field names. The page puts this code in each empty query and tests it; the LLM writes the query only when the test fails.
- Code Mode servers only. The LLM gets **only** `vtom_search` and `vtom_schema`, at most 8 rounds. It answers with the code. It never calls `vtom_execute`.
- The harness refuses code that calls an operation whose name starts with a write verb (`create`, `update`, `delete`, `run`, `hold`, `release`...), also after a group prefix (`vtom.domain_createApplication`) or in a bracket call (`vtom["domain_createApplication"]`). Otherwise it runs the code once with `vtom_execute` and checks the shape (§10.5). On a failure, it sends the error and the start of the masked result to the LLM. Three versions of the code at most.
- Tool results, errors and results are masked (§7) before they go to the LLM.
- The page shows the code and a preview. The operator checks the code, then saves.
- `POST /api/widget/build {config, server_id, widget}` returns `ok`, `code`, `error`, `preview`, `attempts`, `cost_usd`. Audit: one `widget_build` record (`widget`, `ok`, `attempts`, `error`, `code`, `cost_usd`).


### 10.8 Alerts

The harness compares each widget result with the previous one of the same server. No LLM is used.

- A widget with `alert: true` gives an alert when:
  - `table`: a row appears. Job rows are identified by `env`, `app`, `job`; other rows by their non-time columns.
  - `ratio`: the value goes down (an engine or an agent stops).
  - `counters`: the count of a label that looks like an error (`err`, `ko`, `fail`, `abort`, `échec`, `crash`, `down`) goes up.
- The first refresh after the start, a server change or a settings save only sets the baseline. A failed refresh is not compared.
- New rows of every `table` widget are marked **new** until the next refresh.
- The recommended widgets engines, agents and jobs in error have `alert: true`.
- The page shows a bell with the number of unread alerts, and the number in the tab title. The list keeps the last 50 alerts of the run. A click on an alert with a new job puts the `ask` question in the chat input.
- **Desktop notifications** (browser preference, needs the browser permission) show each new alert outside the page.
- Audit: a `dashboard_alert` record (`widget`, `text`) for each alert.


### 10.9 Diagnosis of a job in error

**Analyse** asks the assistant to diagnose one job, with a prepared question (`prompts/diagnose.md`).

- The button shows on the rows of job lists in error, on the rows in error of a detail list, and on an alert about a new job. `hfv diagnose JOB --env ENV --app APP` does the same in the terminal.
- The question asks the LLM to read the job, its last log and, if needed, the related objects. It must not change anything. It answers in the interface language in four one-line sections, 80 words at most: probable cause, evidence, proposed action (with "is a rerun safe now"), confidence.
- The guards (§6) apply to every tool call, as for any question. A proposed action runs only if the operator asks for it afterwards, for example with **Fix** (§10.15).
- The chat shows "Analyse job J of application A in E", not the long question. `POST /api/diagnose {env, app, job}` starts the turn.

### 10.10 Trends

Each widget shows a curve of its numbers over the last 24 hours, under the gauge, the legend or the list title.

- After each good result, the harness keeps one point per widget: the value and the total of a `ratio`, the count of each label of `counters`, the row total of a `table`. Two points of a widget are at least 60 s apart. No LLM call.
- The points are kept in `trends.json`, in the folder of the audit log, so a restart keeps the history. Points older than 24 hours and widgets removed from the server are deleted.
- The page receives at most 96 points per widget (the last value of each 15-minute period), in the `trend` field of the widget result.
- `counters`: the curve shows the labels that are not "finished" (the finished count grows all day). The hover text shows all labels.
- A gap of more than 30 minutes (the harness was stopped) breaks the curve.
- The caption gives the change since the oldest point. Moving the pointer over the curve shows the time and the values of the nearest point.

### 10.11 Job search and job log

Three read queries of a server, in the configuration: `job_search`, `job_log` and `job_history` (`tool`, `arguments`, `path`). No LLM call when they run.

- `job_search` returns the jobs whose name contains `$QUERY`: rows with `env`, `app`, `job`, `status` and `last`, at most 200. `job_log` returns the log of the last run of `$JOB` of `$APP` in `$ENV`: a string, a list of lines, or an object with a `log`, `text`, `content`, `output`, `lines` or `stdout` field. The page receives the last 20 000 characters.
- `job_history` returns the last runs of `$JOB` of `$APP` in `$ENV`: rows with `start`, `end`, `duration`, `status` and `exit`, at most 50. The page takes the duration in seconds or as `[H:]MM:SS`, else computes it from `start` and `end`. Above the log, it shows a bar per run (height: duration, colour: result, oldest on the left), the average duration and the table of the runs.
- In the string arguments, the harness replaces the tokens with the values. In the `code` argument, each value becomes a JavaScript string literal (JSON encoding), so a value cannot change the code.
- The dashboard shows a search field when `job_search` is set. The results open in the detail sheet. A **Log** button shows on each job row of the search results and detail lists (not on the jobs in error list, which has **Analyse** only) when `job_log` or `job_history` is set. The log view shows the error lines in red and starts at the end. **Analyse** (§10.9) is in its footer.
- **Settings > Dashboard > Job search**: **Write with the assistant** and **Test** for each query, with a test text. The log and history tests use the first job found with the test text. **Add the recommended widgets** also writes the three queries when they are empty. The harness refuses generated code that calls write operations, as for widgets (§10.7).
- Endpoints: `POST /api/jobs/search {query}`, `POST /api/jobs/log {env, app, job}`, `POST /api/jobs/history {env, app, job}` on the active server; `POST /api/jobs/test` and `POST /api/jobs/build {config, server_id, part: search|log|history, query}` on the configuration of the page. A build writes a `widget_build` audit record with `widget` = `job_search`, `job_log` or `job_history`.


### 10.12 Shift handover

**Handover** writes the note for the operator of the next shift. `hfv handover [--hours 8] [-s SERVER] [-o FILE]` does the same in the terminal.

- The harness collects the facts without the LLM: the current dashboard (in the terminal, the widgets run once), the trend changes of the period, and from the audit log of the server: the alerts, the widget errors, and the calls to action-tier tools (`tool_call`, rejected `approval`, `tool_denied`). At most 40 items of each list, the most recent.
- The calls are sorted in three groups. Changes: a classic action tool, or `vtom_execute` code that calls a write operation (same test as §10.7), whatever the result, with the write operations found. Failed: other calls that were rejected, denied or failed. Reads: other calls without error, given as a number only.
- One LLM request, with no tool (`prompts/handover.md`). The facts are masked (§7). The note has four sections: situation, incidents, actions, to watch; 200 words at most, in the interface language.
- The document adds a title, the period, and the raw lists of alerts and actions with the real values. The page shows it, with **Copy** and **Download (.md)**. The period is 4, 8, 12 or 24 hours (1 to 48 with `POST /api/handover {hours}`).
- Audit: a `handover` record (`hours`, `alerts`, `actions`, `cost_usd`). The cost adds to the usage of the session.

### 10.13 Service mode

`hfv web` can run as a system service, started at boot, for a team on a shared server.

- `--host ADDR` (`HFV_WEB_HOST`) sets the listen address; `0.0.0.0` accepts other computers. `--port` also reads `HFV_WEB_PORT`.
- `--allowed-host NAME` (repeat, or `HFV_WEB_ALLOWED_HOSTS=a,b`) adds the names or addresses the browsers use. The `Host` and `Origin` checks of §10.4 accept them besides the local names. With `0.0.0.0`, at least one is required. A specific listen address is allowed automatically.
- `HFV_WEB_TOKEN` (16 characters at least) sets a fixed token, so the page URL survives a restart. The start message then hides it. Without it, the token stays random.
- `--no-token` (`HFV_WEB_NO_TOKEN=1`) removes the token: `/events` and `/api/*` accept any request whose `Host` and `Origin` pass the checks, so the page opens from any browser of the network without `?token=`. For a trusted network only, until user accounts exist.
- The page uses plain HTTP: put a TLS reverse proxy in front of it outside a trusted network. Still one user and one conversation (§10.4).
- `deploy/install-service.sh` installs the service on Linux with systemd: `hfv` and its Python under `/opt/harness-for-vtom`, account `hfv`, settings and secrets in `/etc/harness-for-vtom/hfv.env` (root:hfv 640), configuration, audit log and trends in `/var/lib/harness-for-vtom`, unit `harness-for-vtom.service` (`deploy/`) enabled at boot. A service has no system keyring (§3.2): the unit sets `HFV_SECRETS_FILE=/var/lib/harness-for-vtom/secrets.env`.
- `HFV_SECRETS_FILE` replaces the keyring by a file: the settings page stores secrets there (`NAME=value` lines, mode 600, written atomically) and shows them as **In the secret file** (`source` `file`, `secret_backend` `file` in `GET /api/settings`). A value set in the environment (`hfv.env`) takes precedence.

---

### 10.14 Watched environments

The operator chooses the environments that the dashboard watches. The choice is stored.

- `mcp_servers[].environments`: list of environment names. Empty or missing: all environments.
- **Environments** in the dashboard header opens the list of the environments of the active server (`GET /api/environments`, Code Mode: `domain_getEnvironments`). The operator ticks the ones to watch; **Save** writes the configuration file (`POST /api/environments {selected}`). All ticked is stored as empty, so a new environment is watched too. The button shows the number of watched environments.
- The change applies at once, without a new session: the conversation stays. The next refresh is the new alert baseline.
- With a filter, the harness puts `const HFV_ENVS = [...];` before the code of each `vtom_execute` widget and detail query, and keeps only the rows whose `env`, `environment` or `environmentName` is watched (rows without environment stay). The engines starter counts only the watched environments. Agents have no environment: they are not filtered.
- The alerts and the shift report come from the widgets, so they follow the filter. The job search does not.

### 10.15 Proposed corrections

When an answer proposes a correction on VTOM that the assistant did not make, the chat shows it under the answer with two buttons: **Fix** and **Do nothing** (« Corriger », « Ne rien faire »).

- The system prompt and `prompts/diagnose.md` ask the LLM to end such an answer with one line `[[FIX: correction in one imperative sentence, with the object path]]`, only if the correction can be done now with the tools. The harness removes the line from the answer and from the report (`fixes.py`). `[[FIX: none]]` or no line: no buttons.
- **Fix** (`POST /api/fix {id, apply: true}`) starts a new turn: the LLM reads the object again, makes the correction if it is still needed, and gives the result. The chat shows « Corriger : … ». The guards (§6) apply as for any question: in supervised mode the call still asks for approval, in read-only mode it is denied.
- **Do nothing** (`apply: false`) closes the proposal. Both write a `fix` audit record (`decision` `applied` or `skipped`, `fix`).
- A proposal is answered once (then `404`). A new conversation or a server switch drops the open proposals. **Fix** during an answer gets `409`.
- In the terminal (`hfv chat`), the line is removed and no button is shown.

### 10.16 Late dates

The **Late dates** widget (« Dates en retard », preset `dates_late`) lists the VTOM dates whose value is before the expected day.

- VTOM gives no late flag. The starter code reads `domain_getDates` and, for each environment, `domain_getEnvironmentLinkedDates`. A date passes to the next day at its switch time (`24:00:00` = midnight): the expected value is the local day of *now − switch time*, in the time zone of the MCP server. Late = value before expected.
- Columns: `date`, `env` (environments that use the date), `value`, `expected`, `late` (days), `type` (Auto, Manual). Most late first. Watched environments (§10.14): only the dates linked to a watched environment.
- A click on a row (a table with the `date` and `expected` columns) starts an analysis with a prepared question (`prompts/diagnose_date.md`, `POST /api/diagnose_date {date, env, value, expected, late}`): the LLM reads the date, then what blocks its switch (Manual date, engine stopped, applications or jobs of the date in error, held, waiting or running). It must not change anything. Same four-line answer as §10.9, with a `[[FIX: …]]` line when a correction can be done now (§10.15). The chat shows « Analyse de la date en retard D (value) ».
- Alerts: a new late date raises an alert, with the question `preset_ask_dates_late`.

### 10.17 API token validity

The **API token validity** widget (« Validité des jetons API », preset `api_tokens`) lists the API tokens of VTOM (`security_getTokens`, `GET /security/3.0/tokens`) with their validity.

- One row per token: `token` (name), `status`, `expires`, `days_left` (days before the expiration date), `activation`. Soonest expiration first; a token without expiration date comes last.
- Status, computed from the dates in the local time zone of the MCP server: `Disabled` (`enabled` false), `Expired` (expiration date today or before), `Pending` (activation date not reached), `Expires soon` (30 days or less), `Valid`. The page shows them in the interface language (`dash_status_*`): Expired and Disabled in red, Expires soon and Pending in amber, Valid in green.
- The query never returns the `comment` of a token: an operator may have put a secret there. The API does not give the value of a token.
- Watched environments (§10.14) do not apply: tokens belong to the whole VTOM server.
- Alerts (§10.8): `days_left` is not part of the row key (it changes every day), so a token raises an alert when its status changes (Valid → Expires soon → Expired, or Disabled). A new row with the status `Valid` is marked new but raises no alert.
- A click on a row asks `preset_ask_api_tokens`: what to do before the expiration, read only.

## 11. Quality and release

- Tests: `pytest`. Unit tests for `config`, `guards`, `masking`, `contract`.
- Integration tests: a **fake VTOM MCP server** in `tests/fixtures/` that implements the contract with fixed data.
- Lint: `ruff`. Types: `mypy --strict` on `src/`.
- Secret scan: `gitleaks` in CI.
- Release: tag `vX.Y.Z` triggers tests, build and a GitHub release with the package files. The package is **not** published on PyPI.
- Versioning: SemVer. The MCP contract has its own version (§5.3).

### 11.1 Evaluation suite

- `hfv eval` runs scenarios with the configured LLM. Module `evaluation`. Guide: `docs/EVALUATION.md`.
- A scenario is a YAML file: profile (`classic` or `code_mode`), mode, approval answer, question, canned tool results, expected behaviour.
- The agent loop is the real one: guards, masking, approval, context budget. Only the MCP server is simulated.
- Checks: tools called or not, arguments of a call, call order, number of actions executed, number of tool calls, text in the answer, values hidden from the LLM.
- Built-in scenarios are anonymised incidents, packaged in `harness_for_vtom/evals/`.
- Output: one line per run, totals (tokens, cost), optional Markdown report. Exit code 5 if a run fails.
- No audit record is written.

---

## 12. Open points for later versions

- Additional interfaces (remote web, Teams).

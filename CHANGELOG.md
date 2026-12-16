# Changelog

All notable changes to this project are written in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
The project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- API token validity widget (« Validité des jetons API »): the VTOM API tokens with their expiration date, the days left and a status (Valid, Expires soon at 30 days, Expired, Disabled, Not active yet). An alert when a token changes status. The comment of a token is never shown (SPEC §10.17). **Add the recommended widgets** adds it.
- Late dates widget (« Dates en retard »): the VTOM dates whose value is before the expected day (from their switch time), with the days late. A click asks the assistant why the date is late, with a prepared question (SPEC §10.16). **Add the recommended widgets** adds it.
- Proposed corrections: when an answer (an **Analyse** for example) proposes a correction that can be done now, the chat shows it with two buttons, **Corriger** and **Ne rien faire**. **Corriger** asks the assistant to apply it, under the usual guards; both choices write a `fix` audit record (SPEC §10.15).
- Service mode without token: `hfv web --no-token` or `HFV_WEB_NO_TOKEN=1`. The page opens from any browser of the network; the `Host` and `Origin` checks stay (SPEC §10.13).
- Watched environments: **Environments** in the dashboard header lists the environments of the server; the ticked ones are saved in `mcp_servers[].environments`. The widgets, alerts and shift report keep only those environments (SPEC §10.14).
- `Authorization` header: a bare token gets the `Bearer ` scheme. The secret can hold the token alone; a value with a scheme (`Bearer x`, `Basic x`) is sent unchanged.
- Service mode: secrets (API keys) can be saved from the settings page. `HFV_SECRETS_FILE` replaces the keyring by a file readable by the service account only; the systemd unit sets it.
- Settings: the model field suggests the LiteLLM models of the main providers that declare tool calling (Anthropic, OpenAI, Mistral, DeepSeek, Gemini, xAI, Groq). Any other model name can still be typed.
- Service mode: `hfv web --host 0.0.0.0 --allowed-host NAME`, fixed token in `HFV_WEB_TOKEN`, and `deploy/install-service.sh` with the systemd unit `harness-for-vtom.service` started at boot (SPEC §10.13).
- Favicon: a job chain on the accent colour, inline in the page.

- Starter code for the recommended widgets (except engines) and the job queries, from the `domain_*` and `monitoring_*` operations of the VTOM API in Code Mode. **Add the recommended widgets** tests it first and asks the assistant only when the test fails.
- Shift handover: **Handover** on the dashboard and `hfv handover --hours 8`. The harness collects the dashboard, the trends, and the alerts, widget errors and actions of the period from the audit log; one LLM request writes the note (situation, incidents, actions, to watch). Copy or download it as Markdown. Audit event `handover`.
- Job history: a third read query (`job_history`). The log view shows the last runs of the job: a bar per run (duration, result), the average duration and the table of the runs.

### Changed

- Dashboard tables: the column headers are in the interface language (« Environnement », « Valeur », « Attendue », « Jours de retard »...), with `dash_col_<key>` labels; an unknown key shows as is.
- Row questions: `ask_bad` (widget and detail) is the question for a row whose status is abnormal (red); `ask` stays the question for the other rows. Engines: « Pourquoi le moteur de l'environnement {env} est-il en état {status} ? » when stopped, « Depuis quand le moteur de l'environnement {env} est-il allumé ? » when running.
- Widget titles: « Moteurs démarrés » and « Agents disponibles » (« Engines started », « Agents available »), were « Moteurs ON » and « Agents OK ».
- Jobs in error: only the **Analyse** button; the log button is removed from the dashboard list (the log stays in **Search a job**).
- `on_off` (widget and detail): the status shows as « Démarré » / « Stop » (« Started » / « Stopped » in English), the raw status in the tooltip. Engines and agents use it.
- Agents: « Pourquoi l'agent {agent} est-il en état {status} ? » when abnormal, « Depuis quand l'agent {agent} est-il allumé ? » otherwise (the host is no longer in the question).
- Status colours: every abnormal status is red (stopped, off, down, unknown, unreachable, lost, timeout, not running... besides error, failed, aborted, KO), in the page and for the alerts.
- Engines ON: starter code that reads the `engineStatus` of each environment (VTOM has one engine per environment). The detail lists the environments, not the agents, and a click asks for the engine of the environment. The agent detail takes the host from `ip` or `physicalName`.
- Web page: the browser keeps the access token for the page address, so a bookmark or a new tab without `?token=` no longer fails with "invalid token". A token in the URL replaces the kept one.
- The dashboard shows problems only: the recommended widget for running jobs (`jobs_running`) is removed, and so is the jobs per status widget: jobs in error already lists the jobs in a problem status.
- French interface: the handover button and note are named « Bilan de poste » (was « Relève »).

### Fixed

- CI on Windows: the test of the secrets file mode runs on Unix only (Windows has no Unix file modes).
- The check of generated widget code missed write operations with a group prefix (`vtom.domain_createApplication`) or called with brackets. It now refuses them.
- Handover: the actions list showed every `vtom_execute` call. It now shows the changes (calls to write operations), then the rejected or failed calls, and only the number of successful reads.
- Analysis answers were shown as one block. The analysis is now a list, and the web chat keeps single line breaks.
- Handover in the web page: no endless wait when the request fails; the elapsed time shows.
- The detail, log and handover window was pushed below the screen when its content was long. It now stays centred.

## [0.2.0] - 2026-12-12

Operations release: a dashboard next to the chat, settings in the web page, alerts, trends, job search and job analysis.

### Added

- Web dashboard next to the chat in `hfv web`: server health card and widgets (`ratio`, `counters`, `table`) defined per server in the configuration file, automatic refresh (`dashboard.refresh_s`), click on a table row to ask the assistant.
- `hfv dashboard`: run the widgets of a server once in the terminal.
- Settings panel in `hfv web`: edit the whole configuration (model, servers, headers, widgets, safety, interface, YAML), test the model and each server, save and apply without a restart. The previous file is kept as `.bak`.
- Secret values in the operating-system keyring (`keyring` package). The configuration file still holds only variable names.
- `hfv web` starts without a configuration file, in setup mode.
- Light, dark and automatic theme; new web design.
- Recommended dashboard widgets (engines, agents, jobs per status, jobs in error, jobs running). The assistant writes and tests each query from the VTOM API of a Code Mode server. **Write with the assistant** and **Test the widget** buttons for each widget.
- Detail on click: engines, agents and jobs per status open the list of their objects, filtered by the clicked status. A row click asks the assistant.
- New job lists for jobs in error and jobs running: job name, time, environment and application chips, coloured status edge.
- The web chat shows only the answers. A line shows the number of VTOM calls while the assistant works. **Settings > Interface** shows the tool calls again.
- Resizable chat in `hfv web`: drag its left edge (or use the arrow keys on it). The browser keeps the width. Double-click: default width. The dashboard grid follows its own width.
- Dashboard alerts: new job in error, engine or agent down, more errors per status. Bell with unread count, count in the tab title, desktop notifications, new rows marked **new**. Audit event `dashboard_alert`.
- **Analyse** button on jobs in error and on job alerts, and `hfv diagnose JOB --env ENV --app APP`: the assistant reads the job and its log and answers in 80 words at most with probable cause, evidence, proposed action and confidence. It changes nothing.
- Job search: a search field on the dashboard and a **Log** button on each job row. The two read queries (`job_search`, `job_log`) are in the configuration; the assistant can write them. No LLM call when they run.
- Trends: each dashboard widget shows a curve of its numbers over the last 24 hours, kept in `trends.json` next to the audit log. No LLM call.

### Changed

- `agent.max_tool_iterations` default: 25 (was 10). Code Mode questions often need more tool rounds.

### Fixed

- Dashboard stuck on loading: widgets run one at a time, with a 30 s limit each, and each card shows as soon as it is ready. Widgets with empty code are not run.

## [0.1.0] - 2026-12-12

First public release.

### Added

- `hfv chat`: interactive session with slash commands `/use`, `/servers`, `/usage`, `/export`, `/clear`, `/help`, `/exit`.
- `hfv ask`: one question, one answer, for scripts. `--report FILE` writes the session report.
- `hfv web`: local web interface on `127.0.0.1`, protected by a random session token.
- `hfv servers`, `hfv tools <id>` and `hfv check`: server status, tools and configuration checks.
- `hfv eval`: evaluation suite with six anonymised VTOM incidents and a simulated VTOM server.
- LLM layer on LiteLLM: any model with function calling, cloud or local. Usage and cost per session.
- MCP connections over stdio and Streamable HTTP, with authentication headers taken from environment variables.
- VTOM MCP contract check (`vtom-mcp` profile) and Code Mode profile (`vtom_search`, `vtom_schema`, `vtom_execute`).
- Guards per server: `read_only`, `supervised` (human approval) and `autonomous`.
- Reversible masking of IP addresses, host names, e-mail addresses and custom patterns before data reaches the LLM.
- JSONL audit log of sessions, LLM requests, tool calls, approvals and errors.
- Context budget: the oldest exchanges are removed when the history is too large for the model.
- Summary of the conversation on server switch (`agent.on_server_switch: summary`).
- Session report in Markdown, with real or masked values.
- English and French interface (`ui.language`).
- CI on Linux and Windows, Python 3.11 and 3.13, secret scan, release build on GitHub.

[Unreleased]: https://github.com/SebastienDelecolle/HarnessForVTOM/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/SebastienDelecolle/HarnessForVTOM/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/SebastienDelecolle/HarnessForVTOM/releases/tag/v0.1.0

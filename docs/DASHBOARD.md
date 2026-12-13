# Web dashboard

`hfv web` shows a VTOM dashboard on the left and the assistant on the right.
The dashboard of the active server refreshes every `dashboard.refresh_s` seconds (default 60).

> **WARNING:** widget queries run without approval, in every mode, also `read_only`.
> Write queries that **only read** VTOM data. The harness cannot check JavaScript code.

## Widget kinds

| Kind | Data that the query returns | Example |
|---|---|---|
| `ratio` | `{"value": N, "total": M}` | Engines ON / engines, agents OK / agents |
| `counters` | `{"OK": 412, "ERROR": 3}` or `[{"status": "OK", "count": 412}]` | Jobs per status |
| `table` | `[{"job": "BACKUP_DB", "status": "ERROR"}, ...]` | Jobs in error |

Colours: abnormal status names show in red (`error`, `ko`, `fail`, `abort`, `stop`, `off`, `down`, `unknown`, `unreachable`, `lost`, `timeout`, `not running`...); `running`, `en cours` in blue;
`waiting`, `hold`, `suspendu` in orange; `ok`, `terminé`, `on` in green.

## Recommended widgets

In `hfv web`, open **Settings > Dashboard**, then click **Add the recommended widgets**.

1. The harness adds the missing widgets: engines ON, agents OK, errors per status, jobs in error. The dashboard shows problems only.
2. For each widget, the harness tests its starter code (operations `monitoring_getDomainJobsStatus`, `monitoring_getAgentsStatus`...). If the test fails, or if the widget has no starter code (engines ON), the assistant searches the VTOM API (`vtom_search`, `vtom_schema`) and writes the query.
3. The harness runs the query once and checks the result. On an error, the assistant fixes the query (3 attempts at most).
4. Read the code of each widget. Each widget shows a preview of its result.
5. Click **Save and apply**.

> **WARNING:** read the generated code before you save. The harness refuses calls to operations named like a change
> (`update...`, `delete...`, `run...`, `hold...`), but only the token rights fully stop a change.

**Write with the assistant** writes the query of one widget, also a custom widget: give it a clear title and, for a table, the columns.
**Test the widget** runs the current query once. Code Mode servers only.

## Alerts

Check **Alert on a change** on a widget (**Settings > Dashboard**), or add `alert: true` to it.

| Kind | Alert when |
|---|---|
| `table` | a row appears (a new job in error) |
| `ratio` | the value goes down (an engine or an agent stops) |
| `counters` | the count of an error label goes up |

- The bell in the top bar counts the unread alerts. The tab title shows the same number.
- Click the bell to see the alerts. Click an alert about a job to ask the assistant about it.
- Check **Desktop notifications** in the alert list to see alerts outside the browser. Allow the notifications when the browser asks.
- New rows show **new** until the next refresh.
- The first refresh after the start only reads the current state: it gives no alert.

## Trends

Each widget shows a curve of the last 24 hours.

- The caption gives the change since the oldest point, for example **+3 since 15:03**.
- Move the pointer over the curve to read the time and the values.
- `counters` widgets draw the statuses to watch, not the finished jobs.
- The history is in `trends.json`, in the folder of the audit log. Delete the file to clear it.

## Job search

Type a part of a job name in **Search a job** and press **Enter**. The results open in a list. **Log** shows the last runs of a job (duration and result of each run) and the log of the last run. The error lines are in red.

Write the three queries in **Settings > Dashboard > Job search**, or click **Write with the assistant**. In the code, write `$QUERY`, `$ENV`, `$APP` and `$JOB` where a value goes:

```yaml
job_search:
  arguments:
    code: |
      const jobs = await vtom.listJobs();          // use the names of your API
      const q = $QUERY.toLowerCase();
      return jobs.filter(j => j.name.toLowerCase().includes(q))
                 .map(j => ({env: j.environment, app: j.application, job: j.name, status: j.status}));
job_log:
  arguments:
    code: |
      return await vtom.getJobLog($ENV, $APP, $JOB);  // use the names of your API
job_history:
  arguments:
    code: |
      const runs = await vtom.getJobRuns($ENV, $APP, $JOB);  // use the names of your API
      return runs.slice(0, 20).map(r => ({start: r.start, end: r.end, status: r.status, exit: r.returnCode}));
```

The harness puts each value in the code as a JavaScript string. The search field shows only when `job_search` is set.

## Shift handover

Click **Handover**, choose the period, then click **Write the note**. The note gives the situation, the incidents, the actions on VTOM and the points to watch, then the raw lists. Click **Copy** or **Download (.md)**.

In the terminal:

```bash
hfv handover --hours 8 -o handover.md
```

## Detail on click

A click on **Engines ON**, **Agents OK** or **Jobs per status** opens the list of the objects behind the numbers.

- **Jobs per status**: click a status in the legend, or a bar segment, to see only the jobs with this status.
- Type in **Filter** to search the list.
- Click a row to put a question about this object in the chat.

The list comes from the `detail` query of the widget:

```yaml
      - id: job_status
        title: "Jobs par statut"
        kind: counters
        tool: vtom_execute
        arguments: { code: "..." }
        detail:
          arguments:
            code: |
              const jobs = await vtom.listJobs();
              return jobs.map(j => ({ env: j.environment, app: j.application, job: j.name, status: j.status }));
          columns: [env, app, job, status]
          filter_key: status          # compared to the clicked label: use the same status names
          ask: "Donne-moi le détail du job {job} de l'application {app} en {env}."
          ask_bad: "Pourquoi le job {job} de l'application {app} en {env} est-il en état {status} ?"
```

`ask_bad` (optional) is the question for a row whose status is abnormal (shown in red); the other rows use `ask`.

**Write with the assistant** writes the widget query, then the detail query. Without a detail query, a click asks the assistant.

## Configuration

Add widgets in **Settings > Dashboard** in `hfv web`, or add a `dashboard` list to a server in the configuration file:

```yaml
mcp_servers:
  - id: vtom_prod
    label: "VTOM Production"
    transport: http
    url: http://192.168.1.103:3000/mcp
    headers_env:
      Authorization: HFV_VTOM_PROD_AUTH
    mode: supervised
    dashboard:
      - id: engines                 # unique in the server, [a-z0-9_]
        title: "Moteurs ON"
        kind: ratio
        tool: vtom_execute          # Code Mode; a classic server uses its read tools
        arguments:
          code: |
            const engines = await vtom.listEngines();
            return { value: engines.filter(e => e.status === "ON").length, total: engines.length };
      - id: jobs_in_error
        title: "Jobs en erreur"
        kind: table
        tool: vtom_execute
        arguments:
          code: |
            const jobs = await vtom.listJobs({ status: "ERROR" });
            return jobs.map(j => ({ env: j.environment, app: j.application, job: j.name }));
        path: null                  # optional: dotted path to the data, e.g. result.items
        columns: [env, app, job]    # optional: keys to show
        ask: "Pourquoi le job {job} de l'application {app} en {env} est-il en erreur ?"
        max_rows: 50

dashboard:
  refresh_s: 60
```

The operation names above (`listEngines`, `listJobs`) are **examples**. Use the names of your VTOM API.

## Write the queries with the assistant

1. Start `hfv chat` on the server.
2. Ask, for example: *Écris le code vtom_execute qui retourne `{ value, total }` : le nombre de moteurs ON et le nombre total de moteurs. Exécute-le pour vérifier.*
3. The assistant searches the API (`vtom_search`, `vtom_schema`), then runs the code. Approve the call if the mode asks for it.
4. Copy the code that works into the `code` field of the widget.
5. Check every widget in the terminal:
   ```bash
   hfv dashboard --server vtom_prod
   ```
6. Fix each widget marked `error`, then start `hfv web`.

Suggested widgets: engines ON / total (`ratio`), agents OK / total (`ratio`), errors per status (`counters`),
jobs in error (`table` with `ask`).

"""Starter code for the recommended widgets and the job queries (SPEC §10.7, §10.11).

The code uses the operations of the VTOM MCP server in Code Mode (domain_* and
monitoring_* operations of the VTOM API). It only reads. The field names of the
results can differ between versions, so the code accepts several names.

The settings page puts this code in an empty widget and tests it. If the test fails,
the assistant writes the query instead. VTOM has one engine per environment: the
engine widgets read the engineStatus of each environment."""

from __future__ import annotations

# Shared helpers, copied at the start of each snippet (each query runs alone).
_HELPERS = """\
const pick = (o, ...keys) => {
  for (const k of keys) if (o && o[k] !== undefined && o[k] !== null && o[k] !== "") return o[k];
  return "";
};
const list = (r) => Array.isArray(r) ? r
  : (r && (r.items || r.data || r.results || r.jobs || r.agents || r.logs)) || [];
const job = (j) => ({
  env: String(pick(j, "environment", "env", "environmentName")),
  app: String(pick(j, "application", "app", "applicationName")),
  job: String(pick(j, "job", "name", "jobName")),
  status: String(pick(j, "status", "state") || "Unknown"),
});
"""

_JOBS = "const jobs = list(await vtom.monitoring_getDomainJobsStatus({}));\n"
_SINCE = 'pick(j, "lastEnd", "endDate", "end", "lastRunEnd", "beginDate", "date")'

# Job statuses that are problems: the dashboard shows problems only.
_PROBLEM = r"/err|fail|abort|ko/i"

_ENGINE_ON = r"/^(on|up|run|running|start|started|active|ok)/i"

# One engine per environment: its status is engineStatus.
_ENGINES = """\
const watch = typeof HFV_ENVS === "undefined" ? [] : HFV_ENVS;
const envs = list(await vtom.domain_getEnvironments({}))
  .map((e) => String(typeof e === "string" ? e : pick(e, "name", "environment")))
  .filter((n) => n && (!watch.length || watch.includes(n)));
const engines = await Promise.all(envs.map(async (env) => {
  let s = {};
  try { s = await vtom.monitoring_getEnvironmentStatus({environment: env}); } catch (e) { s = {}; }
  return {env, status: String(pick(s, "engineStatus", "status", "state") || "Unknown")};
}));
"""

_AGENT_OK = r"/^(ok|up|on|running|started|connected|active|available|alive)/i"

# Names of all the environments, for the environment filter of the dashboard.
ENVIRONMENTS = """\
const r = await vtom.domain_getEnvironments({});
const a = Array.isArray(r) ? r : (r && (r.items || r.data || r.results)) || [];
return a.map((e) => typeof e === "string" ? e : (e && (e.name || e.environment)) || "")
  .filter((n) => n).sort();
"""

# Late dates: VTOM gives no late flag, so the code compares the value of each date with
# the expected day. A date passes to the next day at its switch time (24:00 = midnight):
# the expected value is the local day of (now - switch time). HFV_NOW: tests only.
_DATES_LATE = """\
const watch = typeof HFV_ENVS === "undefined" ? [] : HFV_ENVS;
const now = typeof HFV_NOW === "undefined" ? new Date() : new Date(HFV_NOW);
const pad = (n) => String(n).padStart(2, "0");
const day = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const iso = (v) => {
  const s = String(v || "");
  let m = s.match(/^(\\d{4})-(\\d{2})-(\\d{2})/);
  if (m) return `${m[1]}-${m[2]}-${m[3]}`;
  m = s.match(/^(\\d{2})\\/(\\d{2})\\/(\\d{4})/);
  return m ? `${m[3]}-${m[2]}-${m[1]}` : "";
};
const seconds = (t) => {
  const [h, m, s] = String(t || "24:00:00").split(":").map((x) => Number(x) || 0);
  return (h * 3600 + m * 60 + s) % 86400;
};
const envs = list(await vtom.domain_getEnvironments({}))
  .map((e) => String(typeof e === "string" ? e : pick(e, "name", "environment")))
  .filter((n) => n);
const usedBy = {};
for (const env of envs) {
  let linked = [];
  try { linked = list(await vtom.domain_getEnvironmentLinkedDates({environment: env})); }
  catch (e) { linked = []; }
  for (const d of linked) {
    const name = String(typeof d === "string" ? d : pick(d, "name", "date"));
    (usedBy[name] = usedBy[name] || []).push(env);
  }
}
const rows = [];
for (const d of list(await vtom.domain_getDates({}))) {
  const name = String(pick(d, "name", "date"));
  const value = iso(pick(d, "value", "currentValue", "date"));
  if (!name || !value) continue;
  const where = usedBy[name] || [];
  if (watch.length && !where.some((e) => watch.includes(e))) continue;
  const expected = day(new Date(now.getTime() - seconds(pick(d, "switchTime")) * 1000));
  const late = Math.round((Date.parse(expected) - Date.parse(value)) / 86400000);
  if (late > 0) rows.push({date: name, env: where.join(", "), value, expected, late,
    type: String(pick(d, "type", "mode"))});
}
return rows.sort((a, b) => b.late - a.late || a.date.localeCompare(b.date));
"""

# API tokens: validity from the activation and expiration dates (SPEC §10.17). The
# comment of a token is never returned: it can hold a secret. HFV_NOW: tests only.
_API_TOKENS = """\
const now = typeof HFV_NOW === "undefined" ? new Date() : new Date(HFV_NOW);
const SOON = 30;
const pad = (n) => String(n).padStart(2, "0");
const today = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
const iso = (v) => {
  const s = String(v || "");
  let m = s.match(/^(\\d{4})-(\\d{2})-(\\d{2})/);
  if (m) return `${m[1]}-${m[2]}-${m[3]}`;
  m = s.match(/^(\\d{2})\\/(\\d{2})\\/(\\d{4})/);
  return m ? `${m[3]}-${m[2]}-${m[1]}` : "";
};
const days = (a, b) => Math.round((Date.parse(a) - Date.parse(b)) / 86400000);
const rows = list(await vtom.security_getTokens({})).map((t) => {
  const expires = iso(pick(t, "expirationDate", "expiration", "expires", "endDate"));
  const activation = iso(pick(t, "activationDate", "activation", "startDate"));
  const left = expires ? days(expires, today) : "";
  const enabled = !(t && (t.enabled === false || String(t.enabled) === "false"));
  const status = !enabled ? "Disabled"
    : expires && left <= 0 ? "Expired"
    : activation && days(activation, today) > 0 ? "Pending"
    : expires && left <= SOON ? "Expires soon"
    : "Valid";
  return {token: String(pick(t, "name", "token")), status, expires, days_left: left, activation};
});
const order = (r) => r.days_left === "" ? Infinity : r.days_left;
return rows.sort((a, b) => order(a) - order(b) || a.token.localeCompare(b.token));
"""

STARTERS: dict[str, str] = {
    "api_tokens": _HELPERS + _API_TOKENS,
    "dates_late": _HELPERS + _DATES_LATE,
    "engines": _HELPERS
    + _ENGINES
    + f"""\
const on = engines.filter((e) => {_ENGINE_ON}.test(e.status));
return {{value: on.length, total: engines.length}};
""",
    "engines.detail": _HELPERS + _ENGINES + "return engines;\n",
    "jobs_error": _HELPERS
    + _JOBS
    + f"""\
return jobs
  .filter((j) => {_PROBLEM}.test(job(j).status))
  .map((j) => ({{...job(j), since: String({_SINCE})}}));
""",
    "agents": _HELPERS
    + f"""\
const agents = list(await vtom.monitoring_getAgentsStatus({{}}));
const ok = agents.filter((a) => {_AGENT_OK}.test(String(pick(a, "status", "state"))));
return {{value: ok.length, total: agents.length}};
""",
    "agents.detail": _HELPERS
    + """\
const agents = list(await vtom.monitoring_getAgentsStatus({}));
return agents.map((a) => ({
  agent: String(pick(a, "name", "agent", "agentName")),
  host: String(pick(a, "host", "hostname", "address", "ip", "physicalName")),
  status: String(pick(a, "status", "state")),
  version: String(pick(a, "version")),
}));
""",
    "job_search": _HELPERS
    + _JOBS
    + f"""\
const q = $QUERY.toLowerCase();
return jobs
  .filter((j) => job(j).job.toLowerCase().includes(q))
  .slice(0, 200)
  .map((j) => ({{...job(j), last: String({_SINCE})}}));
""",
    "job_log": """\
const a = {environment: $ENV, application: $APP, job: $JOB};
const parts = [];
for (const logtype of ["stdout", "stderr"]) {
  try {
    const l = await vtom.monitoring_getJobLastLog({...a, logtype});
    const text = typeof l === "string" ? l
      : (l && (l.content || l.log || l.text || l.data)) || JSON.stringify(l);
    if (text && text !== '""') parts.push(`--- ${logtype} ---\\n${text}`);
  } catch (e) {
    parts.push(`--- ${logtype}: ${e && e.message ? e.message : e}`);
  }
}
return parts.join("\\n");
""",
    "job_history": _HELPERS
    + """\
const logs = list(await vtom.monitoring_getJobLogs({environment: $ENV, application: $APP,
  job: $JOB}));
// A log id like 261212-085334 is the start time: yyMMdd-HHmmss.
const fromId = (id) => {
  const m = String(id || "").match(/^(\\d{2})(\\d{2})(\\d{2})-(\\d{2})(\\d{2})(\\d{2})$/);
  return m ? `20${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}` : "";
};
return logs.slice(0, 20).map((l) => ({
  start: String(pick(l, "beginDate", "startDate", "start", "date")
    || fromId(pick(l, "logid", "id"))),
  end: String(pick(l, "endDate", "end")),
  duration: pick(l, "duration"),
  status: String(pick(l, "status", "result", "state")),
  exit: String(pick(l, "returnCode", "exitCode", "code")),
}));
""",
}


def starter(key: str) -> str:
    """The starter code of a widget id, "<id>.detail" or a job query, or ""."""
    return STARTERS.get(key, "")

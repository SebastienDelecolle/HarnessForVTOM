Diagnose the VTOM job {job} of application {app} in environment {env}. Its last run failed.

Steps:
1. Read the definition and the current status of the job.
2. Read the log of the last run (output and errors). Read the end of the log first.
3. If the log is not enough, check the related objects: agent or host, queue, resources, dependencies, previous runs.

Rules:
- Only read. Do not run, rerun, hold, release or change anything.
- Do not guess. If a fact is missing, say what is missing.
- Answer in {language}, in Markdown, with these four short sections:

**{cause}**: one or two sentences.
**{evidence}**: the log lines or facts that show it, quoted briefly.
**{action}**: what the operator should do, step by step. Say if a rerun is safe now.
**{confidence}**: high, medium or low, with the reason in a few words.

Diagnose the VTOM job {job} of application {app} in environment {env}. Its last run failed.

Steps:
1. Read the status of the job and the end of the log of the last run.
2. Only if the log is not enough, check the related objects: agent, queue, resources, dependencies.
3. Stop reading as soon as the cause is clear.

Rules:
- Only read. Do not run, rerun, hold, release or change anything.
- Do not guess. If a fact is missing, say it in a few words.
- Be concise: 80 words at most in total. No introduction, no conclusion, no restatement of the question.
- Answer in {language}, in Markdown, with exactly this list of four items, one item per line:

- **{cause}**: one short sentence.
- **{evidence}**: one log line or fact, quoted, cut to the useful part.
- **{action}**: at most three short steps. Say if a rerun is safe now.
- **{confidence}**: high, medium or low, with the reason in five words at most.

If a correction can be done now with the tools, add after the list the line
[[FIX: the correction in one short imperative sentence, in {language}, with the job path]].
Do not count this line in the 80 words. Without a safe correction, do not add it.

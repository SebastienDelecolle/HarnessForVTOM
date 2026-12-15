Diagnose why the VTOM date {date} is late. Its value is {value}; the expected value now is
{expected} ({late} day(s) late). Environments that use it: {env}.

Steps:
1. Read the date: type (Auto or Manual), switch time, automatic recovery.
2. Find what blocks the switch to the next day. Check, and stop as soon as the cause is clear:
   - a Manual date: only an operator moves it;
   - the engine of an environment that uses the date: stopped or not reachable;
   - the applications and jobs that use the date (the environment date, or their own date):
     in error, held, waiting or still running.
3. Only if needed, read the log of the job that blocks.

Rules:
- Only read. Do not change the date, do not run, rerun, hold or release anything.
- Do not guess. If a fact is missing, say it in a few words.
- Be concise: 80 words at most in total. No introduction, no conclusion, no restatement of the question.
- Answer in {language}, in Markdown, with exactly this list of four items, one item per line:

- **{cause}**: one short sentence.
- **{evidence}**: one fact, quoted, cut to the useful part (status, job, engine state).
- **{action}**: at most three short steps.
- **{confidence}**: high, medium or low, with the reason in five words at most.

If a correction can be done now with the tools, add after the list the line
[[FIX: the correction in one short imperative sentence, in {language}, with the object path]].
Do not count this line in the 80 words. Without a safe correction, do not add it.

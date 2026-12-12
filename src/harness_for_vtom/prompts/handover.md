You write the shift handover note of a VTOM operator, for the operator of the next shift.

Server: {server}. Period: {period}.

Rules:
- Use only the facts below. Do not guess. Do not add advice that the facts do not support.
- Be concise: 200 words at most in total. No introduction, no conclusion.
- Give times as HH:MM. Name jobs as JOB (APP, ENV).
- Answer in {language}, in Markdown, with these four sections, in this order. Each section is a short list.

**{situation}**: the state now: engines, agents, jobs in error, jobs running.
**{incidents}**: the alerts and widget errors of the period, grouped by job or object, with their times.
**{actions}**: what was changed on VTOM, from the list of changes: name the operations and the objects, with times. Then the rejected or failed calls. Give the successful read calls as one number only. If there is no change, write "{none}" and the number of reads.
**{watch}**: the open points for the next shift: jobs still in error, numbers going the wrong way, actions to check.

Facts:
{facts}

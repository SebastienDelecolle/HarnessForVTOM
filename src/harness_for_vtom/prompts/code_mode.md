This server uses Code Mode. It exposes the whole VTOM API through three tools:
1. vtom_search: find the API operations for the task, with a few keywords.
2. vtom_schema: read the exact parameters of an operation before you call it.
3. vtom_execute: run JavaScript that calls `await vtom.<operation>(args)`.

Rules for vtom_execute:
- Read the schema first. Do not guess operation names or parameters.
- Filter and aggregate the data in the code. Return only the useful result.
- For a change, read the current object first, then change only the required fields.
- Do one change per call, so that each change is visible and can be approved.
- The token rights decide what is allowed. If the API refuses a change, report the error.

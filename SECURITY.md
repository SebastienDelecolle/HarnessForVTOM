# Security policy

## Reporting a vulnerability

Do not open a public issue for a security problem.
Use GitHub **private vulnerability reporting** (Security tab > Report a vulnerability).

## Scope

- Bypass of guards (an action tool runs without approval in `supervised`, or at all in `read_only`).
- Secret leakage (API keys or MCP headers in logs, audit files, or LLM requests).
- Masking failures that send a configured sensitive pattern to the LLM.

## Rules for contributors

- Never commit real host names, IPs, job logs or credentials. Anonymise test data.
- CI runs `gitleaks` on every push and pull request.

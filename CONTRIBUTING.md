# Contributing

1. Read [docs/SPEC.md](docs/SPEC.md).
2. Open an issue before a large change.
3. Install: `uv sync`.
4. Run before every pull request:
   - `uv run pytest`
   - `uv run ruff check .`
   - `uv run ruff format --check .`
   - `uv run mypy`
5. Keep module boundaries (SPEC §2.1): only `llm.py` imports `litellm`, only `mcp_manager.py` imports `mcp`.
6. Use English for code, comments, commits and documentation.
7. Never commit real VTOM data. See [SECURITY.md](SECURITY.md).

By contributing, you agree that your contribution is licensed under Apache 2.0.

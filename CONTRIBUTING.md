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

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request:

- `ruff check`, `ruff format --check`, `mypy` and `pytest` on Linux and Windows, Python 3.11 and 3.13.
- `gitleaks` secret scan on the full history.

## Release

One-time setup (repository owner):

1. On PyPI, add a **trusted publisher** for the project `harness-for-vtom`: owner `SebastienDelecolle`, repository `HarnessForVTOM`, workflow `release.yml`, environment `pypi`.
2. On GitHub, create the environment `pypi` (Settings, Environments).

For each release:

1. Set the version: `uv version X.Y.Z`.
2. Commit, merge to `main`, then tag: `git tag vX.Y.Z` and `git push origin vX.Y.Z`.
3. `.github/workflows/release.yml` checks that the tag matches the version, runs the tests, builds and publishes to PyPI.

By contributing, you agree that your contribution is licensed under Apache 2.0.

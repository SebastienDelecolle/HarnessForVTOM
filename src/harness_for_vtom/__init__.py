"""Harness for VTOM: LLM-agnostic CLI agent for VTOM MCP servers.

Not affiliated with Absyss. "Visual TOM" and "VTOM" are trademarks of Absyss.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("harness-for-vtom")  # single source: pyproject.toml
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"

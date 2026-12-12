"""Reversible masking of sensitive values (SPEC §7)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .config import MaskingConfig

BUILTIN_PATTERNS: dict[str, tuple[str, str]] = {
    # name: (regex, placeholder type)
    "email": (r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "EMAIL"),
    "ipv4": (r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b", "IP"),
    "ipv6": (r"\b(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{1,4}\b", "IP"),
    "hostname_fqdn": (
        r"\b(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.){2,}[A-Za-z]{2,}\b",
        "HOST",
    ),
}

_PLACEHOLDER_RE = re.compile(r"<[A-Z][A-Z0-9_]*_\d+>")


@dataclass
class Masker:
    """Session-scoped reversible masker. One instance per session and server."""

    rules: list[tuple[re.Pattern[str], str]]
    enabled: bool = True
    _forward: dict[str, str] = field(default_factory=dict)
    _reverse: dict[str, str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_config(cls, config: MaskingConfig) -> Masker:
        rules: list[tuple[re.Pattern[str], str]] = []
        for rule in config.custom:  # custom rules first (SPEC §7.2)
            rules.append((re.compile(rule.pattern), rule.placeholder))
        for name in config.builtin:
            pattern, placeholder = BUILTIN_PATTERNS[name]
            rules.append((re.compile(pattern), placeholder))
        return cls(rules=rules, enabled=config.enabled)

    def reset(self) -> None:
        self._forward.clear()
        self._reverse.clear()
        self._counters.clear()

    def _placeholder_for(self, value: str, kind: str) -> str:
        existing = self._forward.get(value)
        if existing is not None:
            return existing
        n = self._counters.get(kind, 0) + 1
        self._counters[kind] = n
        token = f"<{kind}_{n}>"
        self._forward[value] = token
        self._reverse[token] = value
        return token

    def mask(self, text: str) -> str:
        if not self.enabled or not text:
            return text
        # Collect all matches, then keep the longest non-overlapping ones.
        spans: list[tuple[int, int, str]] = []
        for regex, kind in self.rules:
            for m in regex.finditer(text):
                if m.group(0) and not _PLACEHOLDER_RE.fullmatch(m.group(0)):
                    spans.append((m.start(), m.end(), kind))
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
        out: list[str] = []
        pos = 0
        for start, end, kind in spans:
            if start < pos:
                continue
            out.append(text[pos:start])
            out.append(self._placeholder_for(text[start:end], kind))
            pos = end
        out.append(text[pos:])
        return "".join(out)

    def unmask(self, text: str) -> str:
        if not self._reverse or not text:
            return text
        return _PLACEHOLDER_RE.sub(lambda m: self._reverse.get(m.group(0), m.group(0)), text)

    def unmask_obj(self, obj: Any) -> Any:
        """Unmask strings inside nested tool-call arguments."""
        if isinstance(obj, str):
            return self.unmask(obj)
        if isinstance(obj, list):
            return [self.unmask_obj(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.unmask_obj(v) for k, v in obj.items()}
        return obj

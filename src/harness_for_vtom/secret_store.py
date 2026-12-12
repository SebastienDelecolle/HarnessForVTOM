"""Secrets in the operating-system keyring (SPEC §3.2).

The configuration file holds only environment variable NAMES. A value can come from
the environment, or from the keyring: Windows Credential Manager, macOS Keychain or
Secret Service on Linux. The web settings page writes values to the keyring only."""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import Iterable

SERVICE = "harness-for-vtom"

log = logging.getLogger(__name__)


def available() -> bool:
    """True if a usable keyring backend exists on this computer."""
    try:
        import keyring
        from keyring.backends import fail

        return not isinstance(keyring.get_keyring(), fail.Keyring)
    except Exception:
        return False


def get(name: str) -> str | None:
    if not available():
        return None
    try:
        import keyring

        value: str | None = keyring.get_password(SERVICE, name)
        return value
    except Exception as exc:
        log.warning("keyring read failed for %s: %s", name, type(exc).__name__)
        return None


def set_secret(name: str, value: str) -> None:
    """Store a value. An empty value deletes the entry. Raise RuntimeError on failure."""
    if not available():
        raise RuntimeError("no keyring is available on this computer")
    import keyring
    from keyring.errors import PasswordDeleteError

    try:
        if value:
            keyring.set_password(SERVICE, name, value)
            os.environ[name] = value
        else:
            with contextlib.suppress(PasswordDeleteError):
                keyring.delete_password(SERVICE, name)
            os.environ.pop(name, None)
    except Exception as exc:
        raise RuntimeError(f"keyring error: {type(exc).__name__}") from None


def source(name: str) -> str | None:
    """Where the value of a variable comes from: "env", "keyring" or None (missing)."""
    if get(name) is not None:
        return "keyring"
    if name in os.environ:
        return "env"
    return None


def load_into_environ(names: Iterable[str]) -> None:
    """Copy keyring values to the environment for variables that are not set."""
    for name in names:
        if name not in os.environ:
            value = get(name)
            if value is not None:
                os.environ[name] = value

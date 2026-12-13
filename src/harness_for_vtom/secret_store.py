"""Secrets outside the configuration file (SPEC §3.2, §10.13).

The configuration file holds only environment variable NAMES. A value can come from
the environment, or from a secret store: the keyring of the operating system (Windows
Credential Manager, macOS Keychain or Secret Service on Linux), or, when
HFV_SECRETS_FILE names a file, that file (service mode: a service has no keyring).
The web settings page writes values to the store only."""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import Iterable
from pathlib import Path

SERVICE = "harness-for-vtom"
FILE_ENV = "HFV_SECRETS_FILE"

log = logging.getLogger(__name__)


def secrets_file() -> Path | None:
    """The secret file of service mode, or None to use the keyring."""
    value = os.environ.get(FILE_ENV, "").strip()
    return Path(value) if value else None


def backend() -> str | None:
    """ "file", "keyring" or None (no store: environment variables only)."""
    if secrets_file() is not None:
        return "file"
    try:
        import keyring
        from keyring.backends import fail

        return None if isinstance(keyring.get_keyring(), fail.Keyring) else "keyring"
    except Exception:
        return None


def available() -> bool:
    """True if values can be stored on this computer."""
    return backend() is not None


def _read_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return values
    except OSError as exc:
        log.warning("secret file read failed: %s", type(exc).__name__)
        return values
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value
    return values


def _write_file(path: Path, values: dict[str, str]) -> None:
    """Replace the file atomically, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write("# Harness for VTOM secrets, written by the settings page.\n")
        for name in sorted(values):
            out.write(f"{name}={values[name]}\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def get(name: str) -> str | None:
    path = secrets_file()
    if path is not None:
        return _read_file(path).get(name)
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
    if "\n" in value or "\r" in value:
        raise RuntimeError("a secret value must be a single line")
    path = secrets_file()
    if path is not None:
        try:
            values = _read_file(path)
            if value:
                values[name] = value
            else:
                values.pop(name, None)
            _write_file(path, values)
        except OSError as exc:
            raise RuntimeError(f"secret file error: {type(exc).__name__}") from None
    else:
        if not available():
            raise RuntimeError("no keyring is available on this computer")
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            if value:
                keyring.set_password(SERVICE, name, value)
            else:
                with contextlib.suppress(PasswordDeleteError):
                    keyring.delete_password(SERVICE, name)
        except Exception as exc:
            raise RuntimeError(f"keyring error: {type(exc).__name__}") from None
    if value:
        os.environ[name] = value
    else:
        os.environ.pop(name, None)


def source(name: str) -> str | None:
    """Where the value of a variable comes from: "file", "keyring", "env" or None."""
    if get(name) is not None:
        return backend()
    if name in os.environ:
        return "env"
    return None


def load_into_environ(names: Iterable[str]) -> None:
    """Copy stored values to the environment for variables that are not set."""
    for name in names:
        if name not in os.environ:
            value = get(name)
            if value is not None:
                os.environ[name] = value

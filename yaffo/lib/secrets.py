"""Where secrets are kept: API keys, sync sign-ins, and this device's P2P key. Never the
database, and only this process sees them: not scripts, logs, previews or the AI model.

Each process that needs a store makes one with `secret_store()` in its entry point and
passes it on, so a test can't open the real keychain by accident.
"""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "yaffo"
SECRETS_FILE_ENV = "YAFFO_SYNC_SECRETS_FILE"


class SecretUnavailable(Exception):
    """The store can't be read or written."""


class SecretStore(Protocol):
    """Names are stored as given: renaming one signs the user out of whatever it holds."""

    def get(self, name: str) -> str | None:
        """None when there is no such secret. Raises SecretUnavailable."""

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None:
        """No error when there is no such secret."""


class KeychainSecrets:
    """The OS keychain. Reading it can show the user a prompt, so read only when the
    secret is needed. It never caches: another process may have just refreshed a token."""

    def get(self, name: str) -> str | None:
        try:
            return keyring.get_password(SERVICE, name)
        except KeyringError as e:
            raise SecretUnavailable(str(e)) from e

    def set(self, name: str, value: str) -> None:
        try:
            keyring.set_password(SERVICE, name, value)
        except KeyringError as e:
            raise SecretUnavailable(str(e)) from e

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(SERVICE, name)
        except PasswordDeleteError:
            pass
        except KeyringError as e:
            raise SecretUnavailable(str(e)) from e


class FileSecrets:
    """A JSON file, for the UI-test sandbox: it leaves the real keychain clean, and the web
    app and the workers, which are separate processes, both see it."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._read().get(name)

    def set(self, name: str, value: str) -> None:
        with self._lock:
            self._write({**self._read(), name: value})

    def delete(self, name: str) -> None:
        with self._lock:
            data = self._read()
            if data.pop(name, None) is not None:
                self._write(data)

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict[str, str]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_suffix(".tmp")
        temp.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(temp, 0o600)
        temp.replace(self._path)


class InMemorySecrets:
    """For tests."""

    def __init__(self, values: Mapping[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


class NoSecrets:
    """For the public demo: there is nothing to read, and a visitor can't save anything."""

    def get(self, name: str) -> str | None:
        return None

    def set(self, name: str, value: str) -> None:
        raise SecretUnavailable("secrets can't be saved here")

    def delete(self, name: str) -> None:
        raise SecretUnavailable("secrets can't be changed here")


def secret_store(environ: Mapping[str, str]) -> SecretStore:
    """The installed app's store: the keychain, or the sandbox's file."""
    path = environ.get(SECRETS_FILE_ENV)
    return FileSecrets(Path(path)) if path else KeychainSecrets()

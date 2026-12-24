"""Connection secrets (an OAuth token set, an API key, ...) as JSON objects in the secret
store. Each connection's `secret_ref` names one entry."""
from __future__ import annotations

import json
from typing import Any

from yaffo.lib.logging_config import get_logger
from yaffo.lib.secrets import SecretStore, SecretUnavailable

logger = get_logger(__name__)


def load_secret(store: SecretStore, ref: str) -> dict[str, Any] | None:
    raw = store.get(ref)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        logger.warning(f"secret {ref} isn't JSON; ignoring it")
        return None
    return value if isinstance(value, dict) else None


def store_secret(store: SecretStore, ref: str, value: dict[str, Any]) -> None:
    store.set(ref, json.dumps(value))


def delete_secret(store: SecretStore, ref: str) -> None:
    """Best effort: what the secret belonged to is already gone."""
    try:
        store.delete(ref)
    except SecretUnavailable as e:
        logger.warning(f"couldn't delete secret {ref}: {e}")

"""Each AI provider's API key: its environment variable, or else the secret store."""
from __future__ import annotations

import threading
from collections.abc import Mapping

from cachetools import TTLCache

from yaffo.lib.secrets import SecretStore, SecretUnavailable
from yaffo.lib.site_agents.model_clients import providers

SOURCE_ENVIRONMENT = "environment"
SOURCE_KEYCHAIN = "keychain"

# Reading the keychain can prompt the user, so a key is kept for a while. Another process
# sees a changed key once this runs out.
_CACHE_SECONDS = 300
_MISSING = object()


class ApiKeys:
    def __init__(self, secrets: SecretStore, environ: Mapping[str, str]) -> None:
        self._secrets = secrets
        self._environ = environ
        self._cache: TTLCache = TTLCache(maxsize=len(providers.PROVIDERS) + 1, ttl=_CACHE_SECONDS)
        self._lock = threading.Lock()

    def get(self, provider_id: str) -> str | None:
        """None when there is no key, or the store can't be read. Call it only where the key
        is needed."""
        provider = providers.get_provider(provider_id)
        if provider is None:
            return None
        return self._environ.get(provider.env_var) or self._stored(provider.keychain_key)

    def source(self, provider_id: str) -> str | None:
        """Where the provider's key comes from, or None without one."""
        provider = providers.get_provider(provider_id)
        if provider is None:
            return None
        if self._environ.get(provider.env_var):
            return SOURCE_ENVIRONMENT
        return SOURCE_KEYCHAIN if self._stored(provider.keychain_key) else None

    def set(self, provider_id: str, key: str) -> None:
        provider = providers.get_provider(provider_id)
        if provider is not None:
            self._secrets.set(provider.keychain_key, key)
            self._forget()

    def clear(self, provider_id: str) -> None:
        provider = providers.get_provider(provider_id)
        if provider is not None:
            self._secrets.delete(provider.keychain_key)
            self._forget()

    def _forget(self) -> None:
        with self._lock:
            self._cache.clear()

    def _stored(self, name: str) -> str | None:
        with self._lock:
            cached = self._cache.get(name, _MISSING)
        if cached is not _MISSING:
            return cached
        try:
            value = self._secrets.get(name)
        except SecretUnavailable:
            value = None
        with self._lock:
            self._cache[name] = value
        return value

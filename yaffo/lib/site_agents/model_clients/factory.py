"""Makes the client for a chat with a model.

The one place that maps a model id -> provider -> client: Anthropic models get the
native `AnthropicModelClient`; everything else gets the `OpenAICompatibleModelClient`
pointed at the provider's `base_url`. Tool definitions are converted to the matching
schema here, so callers just pass the neutral `ToolProvider`s.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from yaffo.lib.site_agents.model_clients.model_client import AnthropicModelClient
from yaffo.lib.site_agents.model_clients.model_client_types import ModelClient
from yaffo.lib.site_agents.model_clients.openai_client import OpenAICompatibleModelClient
from yaffo.lib.site_agents.model_clients.providers import provider_for_model
from yaffo.lib.site_agents.common.tool_providers.tool_provider_types import (
    ToolProvider,
    to_anthropic_tools,
    to_openai_tools,
)


@dataclass(frozen=True)
class AgentLimits:
    """Bounds what one generation can cost. Set in config.toml under [ai]."""
    max_iterations: int = 25
    max_output_tokens: int = 64_000


class ModelClients:
    """Tests pass a scripted stand-in, so the real agent and tools run without a model."""

    def __init__(self, limits: AgentLimits, log_dir: Path) -> None:
        self.limits = limits
        self._log_dir = log_dir

    def create(
        self,
        *,
        model: str,
        api_key: str,
        system_prompt: str,
        providers: list[ToolProvider],
        log_feature: str,
        conversation_log_dir: Path | None = None,
    ) -> ModelClient:
        """A client for one conversation. Its calls are logged in `conversation_log_dir`
        until that conversation is deleted, or else with the newest runs in the shared folder."""
        provider = provider_for_model(model)
        if provider is None:
            raise ValueError(f"Unknown model id: {model!r}")
        log_dir = conversation_log_dir or self._log_dir
        persistent_log = conversation_log_dir is not None
        if provider.base_url is None:  # Anthropic native SDK
            return AnthropicModelClient(
                model=model,
                system_prompt=system_prompt,
                tools=to_anthropic_tools(providers),
                api_key=api_key,
                max_tokens=self.limits.max_output_tokens,
                log_dir=log_dir,
                persistent_log=persistent_log,
                log_feature=log_feature,
            )
        return OpenAICompatibleModelClient(
            model=model,
            provider_id=provider.id,
            base_url=provider.base_url,
            system_prompt=system_prompt,
            tools=to_openai_tools(providers),
            api_key=api_key,
            max_tokens=self.limits.max_output_tokens,
            log_dir=log_dir,
            persistent_log=persistent_log,
            log_feature=log_feature,
        )

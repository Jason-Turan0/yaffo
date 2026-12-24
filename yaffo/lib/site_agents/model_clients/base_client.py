"""What the Anthropic and OpenAI-compatible clients share: their settings, one timed
model call, and its log entry.

A client says how its vendor's request is built and sent, how the assistant's turn is
stored, and what the call cost. Cost differs between vendors: Anthropic charges extra to
write its cache, and OpenAI counts cached tokens as input tokens.
"""
from __future__ import annotations

import time
from abc import abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from yaffo.lib.logging_config import get_logger
from yaffo.lib.site_agents.model_clients.call_log import CallLogger
from yaffo.lib.site_agents.model_clients.model_client_types import ModelAlias, ModelClient, ModelResponse, Usage
from yaffo.lib.site_agents.model_clients.providers import get_model

logger = get_logger(__name__)


class BaseModelClient(ModelClient):
    # The error every failed call of the vendor's SDK derives from.
    api_error: type[Exception]

    def __init__(
        self,
        *,
        model: ModelAlias,
        system_prompt: str,
        max_tokens: int,
        log_dir: Path,
        tools: Optional[list[dict]] = None,
        output_schema: Optional[dict] = None,
        persistent_log: bool = False,
        log_feature: str = "unknown",
    ):
        resolved = get_model(model)
        self.model: ModelAlias = resolved.id if resolved else model
        self.model_selection = model
        self.system_prompt = system_prompt
        self.tools = tools or []
        self.output_schema = output_schema
        # Adaptive thinking draws from this same budget, so it must be generous: a small
        # one can be spent on thinking alone, and the turn is cut off before it does
        # anything. Streaming avoids HTTP timeouts at large sizes.
        self.max_tokens = min(max_tokens, resolved.max_output_tokens) if resolved and resolved.max_output_tokens else max_tokens
        self.messages: list[dict] = []
        self._log = CallLogger(log_dir, persistent=persistent_log, feature=log_feature)

    def set_system_prompt(self, prompt: str) -> None:
        self.system_prompt = prompt

    def set_output_schema(self, schema: dict) -> None:
        self.output_schema = schema

    def call_model_api(self) -> Optional[ModelResponse]:
        params = self._build_params()
        timestamp = datetime.now()
        started = time.monotonic()
        response: Optional[ModelResponse] = None
        error: Optional[Exception] = None
        try:
            response = self._send(params)
            self.messages.append(self._assistant_message(response))
            if response.text:
                logger.debug("🤖 %s", response.text[:100])
            return response
        except self.api_error as e:
            logger.error("%s API call failed: %s", self.vendor, e)
            error = e
            return None
        finally:
            self._write_log(timestamp, (time.monotonic() - started) * 1000, params, response, error)

    def _write_log(self, timestamp: datetime, duration_ms: float, params: dict,
                   response: Optional[ModelResponse], error: Optional[Exception]) -> None:
        payload: Any = None
        if response is not None:
            payload = self._response_payload(response)
        elif error is not None:
            payload = self._error_payload(error)
        self._log.write(
            model=self.model_selection,
            timestamp=timestamp,
            duration_ms=duration_ms,
            success=response is not None,
            request=params,
            response=payload,
            cost=self._estimate_cost(response.usage) if response is not None else None,
        )

    @property
    @abstractmethod
    def vendor(self) -> str:
        """The name used in log messages."""

    @abstractmethod
    def _build_params(self) -> dict: ...

    @abstractmethod
    def _send(self, params: dict) -> ModelResponse:
        """Make the call. Raises `api_error` when the vendor's API fails."""

    @abstractmethod
    def _assistant_message(self, response: ModelResponse) -> dict:
        """The assistant's turn as the next request has to replay it."""

    @abstractmethod
    def _response_payload(self, response: ModelResponse) -> Any:
        """What the call log keeps of a response."""

    @abstractmethod
    def _error_payload(self, error: Exception) -> dict:
        """What the call log keeps of a failed call."""

    @abstractmethod
    def _estimate_cost(self, usage: Usage) -> Optional[dict]: ...

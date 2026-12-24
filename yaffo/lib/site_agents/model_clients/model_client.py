"""Anthropic model client for the page-builder agent.

Implements the provider-agnostic `ModelClient` interface (model_client_types)
over the official `anthropic` SDK, with the patterns this app needs:
- prompt caching on the (large, stable) system prompt and the latest turn
- streaming (avoids HTTP timeouts on long widget-generation output)
- a manual message loop, so the caller drives tool execution — some tools run
  server-side, others flow out to the UI for evaluation (see the agent loop)
- filesystem logging of every API call (request, response, usage, cost)

The client is loop-agnostic: call `add_user_message()`, `call_model_api()` to get
the assistant turn, inspect `response.tool_calls`, then feed results back with
`add_tool_result_message()` and call again.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import anthropic

from yaffo.lib.config import get_int as get_config_int
from yaffo.lib.logging_config import get_logger
from yaffo.lib.site_agents.model_clients.call_log import CallLogger
from yaffo.lib.site_agents.model_clients.providers import get_model, pricing_for
from yaffo.lib.site_agents.model_clients.model_client_types import (
    ModelAlias,
    ModelClient,
    ModelClientConfig,
    ModelResponse,
    ToolCall,
    ToolCallResult,
    Usage,
    to_text_part,
    to_tool_result_part,
)

_CACHE_WRITE_MULT = 1.25  # 5-minute TTL write premium (Anthropic-specific; the read rate is the registry's cached_input)

# Default output-token budget per model call, from config.toml ([ai] max_output_tokens).
# Floored well above zero — this is shared with the thinking budget, so a tiny value
# would cut off every generation (stop_reason=max_tokens). See the max_tokens note below.
_MAX_OUTPUT_TOKENS = get_config_int("ai", "max_output_tokens", 64000, minimum=1024)

logger = get_logger(__name__)


def _supports_adaptive_thinking(model: str) -> bool:
    return model.startswith("claude-opus-4") or model.startswith("claude-sonnet-4-6")


def _error_payload(error: anthropic.APIError) -> dict:
    """Serialize an Anthropic APIError's HTTP response for the log. APIStatusError
    carries the response (status, body, headers); connection/timeout errors never
    got one, so every field is read defensively with getattr."""
    payload: dict[str, Any] = {
        "type": type(error).__name__,
        "message": str(error),
        "request_id": getattr(error, "request_id", None),
        "status_code": getattr(error, "status_code", None),
        "body": getattr(error, "body", None),
    }
    response = getattr(error, "response", None)  # httpx.Response on APIStatusError
    if response is not None:
        payload["headers"] = dict(response.headers)
        if payload["body"] is None:
            try:
                payload["body"] = response.json()
            except ValueError:
                payload["body"] = response.text
    return payload


class AnthropicModelClient(ModelClient):
    def __init__(
        self,
        *,
        model: ModelAlias,
        system_prompt: str,
        tools: Optional[list[dict]] = None,
        output_schema: Optional[dict] = None,
        # Adaptive thinking draws from this same budget, so it must be generous —
        # at 8192 the model could spend the whole budget thinking and get cut off
        # (stop_reason=max_tokens) before emitting a widget. The streaming path
        # (call_model_api) avoids HTTP timeouts at this size. Opus 4.8 allows 128K.
        # Default from config.toml ([ai] max_output_tokens).
        max_tokens: int = _MAX_OUTPUT_TOKENS,
        log_dir: Optional[Path] = None,
        persistent_log: bool = False,
        log_feature: str = "unknown",
        api_key: str,
    ):
        resolved = get_model(model)
        self.model: ModelAlias = resolved.id if resolved else model
        self.model_selection = model
        self.system_prompt = system_prompt
        self.tools = tools or []
        self.output_schema = output_schema
        self.max_tokens = min(max_tokens, resolved.max_output_tokens) if resolved and resolved.max_output_tokens else max_tokens
        self.messages: list[dict] = []
        self._client = anthropic.Anthropic(api_key=api_key)
        self._log = CallLogger(log_dir, persistent=persistent_log, feature=log_feature)

    @classmethod
    def from_config(cls, config: ModelClientConfig, **kwargs: Any) -> "AnthropicModelClient":
        return cls(
            model=config.model,
            system_prompt=config.system_prompt,
            tools=config.tools,
            output_schema=config.output_schema,
            log_dir=Path(config.run_log_dir),
            **kwargs,
        )

    # ---- conversation building ------------------------------------------

    def add_user_message(self, content: Any) -> None:
        if isinstance(content, str):
            content = [to_text_part(content)]
        self.messages.append({"role": "user", "content": content})

    def add_tool_result_message(self, results: list[ToolCallResult]) -> None:
        self.messages.append(
            {"role": "user", "content": [to_tool_result_part(r) for r in results]}
        )

    def load_history(self, turns: list[tuple[str, str]]) -> None:
        for role, text in turns:
            self.messages.append({"role": role, "content": [to_text_part(text)]})

    def set_system_prompt(self, prompt: str) -> None:
        self.system_prompt = prompt

    def set_output_schema(self, schema: dict) -> None:
        self.output_schema = schema

    # ---- the call -------------------------------------------------------

    def call_model_api(self) -> Optional[ModelResponse]:
        params = self._build_params()
        timestamp = datetime.now()
        started = time.monotonic()
        message: Optional[anthropic.types.Message] = None
        error: Optional[anthropic.APIError] = None
        try:
            with self._client.messages.stream(**params) as stream:
                message = stream.get_final_message()
            # Append the full assistant content (incl. thinking/tool_use blocks)
            # so the next turn preserves it.
            self.messages.append({"role": "assistant", "content": message.content})
            response = self._to_response(message)
            if response.text:
                logger.debug("🤖 %s", response.text[:100])
            return response
        except anthropic.APIError as e:
            logger.error("Anthropic API call failed: %s", e)
            error = e
            return None
        finally:
            # Log the raw request + raw response: the SDK message on success, or the
            # error's HTTP response (status / body / headers) on failure.
            self._write_log(timestamp, (time.monotonic() - started) * 1000, params, message, error)

    def _to_response(self, message: anthropic.types.Message) -> ModelResponse:
        text = "".join(b.text for b in message.content if b.type == "text")
        tool_calls = [
            ToolCall(id=b.id, name=b.name, input=b.input)
            for b in message.content
            if b.type == "tool_use"
        ]
        return ModelResponse(
            text=text,
            stop_reason=message.stop_reason,
            tool_calls=tool_calls,
            usage=self._usage(message.usage),
            message=message,
        )

    def _build_params(self) -> dict:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": [
                {"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": self._messages_with_cache(),
        }
        if self.tools:
            params["tools"] = self.tools
        if self.output_schema:
            params["output_config"] = {
                "format": {"type": "json_schema", "schema": self.output_schema}
            }
        if _supports_adaptive_thinking(self.model):
            params["thinking"] = {"type": "adaptive"}
        return params

    def _messages_with_cache(self) -> list[dict]:
        """Cache the conversation prefix by marking the last block of the latest
        (user/tool) turn. The system prompt carries its own breakpoint."""
        msgs = list(self.messages)
        if msgs:
            last = msgs[-1]
            content = last.get("content")
            if isinstance(content, list) and content and isinstance(content[-1], dict):
                marked = [dict(b) for b in content]
                marked[-1] = {**marked[-1], "cache_control": {"type": "ephemeral"}}
                msgs[-1] = {**last, "content": marked}
        return msgs

    # ---- logging --------------------------------------------------------

    @staticmethod
    def _usage(usage: Any) -> Usage:
        return Usage(
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
        )

    def _estimate_cost(self, usage: Usage) -> Optional[dict]:
        pricing = pricing_for(self.model_selection)
        if pricing is None:
            return None
        in_rate = pricing.input / 1_000_000
        out_rate = pricing.output / 1_000_000
        cached_rate = pricing.cached_input / 1_000_000
        total = (
            usage.input_tokens * in_rate
            + usage.output_tokens * out_rate
            + usage.cache_write_tokens * in_rate * _CACHE_WRITE_MULT
            + usage.cache_read_tokens * cached_rate
        )
        return {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "total_usd": round(total, 6),
        }

    def _write_log(
        self,
        timestamp: datetime,
        duration_ms: float,
        params: dict,
        message: Any,
        error: Optional[anthropic.APIError] = None,
    ) -> None:
        usage = self._usage(message.usage) if message is not None else None
        if message is not None:
            response: Any = message.model_dump()
        elif error is not None:
            response = _error_payload(error)
        else:
            response = None
        self._log.write(
            model=self.model_selection,
            timestamp=timestamp,
            duration_ms=duration_ms,
            success=message is not None,
            request=params,
            response=response,
            cost=self._estimate_cost(usage) if usage is not None else None,
        )

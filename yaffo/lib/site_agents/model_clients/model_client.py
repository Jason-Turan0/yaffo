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

from typing import Any, Optional

import anthropic

from yaffo.lib.site_agents.model_clients.base_client import BaseModelClient
from yaffo.lib.site_agents.model_clients.providers import pricing_for
from yaffo.lib.site_agents.model_clients.model_client_types import (
    ModelResponse,
    ToolCall,
    ToolCallResult,
    Usage,
    to_text_part,
    to_tool_result_part,
)

_CACHE_WRITE_MULT = 1.25  # 5-minute TTL write premium (Anthropic-specific; the read rate is the registry's cached_input)

def _supports_adaptive_thinking(model: str) -> bool:
    return model.startswith("claude-opus-4") or model.startswith("claude-sonnet-4-6")


def _error_payload(error: Exception) -> dict:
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


class AnthropicModelClient(BaseModelClient):
    api_error = anthropic.APIError
    vendor = "Anthropic"

    def __init__(self, *, api_key: str, **settings: Any):
        super().__init__(**settings)
        self._client = anthropic.Anthropic(api_key=api_key)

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

    # ---- the call -------------------------------------------------------

    def _send(self, params: dict) -> ModelResponse:
        with self._client.messages.stream(**params) as stream:
            return self._to_response(stream.get_final_message())

    def _assistant_message(self, response: ModelResponse) -> dict:
        # The full content (incl. thinking/tool_use blocks), so the next turn preserves it.
        return {"role": "assistant", "content": response.message.content}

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

    def _response_payload(self, response: ModelResponse) -> Any:
        return response.message.model_dump()

    def _error_payload(self, error: Exception) -> dict:
        return _error_payload(error)

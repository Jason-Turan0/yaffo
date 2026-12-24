"""AnthropicModelClient: the shared call loop with the SDK's stream replaced."""
import json
from contextlib import nullcontext
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from yaffo.lib.site_agents.model_clients import AnthropicModelClient

pytestmark = pytest.mark.unit


def _client(log_dir, stream):
    client = AnthropicModelClient(model="claude-haiku-4-5-20251001", system_prompt="s", api_key="k",
                                  max_tokens=1024, log_dir=log_dir)
    client._client = SimpleNamespace(messages=SimpleNamespace(stream=stream))
    client.add_user_message("go")
    return client


def _summary(log_dir):
    return json.loads(next(log_dir.glob("*/summary.json")).read_text())[0]


def test_a_call_keeps_the_whole_turn_and_logs_its_cost(tmp_path):
    message = anthropic.types.Message.model_validate({
        "id": "m", "type": "message", "role": "assistant", "model": "claude-haiku-4-5-20251001",
        "stop_reason": "tool_use", "stop_sequence": None,
        "content": [{"type": "text", "text": "Looking."},
                    {"type": "tool_use", "id": "t1", "name": "search_docs", "input": {"query": "x"}}],
        "usage": {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 10,
                  "cache_read_input_tokens": 5},
    })
    client = _client(tmp_path, lambda **_: nullcontext(SimpleNamespace(get_final_message=lambda: message)))

    response = client.call_model_api()

    assert response.text == "Looking." and response.stop_reason == "tool_use"
    assert [(c.id, c.name, c.input) for c in response.tool_calls] == [("t1", "search_docs", {"query": "x"})]
    assert client.messages[-1] == {"role": "assistant", "content": message.content}
    summary = _summary(tmp_path)
    assert summary["success"] is True
    assert summary["cost"]["cache_write_tokens"] == 10 and summary["cost"]["cache_read_tokens"] == 5


def test_a_failed_call_returns_none_and_logs_the_error(tmp_path):
    def fail(**_kwargs):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    client = _client(tmp_path, fail)

    assert client.call_model_api() is None
    assert _summary(tmp_path)["success"] is False
    assert [m["role"] for m in client.messages] == ["user"]

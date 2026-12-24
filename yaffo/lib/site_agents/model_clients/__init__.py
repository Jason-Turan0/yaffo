"""Model clients for the page-builder agent (provider-agnostic interface +
Anthropic and OpenAI-compatible implementations)."""
from yaffo.lib.site_agents.model_clients.model_client_types import (
    ModelAlias,
    ModelClient,
    ModelProvider,
    ModelResponse,
    ToolCall,
    ToolCallResult,
    Usage,
    to_text_part,
    to_tool_result_part,
)
from yaffo.lib.site_agents.model_clients.model_client import AnthropicModelClient
from yaffo.lib.site_agents.model_clients.openai_client import OpenAICompatibleModelClient
from yaffo.lib.site_agents.model_clients.factory import AgentLimits, ModelClients

__all__ = [
    "ModelAlias",
    "ModelClient",
    "ModelProvider",
    "ModelResponse",
    "ToolCall",
    "ToolCallResult",
    "Usage",
    "to_text_part",
    "to_tool_result_part",
    "AnthropicModelClient",
    "OpenAICompatibleModelClient",
    "AgentLimits",
    "ModelClients",
]
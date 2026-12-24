"""Page-builder agent loop.

Drives a ModelClient through a tool-use loop: add the user turn, call the model,
execute any tool calls via the registered ToolProviders, feed results back, and
repeat until the model stops calling tools (or a cap is hit). Widgets are created
and edited as a side effect of the model's tool calls (server-side), so the
"result" is the mutated page plus the assistant's closing message.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional, Sequence

from sqlalchemy.orm import Session

from yaffo.lib.site_agents.model_clients import (
    ModelAlias,
    ModelClient,
    ToolCall,
    ToolCallResult,
    create_model_client,
)
from yaffo.lib.site_agents.page.prompt_generator import build_system_prompt
from yaffo.lib.site_agents.theme.prompt_generator.theme_system_prompt import build_template_builder_system_prompt
from yaffo.lib.site_agents.automation.prompt_generator.automation_system_prompt import build_automation_builder_system_prompt
from yaffo.lib.automation.sandbox.automation_host import render_host_api
from yaffo.lib.site_agents.assistant.prompt_generator.prompt import build_assistant_system_prompt
from yaffo.lib.site_agents.assistant.tool_providers.diagnostics.diagnostics import DiagnosticsToolProvider
from yaffo.lib.site_agents.assistant.tool_providers.links import LinkToolProvider
from yaffo.lib.site_agents.assistant.redact import Redactor
from yaffo.lib.site_agents.assistant.tool_providers.script_tool import ScriptToolProvider
from yaffo.lib.site_agents.assistant.settings import DIAG_LIBRARY
from yaffo.lib.site_agents.assistant.tool_providers.knowledge.tools import KnowledgeToolProvider
from yaffo.lib.site_agents.assistant.tool_providers.web_tool import WebToolProvider
from yaffo.lib.site_agents.adapter.prompt_generator.adapter_system_prompt import build_adapter_builder_system_prompt
from yaffo.lib.site_agents.adapter.tool_providers.adapter_tool import AdapterToolProvider
from yaffo.lib.site_agents.automation.tool_providers.automation_tool import AutomationToolProvider
from yaffo.lib.site_agents.automation.tool_providers.automation_trigger_tool import AutomationTriggerToolProvider
from yaffo.lib.site_agents.common.tool_providers.tool_provider_types import ContentBlock
from yaffo.lib.site_agents.common.tool_providers.data_query_tool import DataQueryToolProvider
from yaffo.lib.site_agents.theme.tool_providers.theme_catalog_tool import ThemeCatalogToolProvider
from yaffo.lib.site_agents.theme.tool_providers.theme_tool import ThemeToolProvider
from yaffo.lib.site_agents.common.tool_providers.tool_provider_types import ToolProvider
from yaffo.lib.site_agents.common.tool_providers.tool_provider_types import ToolResult
from yaffo.lib.site_agents.page.tool_providers.widget_template_tool import WidgetTemplateToolProvider
from yaffo.lib.site_agents.page.tool_providers.widget_tool import WidgetToolProvider
from yaffo.lib.config import get_int as get_config_int

# Default cap on the agent's tool-use loop per generation, from config.toml
# ([ai] max_iterations) — bounds cost/runtime if the model keeps calling tools.
_MAX_ITERATIONS = get_config_int("ai", "max_iterations", 25)


@dataclass
class AgentResult:
    text: str  # the assistant's closing message to the user
    iterations: int
    tool_calls: int
    stop_reason: Optional[str]
    ok: bool


@dataclass
class AgentEvent:
    """One step the agent took, streamed to the caller as it happens.

    `type` is one of:
      - "assistant": the model produced text this turn (`text`).
      - "tool":      a tool finished (`name`, `tool_input`, `result`, `is_error`).
      - "done":      the model stopped without calling tools (`stop_reason`).
      - "error":     the run failed or hit a cap (`text` describes it).
      - "cancelled": a cancel was requested between iterations and the loop stopped.
    """
    type: str
    text: str = ""
    name: Optional[str] = None
    tool_input: Optional[dict] = None
    result: str = ""
    tool_result_data: Optional[dict] = None  # tool's structured host payload (e.g. a widget)
    is_error: bool = False
    stop_reason: Optional[str] = None


class Agent:
    def __init__(
        self,
        client: ModelClient,
        tool_providers: list[ToolProvider],
        max_iterations: int = _MAX_ITERATIONS,
    ):
        self.client = client
        self.tool_providers = tool_providers
        self.max_iterations = max_iterations
        self._provider_by_tool: dict[str, ToolProvider] = {}
        for provider in tool_providers:
            for tool in provider.get_tools():
                if tool.name in self._provider_by_tool:
                    raise ValueError(f"Duplicate tool name: {tool.name}")
                self._provider_by_tool[tool.name] = provider

    def run_events(
        self, user_message: str, should_cancel: Optional[Callable[[], bool]] = None
    ) -> Iterator[AgentEvent]:
        """Drive the tool-use loop, yielding an AgentEvent per step (assistant
        text, each finished tool call, and a terminal done/error) so callers can
        stream progress.

        `should_cancel`, if given, is polled at the top of each iteration (before
        the expensive model call); when it returns True the loop stops with a
        terminal "cancelled" event. This is cooperative cancel at the iteration
        boundary — an in-flight model call still runs to completion (responsive
        mid-call cancel is a later, stream-level concern)."""
        self.client.add_user_message(user_message)
        iterations = 0
        try:
            while iterations < self.max_iterations:
                if should_cancel is not None and should_cancel():
                    yield AgentEvent("cancelled", text="Generation cancelled.", stop_reason="cancelled")
                    return
                iterations += 1
                response = self.client.call_model_api()
                if response is None:
                    yield AgentEvent("error", text="Generation failed.", stop_reason="error")
                    return

                # The turn was cut off at max_tokens (thinking shares this budget):
                # any text/tool_use is truncated, so surface it instead of acting on
                # a half-streamed (invalid-JSON) tool call or treating it as done.
                if response.stop_reason == "max_tokens":
                    yield AgentEvent(
                        "error",
                        text="Generation hit the output token limit and was cut off — try a simpler request.",
                        stop_reason="max_tokens",
                    )
                    return

                if response.text:
                    yield AgentEvent("assistant", text=response.text)

                if response.tool_calls:
                    results = [self._execute(call) for call in response.tool_calls]
                    for call, result in zip(response.tool_calls, results):
                        yield AgentEvent(
                            "tool",
                            name=call.name,
                            tool_input=call.input,
                            result=result.result,
                            tool_result_data=result.data,
                            is_error=result.is_error,
                        )
                    self.client.add_tool_result_message(results)
                    continue

                # No tool calls -> the model is done.
                yield AgentEvent("done", text=response.text, stop_reason=response.stop_reason)
                return

            yield AgentEvent(
                "error", text="(stopped: reached max iterations)", stop_reason="max_iterations"
            )
        finally:
            for provider in self.tool_providers:
                provider.disconnect()

    def run(self, user_message: str) -> AgentResult:
        """Synchronous wrapper over run_events: drains the stream and returns the
        aggregate result. Kept for non-streaming callers."""
        text = ""
        tool_calls = 0
        iterations = 1  # at least one model call happens before the first event
        stop_reason: Optional[str] = None
        ok = False
        for event in self.run_events(user_message):
            if event.type == "assistant":
                text = event.text
            elif event.type == "tool":
                tool_calls += 1
            elif event.type == "done":
                text = event.text or text
                stop_reason = event.stop_reason
                ok = True
            elif event.type in ("error", "cancelled"):
                text = event.text
                stop_reason = event.stop_reason
                ok = False
        return AgentResult(text, iterations, tool_calls, stop_reason, ok=ok)

    def _execute(self, call: ToolCall) -> ToolCallResult:
        provider = self._provider_by_tool.get(call.name)
        if provider is None:
            return ToolCallResult(call.id, call.name, f"No implementation for tool {call.name}", is_error=True)
        try:
            result = provider.call_tool(call.name, call.input)
            if isinstance(result, ToolResult):
                return ToolCallResult(call.id, call.name, result.model_text, data=result.host_data)
            if isinstance(result, ContentBlock):
                return ToolCallResult(call.id, call.name, result.text)
            return ToolCallResult(call.id, call.name, result)
        except Exception as exc:  # tool failures are fed back, not raised
            return ToolCallResult(call.id, call.name, f"Error: {exc}", is_error=True)

def create_page_builder_agent(
    version_id: int,
    *,
    model: ModelAlias,
    api_key: str,
    session: Session,
    max_iterations: int = _MAX_ITERATIONS,
    history: Sequence[tuple[str, str]] = (),
) -> Agent:
    """Wire the agent for a working version: data-query + widget tools, the stable
    system prompt, and an Anthropic client. The widget tool persists directly into
    `version_id`. `model` and `api_key` are required — the caller resolves them
    (llm_config.get_model(session) / get_api_key()), so neither this nor the client
    falls through to db.session or a global key lookup. `session` is the DB session
    the tools read/write under (a request's db.session or a task's own session)."""
    providers: list[ToolProvider] = [
        DataQueryToolProvider(session=session),
        WidgetTemplateToolProvider(),
        WidgetToolProvider(version_id, session=session),
    ]
    client = create_model_client(
        model=model,
        system_prompt=build_system_prompt(),
        log_feature="page",
        providers=providers,
        api_key=api_key,
    )
    client.load_history(list(history))
    return Agent(client, providers, max_iterations=max_iterations)

def create_theme_builder_agent(
    slug: str,
    *,
    model: ModelAlias,
    api_key: str,
    session: Session,
    max_iterations: int = _MAX_ITERATIONS,
    history: Sequence[tuple[str, str]] = (),
) -> Agent:
    """Wire the agent for a custom theme: the write_theme tool (scoped to `slug`, which
    persists the working draft via `session`) and the stable theme-builder system
    prompt. `model` and `api_key` are required — the caller resolves them — so neither
    this nor the client falls through to db.session or a global key lookup."""
    providers: list[ToolProvider] = [
        ThemeToolProvider(slug, session=session),
        ThemeCatalogToolProvider(session=session),
    ]
    client = create_model_client(
        model=model,
        system_prompt=build_template_builder_system_prompt(),
        log_feature="theme",
        providers=providers,
        api_key=api_key,
    )
    client.load_history(list(history))
    return Agent(client, providers, max_iterations=max_iterations)

def create_automation_builder_agent(
    slug: str,
    *,
    model: ModelAlias,
    api_key: str,
    session: Session,
    max_iterations: int = _MAX_ITERATIONS,
    history: Sequence[tuple[str, str]] = (),
    selector_mode: bool = False,
) -> Agent:
    """Wire the agent for a custom automation: the write_automation_code tool (scoped
    to `slug`, which persists the working draft via `session`) plus the data-query
    tool so the model can inspect real data while writing, the add-trigger tool so it
    can decide when the automation runs, and the stable automation-builder system
    prompt. `model` and `api_key` are required — the caller resolves them — so neither
    this nor the client falls through to db.session or a global key lookup."""
    providers: list[ToolProvider] = [
        DataQueryToolProvider(session=session),
        AutomationToolProvider(slug, session=session, selector_mode=selector_mode),
    ]
    if not selector_mode:
        providers.append(AutomationTriggerToolProvider(slug, session=session))
    prompt = ("You write a Starlark custom selection rule for a photo sync. "
              "It runs across the library on each sync, without an event scope. "
              "Use only the read-only host functions below. The trailing expression must be a list "
              "of {media_item_id: integer, target: nonempty string, caption: optional string} records, "
              "at most 5,000. Call write_automation_code to save it. "
              "Do not add triggers or mutate the library.\n\n"
              + render_host_api(include_mutating=False)) if selector_mode else build_automation_builder_system_prompt()
    client = create_model_client(
        model=model,
        system_prompt=prompt,
        log_feature="automation",
        providers=providers,
        api_key=api_key,
    )
    client.load_history(list(history))
    return Agent(client, providers, max_iterations=max_iterations)


def create_adapter_builder_agent(
    adapter_id: int,
    *,
    model: ModelAlias,
    api_key: str,
    session: Session,
    max_iterations: int = _MAX_ITERATIONS,
    history: Sequence[tuple[str, str]] = (),
) -> Agent:
    """Wire the service builder for one custom adapter: write_adapter_code and
    test_adapter, scoped to `adapter_id`, and the adapter contract as the system
    prompt. No data-query tool: an adapter never reads the library."""
    providers: list[ToolProvider] = [AdapterToolProvider(adapter_id, session=session)]
    client = create_model_client(
        model=model,
        system_prompt=build_adapter_builder_system_prompt(),
        log_feature="adapter",
        providers=providers,
        api_key=api_key,
    )
    client.load_history(list(history))
    return Agent(client, providers, max_iterations=max_iterations)


def create_assistant_agent(
    *,
    model: ModelAlias,
    api_key: str,
    history: list[tuple[str, str]],
    session: Optional[Session] = None,
    diagnostics: frozenset[str] = frozenset(),
    redactor: Optional[Redactor] = None,
    model_label: str = "",
    log_dir: Optional[Path] = None,
    max_iterations: int = _MAX_ITERATIONS,
    conversation_id: Optional[int] = None,
    actions: frozenset[str] = frozenset(),
    web: bool = False,
) -> Agent:
    """Wire the in-app assistant: the docs tools (search_docs / read_doc over the
    bundled knowledge), plus the read-only diagnostic tools for the enabled
    `diagnostics` groups and, with the library group, run_script and the link
    tools. `actions` are the library changes switched on in Settings; with a
    `conversation_id`, run_script records them as change plans for that
    conversation. The system prompt matches the tools and changes offered. The conversation's earlier turns (normalized (role,
    text) pairs) are seeded into the client. `model` and `api_key` are required —
    the caller resolves them from the assistant settings; `session` is required
    when any diagnostics group is enabled."""
    providers: list[ToolProvider] = [KnowledgeToolProvider()]
    if web:
        if session is None or conversation_id is None:
            raise ValueError("Web reads need a database session and conversation")
        redactor = redactor or Redactor()
        providers.append(WebToolProvider(session, conversation_id, redactor))
    if DIAG_LIBRARY not in diagnostics or conversation_id is None:
        actions = frozenset()
    if diagnostics:
        if session is None:
            raise ValueError("Diagnostics need a database session")
        redactor = redactor or Redactor()
        providers.append(DiagnosticsToolProvider(
            session, groups=diagnostics, redactor=redactor, model_label=model_label))
        if DIAG_LIBRARY in diagnostics:
            providers.append(ScriptToolProvider(
                session, redactor=redactor, conversation_id=conversation_id, actions=actions))
            providers.append(LinkToolProvider(session))
    client = create_model_client(
        model=model,
        system_prompt=build_assistant_system_prompt(diagnostics, actions, web=web),
        log_feature="assistant",
        log_dir=log_dir, persistent_log=log_dir is not None,
        providers=providers,
        api_key=api_key,
    )
    client.load_history(history)
    return Agent(client, providers, max_iterations=max_iterations)

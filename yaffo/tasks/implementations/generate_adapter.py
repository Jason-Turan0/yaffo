"""Background task: run the service builder against one custom adapter.

Like generate_automation: the chat route records the request, marks the adapter's
builder IN_PROGRESS and enqueues this task; the task runs the agent, records each
reply / status / error line on the adapter's conversation, and ends READY or FAILED.
The browser polls the status. write_adapter_code saves the draft as a side effect.
Cancel is cooperative: the agent stops once the builder is no longer IN_PROGRESS.
"""
from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from yaffo.lib.db.models import (
    AUTOMATION_STATUS_FAILED, AUTOMATION_STATUS_IN_PROGRESS, AUTOMATION_STATUS_READY, CONVERSATION_TYPE_ASSISTANT,
    CONVERSATION_TYPE_ERROR, CONVERSATION_TYPE_STATUS, CONVERSATION_TYPE_TEST, SyncAdapter,
)
from yaffo.lib.db.repositories import service_builder_repository as services
from yaffo.lib.i18n import DEFAULT_LOCALE, get_saved_locale
from yaffo.lib.logging_config import get_logger
from yaffo.lib.secrets import SecretStore
from yaffo.lib.site_agents import llm_config
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import ModelClients
from yaffo.lib.site_agents.adapter.prompt_generator.adapter_user_prompt import build_adapter_user_message
from yaffo.lib.site_agents.agent import create_adapter_builder_agent
from yaffo.lib.site_agents.common.history import builder_history
from yaffo.lib.sync.adapter_static import analyze_adapter
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import GENERATE_ADAPTER
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__, 'background_tasks')

_TOOL_STATUS = {
    "write_adapter_code": "Writing the service…",
    "test_adapter": "Testing the service…",
    "fetch_docs": "Reading the service's documentation…",
}


def run_adapter_generation(session: Session, adapter_id: int, message: str, *,
                           clients: ModelClients, api_keys: ApiKeys, secrets: SecretStore,
                           should_cancel: Callable[[], bool]) -> None:
    """Run the agent and record its conversation. Split from the task for tests."""
    row = session.get(SyncAdapter, adapter_id)
    if row is None:
        logger.warning(f"generate_adapter: adapter {adapter_id} not found")
        return
    model = llm_config.get_model(session)
    api_key = api_keys.get(llm_config.selected_model_provider(session))
    if not api_key:
        services.add_message(session, adapter_id, CONVERSATION_TYPE_ERROR,
                             f"No API key configured. Add your {llm_config.selected_provider_label(session)} "
                             "API key in Settings → AI Generation.")
        services.set_builder_status(session, adapter_id, AUTOMATION_STATUS_FAILED)
        return

    entries = services.messages(session, adapter_id)
    last_test = next((m.content for m in reversed(entries) if m.type == CONVERSATION_TYPE_TEST), "")
    code = row.working_code or row.published_code or ""
    problems = [str(p) for p in analyze_adapter(code).problems] if code and not row.working else []
    user_message = build_adapter_user_message(
        message, name=row.name, locale=get_saved_locale(session) or DEFAULT_LOCALE, current_code=code,
        problems=problems, published=bool(row.published), last_test=last_test)
    try:
        agent = create_adapter_builder_agent(adapter_id, model=model, api_key=api_key, clients=clients, session=session,
                                             secrets=secrets,
                                             history=builder_history((m.type, m.content) for m in entries))
        for event in agent.run_events(user_message, should_cancel=should_cancel):
            if event.type == "assistant":
                services.add_message(session, adapter_id, CONVERSATION_TYPE_ASSISTANT, event.text)
            elif event.type == "tool":
                services.add_message(session, adapter_id, CONVERSATION_TYPE_STATUS,
                                     _TOOL_STATUS.get(event.name, "Working…"))
            elif event.type == "error":
                services.add_message(session, adapter_id, CONVERSATION_TYPE_ERROR, event.text)
                services.set_builder_status(session, adapter_id, AUTOMATION_STATUS_FAILED)
                return
            elif event.type == "cancelled":
                return
        services.set_builder_status(session, adapter_id, AUTOMATION_STATUS_READY)
    except Exception as exc:  # surface failures on the conversation, don't crash the worker
        logger.error(f"generate_adapter: adapter {adapter_id} failed: {exc}", exc_info=True)
        session.rollback()
        services.add_message(session, adapter_id, CONVERSATION_TYPE_ERROR, f"Generation error: {exc}")
        services.set_builder_status(session, adapter_id, AUTOMATION_STATUS_FAILED)


@task_queue.implements(GENERATE_ADAPTER)
def generate_adapter_task(adapter_id: int, message: str, *, task: TaskContext[WorkerServices]) -> None:
    def should_cancel() -> bool:
        with task.session_factory() as check:
            return services.builder_status(check, adapter_id) != AUTOMATION_STATUS_IN_PROGRESS

    with task.session_factory() as session:
        run_adapter_generation(session, adapter_id, message, clients=task.services.model_clients,
                               api_keys=task.services.api_keys, secrets=task.services.secrets,
                               should_cancel=should_cancel)

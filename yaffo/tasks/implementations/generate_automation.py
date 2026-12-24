"""Background task: run the automation-builder agent against a custom automation.

A chat request records the prompt, flips the automation to IN_PROGRESS, and enqueues
this task (see routes/utilities/automations.automations_chat). It runs the agent, persisting
each assistant / status / error line onto the automation's conversation, then
transitions it to READY (clean finish) or FAILED (error or token cap). The automation
is the durable draft -- the run survives tab close, and the browser observes by polling
the status instead of holding an in-request stream.

The write_automation_code tool writes the generated Starlark into the automation's
working_code as a side effect; this task only records the conversation and drives the
status transitions. Cancel is cooperative -- the agent polls get_automation_status
between iterations and stops when the automation is no longer IN_PROGRESS.
"""
from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from yaffo.tasks.task_reads import get_automation_status
from yaffo.lib.db.models import (
    AUTOMATION_STATUS_FAILED,
    AUTOMATION_STATUS_IN_PROGRESS,
    AUTOMATION_STATUS_READY,
    CONVERSATION_TYPE_ASSISTANT,
    CONVERSATION_TYPE_ERROR,
    CONVERSATION_TYPE_STATUS,
)
from yaffo.lib.db.repositories import automation_repository as repo
from yaffo.lib.db.repositories import sync_repository
from yaffo.lib.sync.schemas import SELECTION_SCRIPT
from yaffo.lib.i18n import DEFAULT_LOCALE, get_saved_locale
from yaffo.lib.logging_config import get_logger
from yaffo.lib.site_agents import llm_config
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import ModelClients
from yaffo.lib.site_agents.agent import create_automation_builder_agent
from yaffo.lib.site_agents.common.history import builder_history
from yaffo.lib.site_agents.automation.prompt_generator.automation_user_prompt import build_automation_user_message
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import GENERATE_AUTOMATION
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__, 'background_tasks')

# Friendly progress text per tool (keyed by the tool's *name*, e.g. run_data_query —
# not the sandbox host fn data_query), shown as a status line in the conversation feed.
# Anything not listed falls back to a generic "Working…".
_TOOL_STATUS = {
    "write_automation_code": "Writing the automation…",
    "test_automation_code": "Testing the automation…",
    "run_data_query": "Inspecting your data…",
    "get_source_schema": "Checking available fields…",
    "add_automation_trigger": "Setting up a trigger…",
    "remove_automation_trigger": "Removing a trigger…",
}


def run_automation_generation(
    session: Session,
    slug: str,
    message: str,
    *,
    clients: ModelClients,
    api_keys: ApiKeys,
    should_cancel: Callable[[], bool],
) -> None:
    """Run the agent against a custom automation and persist its conversation /
    status. Split out from the task wrapper so it can be driven from a test."""
    automation = repo.get_by_slug(session, slug)
    if automation is None:
        logger.warning(f"generate_automation: automation {slug!r} not found")
        return

    model = llm_config.get_model(session)
    api_key = api_keys.get(llm_config.selected_model_provider(session))
    if not api_key:
        text = f"No API key configured. Add your {llm_config.selected_provider_label(session)} API key in Settings → AI Generation."
        repo.add_message(session, automation.id, CONVERSATION_TYPE_ERROR, text)
        repo.set_status(session, slug, AUTOMATION_STATUS_FAILED)
        return

    automation_id = automation.id
    user_message = build_automation_user_message(
        message,
        slug=slug,
        locale=get_saved_locale(session) or DEFAULT_LOCALE,
        name=automation.name,
        current_code=automation.working_code or automation.published_code or "",
    )

    try:
        selector_mode = False
        if automation.sync:
            column = sync_repository.load_sync(automation)
            selector_mode = bool(column.config.selection and column.config.selection.kind == SELECTION_SCRIPT)
        history = builder_history((m.type, m.content) for m in automation.messages)
        agent = create_automation_builder_agent(slug, model=model, api_key=api_key, clients=clients, session=session,
                                                selector_mode=selector_mode, history=history)
        # The model call takes a while, and the web app can change or delete rows meanwhile:
        # drop what was read above, so the tools and the writes below read it again.
        session.rollback()
        for event in agent.run_events(user_message, should_cancel=should_cancel):
            if event.type == "assistant":
                repo.add_message(session, automation_id, CONVERSATION_TYPE_ASSISTANT, event.text)
            elif event.type == "tool":
                repo.add_message(
                    session, automation_id, CONVERSATION_TYPE_STATUS,
                    _TOOL_STATUS.get(event.name, "Working…"),
                )
            elif event.type == "error":
                repo.add_message(session, automation_id, CONVERSATION_TYPE_ERROR, event.text)
                repo.set_status(session, slug, AUTOMATION_STATUS_FAILED)
                return
            elif event.type == "cancelled":
                logger.info(f"generate_automation: automation {slug!r} cancelled")
                return
        repo.set_status(session, slug, AUTOMATION_STATUS_READY)
    except Exception as exc:  # surface failures onto the automation, don't crash the worker
        logger.error(f"generate_automation: automation {slug!r} failed: {exc}", exc_info=True)
        session.rollback()
        repo.add_message(session, automation_id, CONVERSATION_TYPE_ERROR, f"Generation error: {exc}")
        repo.set_status(session, slug, AUTOMATION_STATUS_FAILED)


@task_queue.implements(GENERATE_AUTOMATION)
def generate_automation_task(slug: str, message: str, *, task: TaskContext[WorkerServices]) -> None:
    def should_cancel() -> bool:
        return get_automation_status(task.session_factory, slug) != AUTOMATION_STATUS_IN_PROGRESS

    with task.session_factory() as session:
        run_automation_generation(session, slug, message, clients=task.services.model_clients, api_keys=task.services.api_keys,
                                  should_cancel=should_cancel)

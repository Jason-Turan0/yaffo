"""Background task: run the page-builder agent against a working PageVersion.

A chat request forks an IN_PROGRESS version (see
custom_page_repository.fork_version) and enqueues this task. It runs the agent,
persisting each generated widget and each assistant / status / error line onto the
version, then transitions it to READY (clean finish) or FAILED (error or token cap).
The version is the durable draft -- the run survives tab close / disconnect, and the
browser observes by polling the version instead of holding an in-request stream.

DB access follows the other background tasks: a session from the task's context, no
Flask app context. Cancel is cooperative -- the agent polls `get_version_status` between
iterations and stops when the version is CANCELLED (or has been deleted).
"""
from __future__ import annotations

from typing import Callable, Optional

from sqlalchemy.orm import Session

from yaffo.tasks.task_reads import get_version_status
from yaffo.lib.db.models import (
    CONVERSATION_TYPE_ASSISTANT,
    CONVERSATION_TYPE_ERROR,
    CONVERSATION_TYPE_STATUS,
    PAGE_VERSION_STATUS_CANCELLED,
    PAGE_VERSION_STATUS_FAILED,
    PAGE_VERSION_STATUS_READY,
)
from yaffo.lib.db.repositories import custom_page_repository as page_repo
from yaffo.lib.i18n import DEFAULT_LOCALE, get_saved_locale
from yaffo.lib.logging_config import get_logger
from yaffo.lib.site_agents import llm_config
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import ModelClients
from yaffo.lib.site_agents.agent import create_page_builder_agent
from yaffo.lib.site_agents.common.history import builder_history
from yaffo.lib.site_agents.page.prompt_generator import build_user_message
from yaffo.lib.site_agents.serializers import widget_draft
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import GENERATE_PAGE
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__, 'background_tasks')

# Friendly progress text per tool, shown as a status line in the conversation feed;
# anything not listed falls back to a generic "Working…".
_TOOL_STATUS = {
    "create_widget": "Creating widget…",
    "update_widget": "Updating widget…",
    "run_data_query": "Looking up information…",
    "get_source_schema": "Checking available fields…",
    "list_widget_templates": "Browsing templates…",
    "get_widget_template": "Picking a template…",
}


def run_generation(
    session: Session,
    version_id: int,
    message: str,
    widget_errors: Optional[dict] = None,
    *,
    clients: ModelClients,
    api_keys: ApiKeys,
    should_cancel: Callable[[], bool],
) -> None:
    """Run the agent against a version and persist its widgets / conversation /
    status. Split out from the task wrapper so it can be driven directly from a test
    or script."""
    widget_errors = widget_errors or {}
    version = page_repo.get_version(session, version_id)
    if version is None:
        logger.warning(f"generate_page: version {version_id} not found")
        return
    page = version.page

    # Resolve the model + key here (the worker has no app context, so the agent and
    # client take them explicitly rather than reaching for db.session / a global).
    model = llm_config.get_model(session)
    api_key = api_keys.get(llm_config.selected_model_provider(session))
    if not api_key:
        message_text = f"No API key configured. Add your {llm_config.selected_provider_label(session)} API key in Settings → AI Generation."
        page_repo.add_version_message(session, version_id, CONVERSATION_TYPE_ERROR, message_text)
        page_repo.set_version_status(session, version_id, PAGE_VERSION_STATUS_FAILED, error=message_text, completed=True)
        return

    current_widgets = [widget_draft(w) for w in version.widgets]
    user_message = build_user_message(
        message,
        locale=get_saved_locale(session) or DEFAULT_LOCALE,
        page_title=page.title,
        page_subtitle=page.subtitle,
        widgets=current_widgets,
        widget_errors=widget_errors,
    )

    try:
        history = builder_history((m.type, m.content) for m in version.messages)
        agent = create_page_builder_agent(version_id, model=model, api_key=api_key, clients=clients, session=session,
                                          history=history)
        # The model call takes a while, and the web app can change or delete rows meanwhile:
        # drop what was read above, so the tools and the writes below read it again.
        session.rollback()
        for event in agent.run_events(user_message, should_cancel=should_cancel):
            if event.type == "assistant":
                page_repo.add_version_message(session, version_id, CONVERSATION_TYPE_ASSISTANT, event.text)
            elif event.type == "tool":
                # The widget tool persists its own changes into the version; the task
                # just records the progress line.
                page_repo.add_version_message(
                    session, version_id, CONVERSATION_TYPE_STATUS,
                    _TOOL_STATUS.get(event.name, "Working…"),
                )
            elif event.type == "error":
                page_repo.add_version_message(session, version_id, CONVERSATION_TYPE_ERROR, event.text)
                page_repo.set_version_status(
                    session, version_id, PAGE_VERSION_STATUS_FAILED, error=event.text, completed=True
                )
                return
            elif event.type == "cancelled":
                # The cancel route deletes the version and reverts; nothing to persist.
                logger.info(f"generate_page: version {version_id} cancelled")
                return
        page_repo.set_version_status(session, version_id, PAGE_VERSION_STATUS_READY, completed=True)
    except Exception as exc:  # surface failures onto the version, don't crash the worker
        logger.error(f"generate_page: version {version_id} failed: {exc}", exc_info=True)
        session.rollback()
        page_repo.add_version_message(session, version_id, CONVERSATION_TYPE_ERROR, f"Generation error: {exc}")
        page_repo.set_version_status(
            session, version_id, PAGE_VERSION_STATUS_FAILED, error=str(exc), completed=True
        )


@task_queue.implements(GENERATE_PAGE)
def generate_page_task(version_id: int, message: str, widget_errors: Optional[dict] = None, *, task: TaskContext[WorkerServices]):
    def should_cancel() -> bool:
        return get_version_status(task.session_factory, version_id) == PAGE_VERSION_STATUS_CANCELLED

    with task.session_factory() as session:
        run_generation(session, version_id, message, widget_errors, clients=task.services.model_clients, api_keys=task.services.api_keys,
                       should_cancel=should_cancel)

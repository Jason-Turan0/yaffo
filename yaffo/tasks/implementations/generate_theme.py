"""Background task: run the theme-builder agent against a custom theme.

A chat request records the prompt, flips the theme to IN_PROGRESS, and enqueues this
task (see routes/themes_page.themes_chat). It runs the agent, persisting each
assistant / status / error line onto the theme's transcript, then transitions it to
READY (clean finish) or FAILED (error or token cap). The theme is the durable draft --
the run survives tab close / disconnect, and the browser observes by polling the theme
(routes/themes_page.themes_status) instead of holding an in-request stream.

The agent's theme tool writes the generated CSS into the theme's working_theme as a
side effect (the same way the page builder's widget tool writes widgets); this task
only records the conversation and drives the status transitions.

DB access follows the other background tasks: a session from the task's context, no
Flask app context. themes persistence takes that session explicitly. Cancel is cooperative -- the
agent polls `get_theme_status` between iterations and stops when the theme is no longer
IN_PROGRESS (cancelled or deleted).
"""
from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from yaffo.lib import themes
from yaffo.tasks.task_reads import get_theme_status
from yaffo.lib.db.models import (
    CONVERSATION_TYPE_ASSISTANT,
    CONVERSATION_TYPE_ERROR,
    CONVERSATION_TYPE_STATUS,
    PAGE_VERSION_STATUS_FAILED,
    PAGE_VERSION_STATUS_IN_PROGRESS,
    PAGE_VERSION_STATUS_READY,
)
from yaffo.lib.i18n import DEFAULT_LOCALE, get_saved_locale
from yaffo.lib.logging_config import get_logger
from yaffo.lib.site_agents import llm_config
from yaffo.lib.site_agents.api_keys import ApiKeys
from yaffo.lib.site_agents.model_clients import ModelClients
from yaffo.lib.site_agents.agent import create_theme_builder_agent
from yaffo.lib.site_agents.common.history import builder_history
from yaffo.lib.site_agents.theme.prompt_generator.theme_user_prompt import build_theme_user_message
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import GENERATE_THEME
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__, 'background_tasks')

# Friendly progress text per tool, shown as a status line in the conversation feed;
# anything not listed falls back to a generic "Working…".
_TOOL_STATUS = {
    "write_theme": "Designing the theme…",
    "list_themes": "Browsing themes…",
    "get_theme": "Studying a theme…",
}


def run_theme_generation(
    session: Session,
    slug: str,
    message: str,
    *,
    clients: ModelClients,
    api_keys: ApiKeys,
    should_cancel: Callable[[], bool],
) -> None:
    """Run the agent against a custom theme and persist its conversation / status.
    Split out from the task wrapper so it can be driven directly from a test or
    script."""
    theme = themes.get_custom_theme(slug, session)
    if theme is None:
        logger.warning(f"generate_theme: theme {slug!r} not found")
        return

    # Resolve the model + key here (the worker has no app context, so the agent and
    # client take them explicitly rather than reaching for db.session / a global).
    model = llm_config.get_model(session)
    api_key = api_keys.get(llm_config.selected_model_provider(session))
    if not api_key:
        message_text = f"No API key configured. Add your {llm_config.selected_provider_label(session)} API key in Settings → AI Generation."
        themes.add_theme_message(slug, CONVERSATION_TYPE_ERROR, message_text, session)
        themes.set_theme_status(slug, PAGE_VERSION_STATUS_FAILED, session)
        return

    # Edit with sight of the current CSS: the working draft if a generation already
    # produced one, else the published theme (empty for a brand-new theme).
    current = theme.working_theme or theme.published_theme
    user_message = build_theme_user_message(
        message,
        slug=slug,
        locale=get_saved_locale(session) or DEFAULT_LOCALE,
        label=theme.label,
        tokens_css=current.tokens_css if current else "",
        skin_css=current.skin_css if current else "",
    )

    try:
        history = builder_history((m.type, m.content) for m in theme.conversations)
        agent = create_theme_builder_agent(slug, model=model, api_key=api_key, clients=clients, session=session,
                                           history=history)
        # The model call takes a while, and the web app can change or delete rows meanwhile:
        # drop what was read above, so the tools and the writes below read it again.
        session.rollback()
        for event in agent.run_events(user_message, should_cancel=should_cancel):
            if event.type == "assistant":
                themes.add_theme_message(slug, CONVERSATION_TYPE_ASSISTANT, event.text, session)
            elif event.type == "tool":
                # The theme tool persists its CSS into the theme's working_theme; the
                # task just records the progress line.
                themes.add_theme_message(
                    slug, CONVERSATION_TYPE_STATUS,
                    _TOOL_STATUS.get(event.name, "Working…"), session,
                )
            elif event.type == "error":
                themes.add_theme_message(slug, CONVERSATION_TYPE_ERROR, event.text, session)
                themes.set_theme_status(slug, PAGE_VERSION_STATUS_FAILED, session)
                return
            elif event.type == "cancelled":
                # The cancel route flags the theme; nothing to persist here.
                logger.info(f"generate_theme: theme {slug!r} cancelled")
                return
        themes.set_theme_status(slug, PAGE_VERSION_STATUS_READY, session)
    except Exception as exc:  # surface failures onto the theme, don't crash the worker
        logger.error(f"generate_theme: theme {slug!r} failed: {exc}", exc_info=True)
        session.rollback()
        themes.add_theme_message(slug, CONVERSATION_TYPE_ERROR, f"Generation error: {exc}", session)
        themes.set_theme_status(slug, PAGE_VERSION_STATUS_FAILED, session)


@task_queue.implements(GENERATE_THEME)
def generate_theme_task(slug: str, message: str, *, task: TaskContext[WorkerServices]) -> None:
    def should_cancel() -> bool:
        return get_theme_status(task.session_factory, slug) != PAGE_VERSION_STATUS_IN_PROGRESS

    with task.session_factory() as session:
        run_theme_generation(session, slug, message, clients=task.services.model_clients, api_keys=task.services.api_keys,
                             should_cancel=should_cancel)

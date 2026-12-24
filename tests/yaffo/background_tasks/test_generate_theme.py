"""Unit tests for the generate_theme background task (run_theme_generation).

Drives the task's core against a throwaway SQLite database with a scripted model, so the
real agent and its tools run without a worker, an app context, or a provider. Mirrors
test_generate_page.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib import themes
from yaffo.tasks.implementations import generate_theme as task
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    CONVERSATION_TYPE_ASSISTANT,
    CONVERSATION_TYPE_USER,
    PAGE_VERSION_STATUS_CANCELLED,
    PAGE_VERSION_STATUS_FAILED,
    PAGE_VERSION_STATUS_IN_PROGRESS,
    PAGE_VERSION_STATUS_READY,
)
from yaffo.taskq import TaskContext
from tests.yaffo.fakes import ScriptedModelClients, says, uses_tool
from yaffo.lib.themes import CustomTheme, ThemeAssets

pytestmark = pytest.mark.unit

SLUG = "vapor-wave"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    """A configured key by default; the agent is stubbed so it's never used to call
    a model, but run_theme_generation resolves it up front (and fails closed without)."""
    monkeypatch.setattr("yaffo.lib.site_agents.llm_config.get_api_key", lambda *a, **k: "test-key")


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess
    engine.dispose()


@pytest.fixture
def theme(session):
    """A custom theme already flipped to IN_PROGRESS (as the chat route leaves it
    before enqueuing the task)."""
    themes.save_custom_theme(
        CustomTheme(
            slug=SLUG,
            label="Vapor Wave",
            status=PAGE_VERSION_STATUS_IN_PROGRESS,
            conversations=[],
            published_theme=ThemeAssets(tokens_css=f'[data-theme="{SLUG}"] {{\n}}\n'),
            working_theme=None,
        ),
        session,
    )
    return SLUG


TOKENS = f'[data-theme="{SLUG}"] {{ --color-primary: #ff00ff; }}'


def _no_cancel():
    return False


def _reload(session, slug=SLUG):
    return themes.get_custom_theme(slug, session)


def _run(session, slug, clients, message="go", should_cancel=_no_cancel):
    task.run_theme_generation(session, slug, message, clients=clients, should_cancel=should_cancel)
    return _reload(session, slug)


class TestHappyPath:
    def test_saves_the_draft_and_marks_the_theme_ready(self, session, theme):
        saved = _run(session, theme, ScriptedModelClients(
            uses_tool("write_theme", {"tokens_css": TOKENS}, text="Working on it."), says("Here is a neon theme.")))

        assert saved.status == PAGE_VERSION_STATUS_READY
        assert saved.working_theme.tokens_css == TOKENS
        assert [(m.type, m.content) for m in saved.conversations] == [
            ("assistant", "Working on it."), ("status", "Designing the theme…"), ("assistant", "Here is a neon theme.")]

    def test_unknown_tool_uses_generic_status(self, session, theme):
        saved = _run(session, theme, ScriptedModelClients(uses_tool("mystery_tool"), says("Done.")))

        assert ("status", "Working…") in [(m.type, m.content) for m in saved.conversations]


class TestFailure:
    def test_an_answer_cut_off_at_the_token_limit_fails_the_theme(self, session, theme):
        saved = _run(session, theme, ScriptedModelClients(says("Here is", stop_reason="max_tokens")))

        assert saved.status == PAGE_VERSION_STATUS_FAILED
        assert any(m.type == "error" and "output token limit" in m.content for m in saved.conversations)

    def test_missing_api_key_fails_closed(self, session, theme, monkeypatch):
        monkeypatch.setattr("yaffo.lib.site_agents.llm_config.get_api_key", lambda *a, **k: None)
        clients = ScriptedModelClients()

        saved = _run(session, theme, clients)

        assert clients.created == []
        assert saved.status == PAGE_VERSION_STATUS_FAILED
        assert any(m.type == "error" and "API key" in m.content for m in saved.conversations)

    def test_unexpected_exception_marks_failed(self, session, theme):
        saved = _run(session, theme, ScriptedModelClients(RuntimeError("kaboom")))

        assert saved.status == PAGE_VERSION_STATUS_FAILED
        assert any(m.type == "error" and "kaboom" in m.content for m in saved.conversations)


def test_cancelling_leaves_the_theme_in_progress(session, theme):
    # The cancel route owns the terminal status.
    saved = _run(session, theme, ScriptedModelClients(), should_cancel=lambda: True)
    assert saved.status == PAGE_VERSION_STATUS_IN_PROGRESS


def test_missing_theme_is_a_noop(session):
    clients = ScriptedModelClients()
    assert _run(session, "nope", clients) is None
    assert clients.created == []


class TestProgressLabelsCoverAgentTools:
    """The conversation feed shows a friendly status line per tool the agent calls
    (_TOOL_STATUS); anything unmapped falls back to "Working…". Keep the map in sync
    with the theme agent's real tool set so a new/renamed tool gets a label."""

    def _agent_tool_names(self) -> set[str]:
        from yaffo.lib.site_agents.theme.tool_providers.theme_tool import ThemeToolProvider
        from yaffo.lib.site_agents.theme.tool_providers.theme_catalog_tool import ThemeCatalogToolProvider

        session = object()  # get_tools doesn't touch the session
        providers = [
            ThemeToolProvider(SLUG, session=session),
            ThemeCatalogToolProvider(session=session),
        ]
        return {tool.name for provider in providers for tool in provider.get_tools()}

    def test_every_agent_tool_has_a_progress_label(self):
        missing = self._agent_tool_names() - set(task._TOOL_STATUS)
        assert not missing, f"_TOOL_STATUS is missing progress text for: {sorted(missing)}"


def test_a_follow_up_sends_the_earlier_turns(session, theme):
    themes.add_theme_message(theme, CONVERSATION_TYPE_USER, "neon colors", session)
    themes.add_theme_message(theme, CONVERSATION_TYPE_ASSISTANT, "Went with pink and cyan.", session)
    themes.add_theme_message(theme, CONVERSATION_TYPE_USER, "darker", session)
    clients = ScriptedModelClients(says("Done."))

    _run(session, theme, clients, "darker")

    assert clients.model.history == [("user", "neon colors"), ("assistant", "Went with pink and cyan.")]


def test_the_task_sees_a_cancel_the_web_app_commits_mid_run(session, theme):
    def cancel_meanwhile():
        themes.set_theme_status(theme, PAGE_VERSION_STATUS_CANCELLED, session)
        return uses_tool("list_themes", text="Working on it.")

    clients = ScriptedModelClients(cancel_meanwhile)
    services = SimpleNamespace(model_clients=clients)

    task.generate_theme_task(theme, "go", task=TaskContext("t1", sessionmaker(session.get_bind()), services))

    session.expire_all()
    saved = _reload(session)
    assert saved.status == PAGE_VERSION_STATUS_CANCELLED  # adding the messages kept the cancel
    assert [m.content for m in saved.conversations] == ["Working on it.", "Browsing themes…"]

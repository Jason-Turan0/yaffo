"""Unit tests for the generate_page background task (run_generation).

Drives the task's core against a throwaway SQLite database with a scripted model, so the
real agent and its tools run without a worker, an app context, or a provider.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.tasks.implementations import generate_page as task
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    Conversation,
    PAGE_VERSION_STATUS_FAILED,
    PAGE_VERSION_STATUS_IN_PROGRESS,
    PAGE_VERSION_STATUS_READY,
)
from yaffo.lib.db.models import ApplicationSettings
from yaffo.lib.db.repositories import custom_page_repository as repo
from yaffo.taskq import TaskContext
from tests.yaffo.fakes import ScriptedModelClients, says, uses_tool
from yaffo.lib.site_agents.model_clients import AgentLimits

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    """A configured key by default; the agent is stubbed so it's never used to call
    a model, but run_generation now resolves it up front (and fails closed without)."""
    monkeypatch.setattr("yaffo.lib.site_agents.llm_config.get_api_key", lambda *a, **k: "test-key")


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess
    engine.dispose()


@pytest.fixture
def version(session):
    """A fresh page forked to an empty IN_PROGRESS working version."""
    page = repo.create_page(session, "Trip", subtitle="maine")
    return repo.fork_version(session, page.id)


WIDGET = {"title": "Gallery", "data_query": {}, "html": "<div></div>"}


def _no_cancel():
    return False


def _run(session, version_id, clients, message="go", should_cancel=_no_cancel):
    task.run_generation(session, version_id, message, clients=clients, should_cancel=should_cancel)
    return repo.get_version(session, version_id)


class TestHappyPath:
    def test_saves_the_widget_and_marks_the_version_ready(self, session, version):
        fetched = _run(session, version.id, ScriptedModelClients(
            uses_tool("create_widget", WIDGET, text="Working on it."), says("Here is a gallery.")))

        assert fetched.status == PAGE_VERSION_STATUS_READY
        assert fetched.completed_at is not None
        assert [w.title for w in fetched.widgets] == ["Gallery"]
        assert [(m.type, m.content) for m in fetched.messages] == [
            ("assistant", "Working on it."), ("status", "Creating widget…"), ("assistant", "Here is a gallery.")]

    def test_a_data_query_adds_a_status_line_but_no_widget(self, session, version):
        fetched = _run(session, version.id, ScriptedModelClients(
            uses_tool("get_source_schema"), uses_tool("run_data_query"), says("Done.")))

        assert fetched.widgets == []
        assert ("status", "Looking up information…") in [(m.type, m.content) for m in fetched.messages]


class TestFailure:
    def test_an_answer_cut_off_at_the_token_limit_fails_the_version(self, session, version):
        fetched = _run(session, version.id, ScriptedModelClients(says("Here is", stop_reason="max_tokens")))

        assert fetched.status == PAGE_VERSION_STATUS_FAILED
        assert "output token limit" in fetched.error
        assert ("error", fetched.error) in [(m.type, m.content) for m in fetched.messages]

    def test_the_iteration_limit_stops_a_model_that_keeps_calling_tools(self, session, version):
        clients = ScriptedModelClients(*[uses_tool("list_widget_templates")] * 3, limits=AgentLimits(max_iterations=2))

        fetched = _run(session, version.id, clients)

        assert fetched.status == PAGE_VERSION_STATUS_FAILED
        assert "max iterations" in fetched.error

    def test_missing_api_key_fails_closed(self, session, version, monkeypatch):
        monkeypatch.setattr("yaffo.lib.site_agents.llm_config.get_api_key", lambda *a, **k: None)
        clients = ScriptedModelClients()

        fetched = _run(session, version.id, clients)

        assert clients.created == []
        assert fetched.status == PAGE_VERSION_STATUS_FAILED
        assert any(m.type == "error" and "API key" in m.content for m in fetched.messages)

    def test_unexpected_exception_marks_failed(self, session, version):
        fetched = _run(session, version.id, ScriptedModelClients(RuntimeError("kaboom")))

        assert fetched.status == PAGE_VERSION_STATUS_FAILED
        assert "kaboom" in fetched.error
        assert any(m.type == "error" and "kaboom" in m.content for m in fetched.messages)


class TestCancellation:
    def test_cancelling_leaves_the_version_in_progress(self, session, version):
        # The cancel route owns deleting the version and reverting.
        fetched = _run(session, version.id, ScriptedModelClients(), should_cancel=lambda: True)

        assert fetched.status == PAGE_VERSION_STATUS_IN_PROGRESS
        assert fetched.completed_at is None


def test_missing_version_is_a_noop(session):
    clients = ScriptedModelClients()
    assert _run(session, 9999, clients) is None
    assert clients.created == []


class TestLocale:
    """The worker has no request context, so the task resolves the saved application
    locale itself and feeds it to the user turn as the response-language fallback."""

    def test_saved_locale_rides_in_the_user_turn(self, session, version):
        session.add(ApplicationSettings(name="locale", type="string", value="de"))
        session.commit()
        clients = ScriptedModelClients(says("Fertig."))
        _run(session, version.id, clients)
        assert "<application_locale>de</application_locale>" in clients.model.user_messages[0]

    def test_defaults_to_english_without_a_saved_locale(self, session, version):
        clients = ScriptedModelClients(says("Done."))
        _run(session, version.id, clients)
        assert "<application_locale>en</application_locale>" in clients.model.user_messages[0]


class TestProgressLabelsCoverAgentTools:
    """The conversation feed shows a friendly status line per tool the agent calls
    (_TOOL_STATUS); anything unmapped falls back to "Working…". Keep the map in sync
    with the page agent's real tool set so a new/renamed tool gets a label."""

    def _agent_tool_names(self) -> set[str]:
        from yaffo.lib.site_agents.common.tool_providers.data_query_tool import DataQueryToolProvider
        from yaffo.lib.site_agents.page.tool_providers.widget_template_tool import WidgetTemplateToolProvider
        from yaffo.lib.site_agents.page.tool_providers.widget_tool import WidgetToolProvider

        session = object()  # get_tools doesn't touch the session
        providers = [
            DataQueryToolProvider(session=session),
            WidgetTemplateToolProvider(),
            WidgetToolProvider(1, session=session),
        ]
        return {tool.name for provider in providers for tool in provider.get_tools()}

    def test_every_agent_tool_has_a_progress_label(self):
        missing = self._agent_tool_names() - set(task._TOOL_STATUS)
        assert not missing, f"_TOOL_STATUS is missing progress text for: {sorted(missing)}"


def test_a_follow_up_sends_the_earlier_turns(session, version):
    repo.add_version_message(session, version.id, "user", "make a gallery")
    repo.add_version_message(session, version.id, "assistant", "Here is a gallery.")
    repo.add_version_message(session, version.id, "user", "add captions")
    clients = ScriptedModelClients(says("Done."))

    _run(session, version.id, clients, "add captions")

    assert clients.model.history == [("user", "make a gallery"), ("assistant", "Here is a gallery.")]


class TestTask:
    """The task itself, with the web app's side played by a session of its own."""

    def _task(self, session, clients):
        return TaskContext("t1", sessionmaker(session.get_bind()), SimpleNamespace(model_clients=clients))

    def test_sees_a_cancel_the_web_app_commits_mid_run(self, session, version):
        version_id = version.id

        def cancel_meanwhile():
            repo.delete_version(session, version_id)
            return uses_tool("list_widget_templates")

        clients = ScriptedModelClients(cancel_meanwhile)
        task.generate_page_task(version_id, "go", {}, task=self._task(session, clients))

        assert len(clients.model.tool_results) == 1  # and no second call to the model

    def test_a_version_deleted_during_the_first_model_call_gets_no_messages(self, session, version):
        # SQLite reuses freed ids, so a leftover message would show up in a later version.
        version_id = version.id

        def delete_meanwhile():
            repo.delete_version(session, version_id)
            return says("Here is a gallery.")

        task.generate_page_task(version_id, "go", task=self._task(session, ScriptedModelClients(delete_meanwhile)))

        assert session.query(Conversation).count() == 0

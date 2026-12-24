"""assistant_run: answers a conversation's latest message and records the run.

The model is scripted, so the real agent and its tools run without a provider."""
from pathlib import Path
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.tasks.implementations import assistant_run as run_module
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    ASSISTANT_STATUS_FAILED, ASSISTANT_STATUS_IDLE, ASSISTANT_STATUS_RUNNING, JOB_STATUS_FAILED, ApplicationSettings,
    Automation, Job,
)
from yaffo.lib.db.repositories import assistant_repository as repo
from yaffo.lib.site_agents.assistant.tool_providers.web_tool import WebToolProvider
from yaffo.lib.site_agents.model_clients import AgentLimits
from yaffo.lib.site_agents.assistant import settings as assistant_settings
from yaffo.lib.site_agents.assistant.tool_providers.diagnostics.diagnostics import DiagnosticsToolProvider
from yaffo.taskq import TaskContext
from yaffo.taskq.store import Store
from tests.yaffo.fakes import ScriptedModelClients, says, uses_tool, data_folder
from tests.yaffo.fakes import api_keys_with

pytestmark = pytest.mark.unit


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess


def _data_dir(session):
    return data_folder(Path(session.get_bind().url.database).parent)


def _run(session, conversation_id, clients, should_cancel=lambda: False, api_keys=api_keys_with("test-key")):
    run_module.run_assistant_turn(session, conversation_id, clients=clients, api_keys=api_keys,
                                  data_dir=_data_dir(session),
                                  should_cancel=should_cancel)


def _provider(clients, kind):
    return next((p for p in clients.model.request["providers"] if isinstance(p, kind)), None)


def _conversation(session, *turns):
    conversation = repo.create_conversation(session, "Q")
    for kind, text in turns:
        repo.add_event(session, conversation.id, kind, text)
    repo.start_run(session, conversation.id, "m")
    return conversation.id


def _events(session, conversation_id):
    return [(e.kind, e.content, json.loads(e.payload) if e.payload else None)
            for e in repo.list_events(session, conversation_id)]


def test_records_tools_and_answer_then_goes_idle(session):
    clients = ScriptedModelClients(
        uses_tool("search_docs", {"query": "folders"}), says("  Open Settings → Media Directories.  "))
    conversation_id = _conversation(session, ("user", "How do I add folders?"))

    _run(session, conversation_id, clients)

    tool, answer = _events(session, conversation_id)[1:]
    assert tool[0] == "tool" and tool[2]["tool"] == "search_docs" and tool[2]["query"] == "folders"
    assert answer == ("assistant", "Open Settings → Media Directories.", None)
    assert repo.get_conversation(session, conversation_id).status == ASSISTANT_STATUS_IDLE
    assert "How do I add folders?" in clients.model.user_messages[0]
    assert "<application_locale>en</application_locale>" in clients.model.user_messages[0]
    assert clients.model.request["conversation_log_dir"].name == str(conversation_id)


def test_earlier_turns_are_replayed_as_history(session):
    clients = ScriptedModelClients(says("Done."))
    conversation_id = _conversation(
        session, ("user", "first"), ("assistant", "answer"), ("user", "follow-up"))

    _run(session, conversation_id, clients)

    assert clients.model.history == [("user", "first"), ("assistant", "answer")]


def test_missing_api_key_fails_with_a_code(session):
    clients = ScriptedModelClients()
    conversation_id = _conversation(session, ("user", "hi"))

    _run(session, conversation_id, clients, api_keys=api_keys_with(None))

    kind, _text, payload = _events(session, conversation_id)[-1]
    assert clients.created == []
    assert kind == "error"
    assert payload == {"code": "api_key_missing", "provider": assistant_settings.provider_label(session)}
    assert repo.get_conversation(session, conversation_id).status == ASSISTANT_STATUS_FAILED


def test_web_tools_are_enabled_only_by_the_saved_setting(session):
    clients = ScriptedModelClients(says("Done."))
    _run(session, _conversation(session, ("user", "Read this web page")), clients)
    assert _provider(clients, WebToolProvider)

    session.add(ApplicationSettings(name="assistant_web_enabled", type="string", value="false"))
    session.commit()
    _run(session, _conversation(session, ("user", "Read this web page")), clients)
    assert len(clients.created) == 2 and _provider(clients, WebToolProvider) is None


@pytest.mark.parametrize("turn, code", [
    (says("Open", stop_reason="max_tokens"), "output_limit"),
    (uses_tool("search_docs", {"query": "folders"}), "iteration_limit"),
    (None, "model_error"),
])
def test_agent_errors_are_recorded_with_codes(session, turn, code):
    conversation_id = _conversation(session, ("user", "hi"))

    _run(session, conversation_id, ScriptedModelClients(turn, limits=AgentLimits(max_iterations=1)))

    kind, _text, payload = _events(session, conversation_id)[-1]
    assert (kind, payload) == ("error", {"code": code})
    assert repo.get_conversation(session, conversation_id).status == ASSISTANT_STATUS_FAILED


def test_an_exception_fails_the_run_instead_of_the_worker(session):
    conversation_id = _conversation(session, ("user", "hi"))

    _run(session, conversation_id, ScriptedModelClients(RuntimeError("provider down")))

    kind, text, payload = _events(session, conversation_id)[-1]
    assert (kind, payload) == ("error", {"code": "run_failed"})
    assert "provider down" in text


def test_a_run_cancelled_before_it_starts_never_calls_the_model(session):
    conversation_id = _conversation(session, ("user", "hi"))
    repo.set_status(session, conversation_id, ASSISTANT_STATUS_IDLE)  # the cancel route

    _run(session, conversation_id, ScriptedModelClients(),
         should_cancel=lambda: repo.get_conversation(session, conversation_id).status != ASSISTANT_STATUS_RUNNING)

    assert [kind for kind, _t, _p in _events(session, conversation_id)] == ["user"]


def test_nothing_to_answer_settles_idle(session):
    clients = ScriptedModelClients()
    conversation_id = _conversation(session, ("user", "q"), ("assistant", "a"))

    _run(session, conversation_id, clients)

    assert clients.created == []
    assert repo.get_conversation(session, conversation_id).status == ASSISTANT_STATUS_IDLE
    assert len(_events(session, conversation_id)) == 2


def test_passes_enabled_diagnostics_and_attached_context(session):
    clients = ScriptedModelClients(says("Done."))
    conversation = repo.create_conversation(session, "Q")
    repo.add_event(session, conversation.id, "user", "Why did this fail?",
                   {"context": {"page": "Utilities → Index Photos", "error_code": "filesystem_scan_failed"}})
    repo.start_run(session, conversation.id, "m")

    _run(session, conversation.id, clients)

    diagnostics = _provider(clients, DiagnosticsToolProvider)
    assert diagnostics.groups == frozenset({"logs", "library", "files", "jobs"})
    assert assistant_settings.provider_label(session) in diagnostics.model_label
    assert "<error_code>filesystem_scan_failed</error_code>" in clients.model.user_messages[0]
    assert "<page>Utilities → Index Photos</page>" in clients.model.user_messages[0]


def test_follow_up_includes_prior_tool_evidence(session):
    clients = ScriptedModelClients(says("Done."))
    conversation_id = _conversation(session, ("user", "check"))
    repo.add_event(session, conversation_id, "tool", "", {"tool": "read_log", "detail": "disk failed"})
    repo.add_event(session, conversation_id, "assistant", "There is a disk error.")
    repo.add_event(session, conversation_id, "user", "Which disk?")
    _run(session, conversation_id, clients)
    assert "disk failed" in clients.model.history[1][1]
    assert "historical_tool_result" in clients.model.history[1][1]


# ---- contextual checks run before the model starts (context_prefetch.py) ----------------

@pytest.fixture
def queue_store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "queue.db"))
    monkeypatch.setattr(DiagnosticsToolProvider, "store", property(lambda self: store))
    return store


def _ask_from(session, context):
    conversation = repo.create_conversation(session, "Q")
    repo.add_event(session, conversation.id, "user", "Why did this fail?", {"context": context})
    repo.start_run(session, conversation.id, "m")
    return conversation.id


def test_a_failed_job_is_looked_up_before_the_model_starts(session, queue_store):
    clients = ScriptedModelClients(says("It failed."))
    session.add_all([Automation(id=1, slug="file-sync", name="File Sync", enabled=True),
                     Job(id="j1", name="file_sync", status=JOB_STATUS_FAILED, automation_id=1, message="Drive gone")])
    session.commit()
    conversation_id = _ask_from(session, {"job_id": "j1", "automation": "file-sync"})

    _run(session, conversation_id, clients)

    events = _events(session, conversation_id)
    assert [kind for kind, _, _ in events] == ["user", "tool", "tool", "assistant"]
    assert [payload["tool"] for kind, _, payload in events if kind == "tool"] == ["job_detail", "automation_runs"]
    message = clients.model.user_messages[0]
    assert "<prefetched>" in message and "Message: Drive gone" in message
    assert '<data source="automation_runs">' in message


def test_no_lookup_when_jobs_are_switched_off_or_the_job_is_gone(session, queue_store):
    clients = ScriptedModelClients(says("Done."))
    conversation_id = _ask_from(session, {"job_id": "missing"})
    _run(session, conversation_id, clients)
    assert "<prefetched>" not in clients.model.user_messages[0]
    assert [kind for kind, _, _ in _events(session, conversation_id)] == ["user", "assistant"]

    session.add_all([Job(id="j2", name="file_sync", status=JOB_STATUS_FAILED),
                     ApplicationSettings(name="assistant_diag_jobs", type="string", value="false")])
    session.commit()
    clients = ScriptedModelClients(says("Done."))
    conversation_id = _ask_from(session, {"job_id": "j2"})
    _run(session, conversation_id, clients)
    assert "<prefetched>" not in clients.model.user_messages[0]
    assert [kind for kind, _, _ in _events(session, conversation_id)] == ["user", "assistant"]


def test_the_task_drops_an_answer_the_user_cancelled(session):
    """The web app commits the cancel in its own session while the model is answering."""
    conversation_id = _conversation(session, ("user", "hi"))

    def cancel_meanwhile():
        repo.set_status(session, conversation_id, ASSISTANT_STATUS_IDLE)
        return says("more")

    clients = ScriptedModelClients(uses_tool("search_docs", {"query": "x"}, text="partial"), cancel_meanwhile)
    services = SimpleNamespace(model_clients=clients, api_keys=api_keys_with("test-key"), data_dir=_data_dir(session))

    run_module.assistant_run_task(conversation_id, task=TaskContext("t1", sessionmaker(session.get_bind()), services))

    assert [(kind, text) for kind, text, _ in _events(session, conversation_id)] == [
        ("user", "hi"), ("assistant", "partial"), ("tool", "")]

"""The generate_automation background task (run_automation_generation), with the agent
stubbed, against a throwaway SQLite database."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.tasks.implementations import generate_automation as task
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    AUTOMATION_STATUS_ACCEPTED,
    AUTOMATION_STATUS_IN_PROGRESS,
    AUTOMATION_STATUS_READY,
    CONVERSATION_TYPE_ASSISTANT,
    CONVERSATION_TYPE_STATUS,
    CONVERSATION_TYPE_USER,
    Automation,
)
from yaffo.lib.db.repositories import automation_repository as repo
from yaffo.lib.site_agents.agent import AgentEvent
from yaffo.taskq import TaskContext

pytestmark = pytest.mark.unit

SLUG = "tag-beach-photos"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setattr("yaffo.lib.site_agents.llm_config.get_api_key", lambda *a, **k: "test-key")


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess
    engine.dispose()


@pytest.fixture
def automation(session):
    row = Automation(slug=SLUG, name="Tag beach photos", status=AUTOMATION_STATUS_IN_PROGRESS,
                     working_code="tag_photos([], 'beach')")
    session.add(row)
    session.commit()
    return row


class _FakeAgent:
    def __init__(self, events):
        self._events = events

    def run_events(self, user_message, should_cancel=None):
        yield from self._events


def test_a_follow_up_sends_the_earlier_turns(session, automation, monkeypatch):
    seen = {}

    def agent(*args, **kwargs):
        seen["history"] = kwargs.get("history")
        return _FakeAgent([AgentEvent("done")])
    monkeypatch.setattr(task, "create_automation_builder_agent", agent)
    repo.add_message(session, automation.id, CONVERSATION_TYPE_USER, "tag beach photos")
    repo.add_message(session, automation.id, CONVERSATION_TYPE_STATUS, "Writing the automation…")
    repo.add_message(session, automation.id, CONVERSATION_TYPE_ASSISTANT, "Done. Skipping videos.")
    repo.add_message(session, automation.id, CONVERSATION_TYPE_USER, "also lakes")

    task.run_automation_generation(session, SLUG, "also lakes", should_cancel=lambda: False)

    assert seen["history"] == [("user", "tag beach photos"), ("assistant", "Done. Skipping videos.")]
    assert repo.get_by_slug(session, SLUG).status == AUTOMATION_STATUS_READY


def test_the_task_sees_a_cancel_the_web_app_commits_mid_run(session, automation, monkeypatch):
    polls = []

    class _Agent:
        def run_events(self, user_message, should_cancel=None):
            polls.append(should_cancel())
            repo.set_status(session, SLUG, AUTOMATION_STATUS_ACCEPTED)
            polls.append(should_cancel())
            yield AgentEvent("cancelled")

    monkeypatch.setattr(task, "create_automation_builder_agent", lambda *a, **k: _Agent())

    task.generate_automation_task(SLUG, "go", task=TaskContext("t1", sessionmaker(session.get_bind())))

    assert polls == [False, True]
    session.expire_all()
    assert repo.get_by_slug(session, SLUG).status == AUTOMATION_STATUS_ACCEPTED

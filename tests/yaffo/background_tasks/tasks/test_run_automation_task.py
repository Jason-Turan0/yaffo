"""The task that runs a custom automation's script: the script's host functions, its
progress and the run record all use the one session the task opens."""
import json

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib.trash import no_trash
from yaffo.tasks.implementations.run_automation import run_automation_code_task
from yaffo.lib.db import db
from yaffo.lib.db.models import Automation, Job, MediaItem, Tag, JOB_STATUS_COMPLETED, JOB_STATUS_FAILED
from yaffo.taskq import TaskContext
from yaffo.lib.automation import events

pytestmark = pytest.mark.unit

SERVICES = SimpleNamespace(trash=no_trash)

TAG_THEN_READ = """\
ids = ctx["media_item_ids"]
for i in range(len(ids)):
    tag_media_items([{"media_item_id": ids[i], "name": "Trip"}])
    report_progress(i + 1, len(ids))
print(len(data_query({"source": "tags"})))
"""


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    yield engine
    engine.dispose()


class _CountingFactory:
    """A plain factory, like a worker's: every call opens a separate session."""

    def __init__(self, engine):
        self.make = sessionmaker(engine)
        self.opened = 0

    def __call__(self) -> Session:
        self.opened += 1
        return self.make()


def _seed(engine, code: str) -> None:
    with Session(engine) as session:
        session.add(Automation(id=5, slug="tagger", name="Tagger", enabled=True, published_code=code))
        session.add_all([MediaItem(id=i, full_file_path=f"/p/{i}.jpg") for i in (1, 2)])
        session.commit()


def test_a_script_writes_reads_back_and_is_recorded_in_one_session(engine, monkeypatch):
    _seed(engine, TAG_THEN_READ)
    factory = _CountingFactory(engine)
    emitted = []

    def enqueue(_ref, event_type, payload):
        # A worker can pick the event up at once, so what it announces must be committed.
        with Session(engine) as other:
            tagged = {media_item_id for (media_item_id,) in other.query(Tag.media_item_id)}
        assert set(payload["media_item_ids"]) <= tagged
        emitted.append((payload["media_item_ids"], payload["origin_automation_ids"]))
    monkeypatch.setattr(events.task_queue, "enqueue", enqueue)

    payload = {"event_type": "media_indexed", "media_item_ids": [1, 2], "origin_automation_ids": [3]}
    run_automation_code_task(5, payload, task=TaskContext("task-1", factory, SERVICES))

    assert factory.opened == 1
    assert emitted == [([1], [3, 5]), ([2], [3, 5])]  # each carries the chain the loop guard reads
    with Session(engine) as session:
        job = session.get(Job, "task-1")
        assert (job.status, job.error, job.automation_id) == (JOB_STATUS_COMPLETED, None, 5)
        assert (job.task_count, job.completed_count) == (2, 2)
        assert "2" in str(json.loads(job.job_data)["output"])


def test_a_failing_script_keeps_its_finished_writes_and_fails_the_job(engine, queued):
    _seed(engine, 'tag_media_items([{"media_item_id": 1, "name": "Trip"}])\nfail("no more")\n')

    run_automation_code_task(5, None, task=TaskContext("task-1", sessionmaker(engine), SERVICES))

    assert [call[0] for call in queued.calls] == ["dispatch_event_task"]
    with Session(engine) as session:
        assert session.get(Job, "task-1").status == JOB_STATUS_FAILED
        assert session.query(Tag).count() == 1


def test_an_automation_deleted_before_its_run_is_skipped(engine):
    run_automation_code_task(5, task=TaskContext("task-1", sessionmaker(engine), SERVICES))

    with Session(engine) as session:
        assert session.query(Job).count() == 0

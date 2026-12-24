"""Unit tests for the scheduled duplicate-scan system automation: _open_scan_job
creates a find_duplicates Job (tagged with the automation) over all indexed photos,
and the handler enqueues the task with the automation id. The DB session and
repository are stubbed so the test stays fast and focuses on the wiring (Job shape),
not perceptual hashing.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.tasks.implementations import duplicate_scan as mod
from yaffo.lib.db import db
from yaffo.lib.db.models import JOB_STATUS_PENDING, Automation, Job, MediaItem
from yaffo.taskq import TaskContext

pytestmark = pytest.mark.unit


class _FakeSession:
    def __init__(self):
        self.added = []
        self.committed = False

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.committed = True


def test_open_scan_job_creates_tagged_job(monkeypatch):
    session = _FakeSession()
    monkeypatch.setattr(mod.media_repository, "get_all_media_item_paths", lambda s: ["/a.jpg", "/b.jpg"])

    opened = mod._open_scan_job(session, automation_id=7)

    assert opened is not None
    job_id, file_paths = opened
    assert file_paths == ["/a.jpg", "/b.jpg"]
    assert len(session.added) == 1
    job = session.added[0]
    assert job.id == job_id
    assert job.name == "find_duplicates"
    assert job.status == JOB_STATUS_PENDING
    assert job.task_count == 2
    assert job.automation_id == 7
    assert session.committed is True


def test_open_scan_job_noop_when_no_photos(monkeypatch):
    session = _FakeSession()
    monkeypatch.setattr(mod.media_repository, "get_all_media_item_paths", lambda s: [])

    assert mod._open_scan_job(session, automation_id=7) is None
    assert session.added == []


def test_empty_automation_scan_records_run(monkeypatch, queued):
    automation = SimpleNamespace(id=7)
    calls = []

    class FakeSession:
        def __enter__(self):
            return SimpleNamespace(get=lambda model, key: automation if model is Automation else None)

        def __exit__(self, *exc_info):
            pass

    monkeypatch.setattr(mod, "_open_scan_job", lambda session, automation_id, ids, job_id: None)
    monkeypatch.setattr(mod, "record_run",
                        lambda session, target, work, media_item_ids, job_id: calls.append((target, media_item_ids)))

    mod.duplicate_scan_task(automation_id=7, media_item_ids=[], task=TaskContext("run", FakeSession))

    assert calls == [(automation, [])]
    assert queued.calls == []


def test_a_scan_commits_its_job_and_then_queues_the_hashing(tmp_path, queued):
    """The hashing is queued, not run here, and names the Job by the scan's own task id."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([MediaItem(id=1, full_file_path="/a.jpg"), MediaItem(id=2, full_file_path="/b.jpg")])
        session.commit()

    mod.duplicate_scan_task(media_item_ids=[2], task=TaskContext("scan-1", sessionmaker(engine)))

    [sig] = queued.signatures
    assert sig.task_name == "find_duplicates_task"
    assert (sig.args, sig.kwargs) == ((), {"job_id": "scan-1", "file_paths": ["/b.jpg"]})
    with Session(engine) as session:
        assert session.get(Job, "scan-1").status == JOB_STATUS_PENDING
    engine.dispose()

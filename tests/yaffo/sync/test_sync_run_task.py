"""The sync run as the run history sees it (a Job with outcome codes), and the delete
paths that queue removals and announce them."""
import json

from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from yaffo.lib.trash import no_trash
from yaffo.tasks.implementations import sync_run
from yaffo.lib.db.models import (
    Job, SyncItem, EVENT_MEDIA_DELETED, JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, SYNC_ITEM_REMOVING,
)
from yaffo.lib.db.repositories import media_repository
from yaffo.lib.sync import deletes, setup
from yaffo.lib.sync.run_common import RunResult
from yaffo.lib.sync.schemas import Selection
from yaffo.lib.indexing.index_photos import delete_orphaned_media_items
from yaffo.taskq import TaskContext
from tests.yaffo.fakes import FakeExifTool, no_peer_transport
from yaffo.lib import job_codes as codes
from yaffo.lib.secrets import InMemorySecrets

pytestmark = pytest.mark.unit


@pytest.fixture
def target(session, add_photo, album, tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    automation = setup.create_sync(session, "For Mom", adapter_id=2)
    setup.set_options(session, automation, {"folder": str(folder)})
    setup.set_selection(session, automation,
                        Selection(kind="album", album_id=album("For Mom", [add_photo("a.jpg")]).id))
    setup.turn_on(session, automation)
    return automation


def test_a_run_is_recorded_as_a_completed_job_with_its_counts(session, target, secrets):
    job = sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)

    assert job.status == JOB_STATUS_COMPLETED and job.automation_id == target.id
    data = json.loads(job.job_data)
    assert data["outcome"] == codes.OUTCOME_SYNC_SENT and data["sent"] == 1
    assert "problem" not in data
    assert job.completed_at is not None


def test_run_progress_ignores_text_summary_params(session, target, monkeypatch, secrets):
    result = RunResult(outcome=codes.OUTCOME_SYNC_IMPORTED,
                       params={"imported": 3, "linked": 1, "unchanged": 2, "path": "lan"})
    monkeypatch.setattr(sync_run, "run_sync", lambda *args: result)

    job = sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)

    assert job.status == JOB_STATUS_COMPLETED
    assert (job.task_count, job.completed_count) == (4, 4)
    assert json.loads(job.job_data)["path"] == "lan"


def test_a_running_job_shows_its_progress_between_batches(session, target, monkeypatch, secrets):
    seen: list[tuple[int, int]] = []
    write = sync_run._write_progress

    def spy(session_, job_id, done, total):
        write(session_, job_id, done, total)
        job = session_.get(Job, job_id)
        seen.append((job.completed_count, job.task_count))
    monkeypatch.setattr(sync_run, "_write_progress", spy)

    sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)

    assert seen == [(0, 1), (1, 1)]


def test_a_setup_change_shows_as_needing_consent(session, target, tmp_path, secrets):
    other = tmp_path / "other"
    other.mkdir()
    setup.set_options(session, target, {"folder": str(other)})

    job = sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)

    data = json.loads(job.job_data)
    assert (data["outcome"], data["problem"]) == (codes.OUTCOME_SYNC_NOT_RUN, codes.PROBLEM_SYNC_NEEDS_CONSENT)


def test_an_engine_crash_fails_the_job_instead_of_the_worker(session, target, monkeypatch, secrets):
    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(sync_run, "run_sync", boom)

    job = sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)

    assert job.status == JOB_STATUS_FAILED and job.error == "disk on fire"
    assert json.loads(job.job_data)["problem"] == codes.PROBLEM_TASK_ERROR


def test_a_run_the_service_stopped_records_why(session, target, monkeypatch, secrets):
    stopped = RunResult(outcome=codes.OUTCOME_SYNC_SENT, problem=codes.PROBLEM_SYNC_STOPPED,
                        problem_params={"code": "retry_later"}, error="graph 503")
    monkeypatch.setattr(sync_run, "run_sync", lambda *args: stopped)

    job = sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)

    data = json.loads(job.job_data)
    assert (data["problem"], data["problem_params"]) == (codes.PROBLEM_SYNC_STOPPED, {"code": "retry_later"})
    assert job.error == "graph 503"


def test_a_finished_run_is_not_repeated_on_a_queue_retry(session, target, secrets):
    sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)
    assert sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash) is None
    assert session.query(Job).count() == 1


def test_the_task_runs_the_sync_and_keys_its_job_by_the_task_id(session, target):
    sync_run.sync_run_task(target.id, task=TaskContext("task-1", sessionmaker(session.get_bind()), SimpleNamespace(
        exiftool=FakeExifTool(), secrets=InMemorySecrets(), peer_transport=no_peer_transport, trash=no_trash)))

    job = session.get(Job, "task-1")
    assert job.status == JOB_STATUS_COMPLETED and job.automation_id == target.id
    assert session.query(SyncItem).count() == 1


def test_the_task_ignores_an_automation_that_is_gone_or_not_a_sync(session, target):
    context = TaskContext("task-1", sessionmaker(session.get_bind()), SimpleNamespace(
        exiftool=FakeExifTool(), secrets=InMemorySecrets(), peer_transport=no_peer_transport, trash=no_trash))
    target.sync = None
    session.commit()

    sync_run.sync_run_task(target.id, task=context)
    sync_run.sync_run_task(999, task=context)

    assert session.query(Job).count() == 0


@pytest.mark.parametrize("delete", ["ui_or_automation", "file_vanished"])
def test_every_delete_path_queues_removals_and_announces_them(session, target, monkeypatch, delete, secrets):
    announced: list[tuple[str, dict]] = []
    monkeypatch.setattr(deletes, "emit_event", lambda event, payload: announced.append((event, payload)))
    sync_run.run_and_record_sync(session, target, "run-1", FakeExifTool(), secrets, no_peer_transport, no_trash)
    photo_id = session.query(SyncItem).one().media_item_id

    if delete == "ui_or_automation":
        media_repository.delete_media_items(session, [photo_id])
    else:
        delete_orphaned_media_items(session, [photo_id])

    row = session.query(SyncItem).one()
    assert (row.status, row.media_item_id) == (SYNC_ITEM_REMOVING, None)
    assert announced == [(EVENT_MEDIA_DELETED, {"media_item_ids": [photo_id], "sync_automation_ids": [target.id]})]

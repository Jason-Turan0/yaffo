"""Cancellation endings for the duplicate tasks and the chord finalizer: a cancelled
job stays CANCELLED (never overwritten to COMPLETED) and gets completed_at once its
work has ended, which is what turns "Stopping" into "Cancelled"."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib.trash import no_trash
from yaffo.tasks.job_completion import finalize_job
from yaffo.tasks.implementations import duplicate_scan
from yaffo.tasks.implementations import find_duplicates as find_mod
from yaffo.tasks.implementations import remove_duplicates as remove_mod
from yaffo.lib.db import db
from yaffo.lib.db.models import Job, JOB_STATUS_CANCELLED, JOB_STATUS_RUNNING
from yaffo.taskq import TaskContext
from tests.yaffo.fakes import FakeFfmpeg

pytestmark = pytest.mark.unit


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    db.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def context(engine) -> TaskContext:
    return TaskContext("task-1", sessionmaker(engine), SimpleNamespace(ffmpeg=FakeFfmpeg(), trash=no_trash))


def _job(engine, status, task_count=0):
    with Session(engine) as s:
        s.add(Job(id="j", name="remove_duplicates", status=status, task_count=task_count,
                  completed_count=0, error_count=0, cancelled_count=0))
        s.commit()


def _read(engine) -> Job:
    with Session(engine) as s:
        job = s.get(Job, "j")
        s.expunge(job)
        return job


def test_remove_cancelled_mid_run_stays_cancelled_and_stops(engine, context, tmp_path, monkeypatch):
    _job(engine, JOB_STATUS_RUNNING, task_count=25)
    statuses = iter([JOB_STATUS_RUNNING, JOB_STATUS_RUNNING, JOB_STATUS_CANCELLED])

    def cancel_on_second_check(session_factory, job_id):
        status = next(statuses)
        if status == JOB_STATUS_CANCELLED:
            with Session(engine) as s:
                s.get(Job, "j").status = JOB_STATUS_CANCELLED
                s.commit()
        return status
    monkeypatch.setattr(remove_mod, "get_job_status", cancel_on_second_check)

    remove_mod.remove_duplicates_task("j", [str(tmp_path / f"gone{i}.jpg") for i in range(25)], "trash",
                                      task=context)

    job = _read(engine)
    assert job.status == JOB_STATUS_CANCELLED
    assert job.cancelled_count == 5 and job.completed_at is not None  # start check, 10 ok, 20 cancelled


def test_a_cancel_after_the_last_check_is_not_overwritten(engine, context, tmp_path, monkeypatch):
    """The final write decides COMPLETED vs CANCELLED in the UPDATE, so a cancel that
    lands after the task's last check survives."""
    _job(engine, JOB_STATUS_CANCELLED, task_count=2)
    monkeypatch.setattr(remove_mod, "get_job_status", lambda session_factory, job_id: JOB_STATUS_RUNNING)

    remove_mod.remove_duplicates_task("j", [str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")], "trash", task=context)

    job = _read(engine)
    assert job.status == JOB_STATUS_CANCELLED and job.completed_at is not None


@pytest.mark.parametrize("run", [
    lambda context: find_mod.find_duplicates_task("j", ["/a.jpg"], task=context),
    lambda context: remove_mod.remove_duplicates_task("j", ["/a.jpg"], "trash", task=context),
])
def test_a_task_cancelled_before_it_starts_marks_the_job_stopped(engine, context, run):
    _job(engine, JOB_STATUS_CANCELLED)

    run(context)

    job = _read(engine)
    assert job.status == JOB_STATUS_CANCELLED and job.completed_at is not None


def test_finalize_stamps_a_cancelled_chord_job_without_completing_it(engine, context):
    _job(engine, JOB_STATUS_CANCELLED)

    finalize_job(context.session_factory, "j")

    job = _read(engine)
    assert job.status == JOB_STATUS_CANCELLED and job.completed_at is not None


def test_a_retried_duplicate_scan_does_not_scan_again(engine, context, queued):
    with Session(engine) as s:
        s.add(Job(id="task-1", name="find_duplicates", status=JOB_STATUS_RUNNING, task_count=3))
        s.commit()

    duplicate_scan.duplicate_scan_task(automation_id=None, task=context)

    assert queued.calls == []
    with Session(engine) as s:
        assert s.query(Job).count() == 1


def test_find_duplicates_records_start_and_estimate(engine, context, monkeypatch):
    """Scenario 47 (find): the scan stamps started_at and ticks the estimate, which
    lands on its finish time once every file is hashed."""
    _job(engine, "PENDING", task_count=60)
    monkeypatch.setattr(find_mod, "_media_hash", lambda path, posters, temp_dir, ffmpeg: path[-1])
    monkeypatch.setattr(find_mod, "_get_indexed_video_posters", lambda session, paths: {})

    find_mod.find_duplicates_task("j", [f"/p/{i}.jpg" for i in range(60)], task=context)

    job = _read(engine)
    assert job.started_at is not None
    assert job.estimated_completed_at is not None and job.estimated_completed_at >= job.started_at


def test_remove_duplicates_records_start_and_estimate(engine, context, tmp_path):
    """Scenario 47 (remove)."""
    _job(engine, "PENDING", task_count=3)

    remove_mod.remove_duplicates_task("j", [str(tmp_path / f"gone{i}.jpg") for i in range(3)], "trash", task=context)

    job = _read(engine)
    assert job.started_at is not None and job.estimated_completed_at is not None


def test_remove_moves_to_the_given_trash_or_a_folder_without_overwriting(engine, context, tmp_path):
    _job(engine, JOB_STATUS_RUNNING, task_count=2)
    taken, trashed = tmp_path / "dupes" / "a.jpg", []
    taken.parent.mkdir()
    taken.write_text("already there")
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_text(name)
    context.services.trash = trashed.append

    remove_mod.remove_duplicates_task("j", [str(tmp_path / "a.jpg")], "moveFolder", str(taken.parent), task=context)
    remove_mod.remove_duplicates_task("j", [str(tmp_path / "b.jpg")], "trash", task=context)

    assert taken.read_text() == "already there"
    assert (taken.parent / "a (2).jpg").read_text() == "a.jpg" and not (tmp_path / "a.jpg").exists()
    assert trashed == [tmp_path / "b.jpg"]

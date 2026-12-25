"""Integration tests for the index-jobs chord pipeline (indexing/index_jobs).

enqueue_index_jobs dispatches a chord pipeline: import members run as a
group, their completion finalizes the import job and triggers start_index_stage,
which runs the index members as a second group whose completion finalizes the
index job. These tests drive the *real* pipeline in immediate mode against a
throwaway SQLite DB, mocking only the heavy face-recognition leaf (index_photo).

Because index_photo_task reads the Photo rows that import_photo_task creates,
asserting the photos end up INDEXED also proves import ran before index -- the
ordering guarantee the chord exists to provide.
"""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.tasks.implementations import index_stage  # importing the package registers every task
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    MediaItem, Job,
    JOB_STATUS_COMPLETED, MEDIA_STATUS_INDEXED,
)
from yaffo.lib.indexing.index_jobs import IMPORT_BATCH_SIZE, INDEX_BATCH_SIZE, enqueue_index_jobs
from yaffo.lib.task_queue import task_queue
from yaffo.taskq import TaskContext
from tests.yaffo.fakes import FakeExifTool, FakeFaceDetector, FakeFfmpeg
from yaffo.tasks import job_completion

pytestmark = pytest.mark.unit


_EMPTY_INDEX_RESULT = {
    "faces_data": [],
    "latitude": None, "longitude": None, "location_name": None,
    "device": None,
    "date_taken": None, "year": None, "month": None,
}


@contextmanager
def _session(engine):
    sess = Session(engine)
    try:
        yield sess
    finally:
        sess.close()


@pytest.fixture
def immediate_db(tmp_path, real_queue, monkeypatch):
    """Give tasks sessions on a temp DB, run the queue inline, and stub
    the face-recognition leaf. Records the (in-order) job ids whose completion
    event fired, so tests can assert import completes before index."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}",
        connect_args={'check_same_thread': False},
    )
    db.metadata.create_all(engine)
    task_queue.immediate = True
    task_queue.immediate_session_factory = sessionmaker(engine)
    monkeypatch.setattr(task_queue, "immediate_services", SimpleNamespace(
        faces=FakeFaceDetector(), exiftool=FakeExifTool(), ffmpeg=FakeFfmpeg()))

    monkeypatch.setattr(
        "yaffo.tasks.implementations.index_photo.index_photo",
        lambda path, thumb_dir, faces, detection, exif: dict(_EMPTY_INDEX_RESULT),
    )
    completed_events: list[str] = []
    monkeypatch.setattr(
        job_completion, "emit_job_completed_event",
        lambda session, job: completed_events.append(job.name),
    )

    try:
        yield engine, completed_events
    finally:
        task_queue.immediate = False
        task_queue.immediate_session_factory = None
        engine.dispose()


def _make_files(tmp_path: Path, n: int) -> list[str]:
    files = []
    for i in range(n):
        p = tmp_path / f"photo_{i}.jpg"
        p.write_bytes(b"\xff\xd8\xff")  # a real file; contents irrelevant (index_photo is stubbed)
        files.append(str(p))
    return files


def test_full_pipeline_imports_then_indexes(immediate_db, tmp_path):
    engine, completed_events = immediate_db
    files = _make_files(tmp_path, 3)

    with _session(engine) as session:
        result = enqueue_index_jobs(session, files)

    with _session(engine) as session:
        media_items = session.query(MediaItem).all()
        assert {p.full_file_path for p in media_items} == set(files)
        # all reached INDEXED -> index ran after import created the rows
        assert all(p.status == MEDIA_STATUS_INDEXED for p in media_items)

        import_job = session.query(Job).filter_by(id=result.import_job_id).one()
        index_job = session.query(Job).filter_by(id=result.index_job_id).one()
        assert import_job.status == JOB_STATUS_COMPLETED
        assert index_job.status == JOB_STATUS_COMPLETED
        assert import_job.completed_count == 3
        assert index_job.completed_count == 3

    # both jobs finalized, import strictly before index
    assert completed_events == ["import_photos", "index_photos"]


def test_empty_import_still_indexes_existing(immediate_db, tmp_path):
    """Files already imported but not yet indexed: nothing to import (empty
    group), but the index stage must still run and complete both jobs."""
    engine, completed_events = immediate_db
    files = _make_files(tmp_path, 2)
    with _session(engine) as session:
        for f in files:
            session.add(MediaItem(full_file_path=f))  # pre-existing, un-indexed
        session.commit()

    with _session(engine) as session:
        result = enqueue_index_jobs(session, files)

    with _session(engine) as session:
        import_job = session.query(Job).filter_by(id=result.import_job_id).one()
        index_job = session.query(Job).filter_by(id=result.index_job_id).one()
        assert import_job.task_count == 0
        assert import_job.status == JOB_STATUS_COMPLETED
        assert index_job.task_count == 2
        assert index_job.status == JOB_STATUS_COMPLETED
        assert all(p.status == MEDIA_STATUS_INDEXED for p in session.query(MediaItem).all())

    assert completed_events == ["import_photos", "index_photos"]


def test_nothing_to_do_completes_both_jobs(immediate_db, tmp_path):
    """Files already imported AND indexed: both groups empty. An empty group is
    immediately done, so each stage's callback still fires once and finalizes its
    job."""
    engine, completed_events = immediate_db
    files = _make_files(tmp_path, 2)
    with _session(engine) as session:
        for f in files:
            session.add(MediaItem(full_file_path=f, status=MEDIA_STATUS_INDEXED))
        session.commit()

    with _session(engine) as session:
        result = enqueue_index_jobs(session, files)

    with _session(engine) as session:
        import_job = session.query(Job).filter_by(id=result.import_job_id).one()
        index_job = session.query(Job).filter_by(id=result.index_job_id).one()
        assert import_job.task_count == 0 and import_job.status == JOB_STATUS_COMPLETED
        assert index_job.task_count == 0 and index_job.status == JOB_STATUS_COMPLETED

    assert completed_events == ["import_photos", "index_photos"]


def test_force_reindexes_files_that_are_already_indexed(immediate_db, tmp_path):
    """What the reindex actions ask for. Without `force`, an INDEXED file is skipped
    (that's what makes Sync cheap to re-run); with it, indexing runs again."""
    engine, _ = immediate_db
    files = _make_files(tmp_path, 2)
    with _session(engine) as session:
        for path in files:
            session.add(MediaItem(full_file_path=path, status=MEDIA_STATUS_INDEXED))
        session.commit()

    with _session(engine) as session:
        skipped = enqueue_index_jobs(session, files)
    with _session(engine) as session:
        assert session.query(Job).filter_by(id=skipped.index_job_id).one().task_count == 0

    with _session(engine) as session:
        forced = enqueue_index_jobs(session, files, force=True)

    with _session(engine) as session:
        index_job = session.query(Job).filter_by(id=forced.index_job_id).one()
        assert index_job.task_count == 2
        assert index_job.status == JOB_STATUS_COMPLETED
        # Nothing to import: the rows already exist, so only indexing re-runs.
        assert session.query(Job).filter_by(id=forced.import_job_id).one().task_count == 0
        assert session.query(MediaItem).count() == 2  # re-indexed in place, not duplicated


def test_reindex_resets_the_rows_and_deletes_faces_thumbnails_and_assignments(immediate_db, tmp_path):
    """The whole reindex action, end to end: the row is reset (IMPORTED, no faces, no
    assignments, thumbnail file gone), the affected person's gallery is rebuilt from
    what's left, and the index job re-runs on a file Sync would have skipped."""
    from yaffo.lib.db.models import Face, Person, PersonFace, PersonEmbedding, MEDIA_STATUS_INDEXED
    from yaffo.lib.faces.similarity import serialize_embedding
    from yaffo.lib.indexing.index_jobs import reindex_media_items

    engine, _ = immediate_db
    photo = _make_files(tmp_path, 1)[0]
    thumbnail = tmp_path / "face_thumb.jpg"
    thumbnail.write_bytes(b"thumb")

    with _session(engine) as session:
        media_item = MediaItem(full_file_path=photo, status=MEDIA_STATUS_INDEXED)
        person = Person(name="Ada")
        session.add_all([media_item, person])
        session.flush()
        face = Face(media_item_id=media_item.id, full_file_path=str(thumbnail),
                    embedding=serialize_embedding(np.ones(512, dtype=np.float32) / 32))
        session.add(face)
        session.flush()
        session.add_all([
            PersonFace(person_id=person.id, face_id=face.id, similarity=0.9),
            PersonEmbedding(person_id=person.id, life_stage="adult",
                            avg_embedding=serialize_embedding(np.ones(512, dtype=np.float32) / 32)),
        ])
        session.commit()
        media_item_id, person_id = media_item.id, person.id

    with _session(engine) as session:
        result = reindex_media_items(session, [session.get(MediaItem, media_item_id)])

    with _session(engine) as session:
        # index_photo is stubbed to find no faces, so the row comes back INDEXED, empty.
        assert session.get(MediaItem, media_item_id).status == MEDIA_STATUS_INDEXED
        assert session.query(Face).count() == 0
        assert session.query(PersonFace).count() == 0
        assert session.query(Job).filter_by(id=result.index_job_id).one().task_count == 1

        # The person survives, but the gallery built from the deleted face does not.
        person = session.get(Person, person_id)
        assert person is not None
        assert person.avg_embedding is None
        assert person.stage_embeddings == []

    assert not thumbnail.exists()  # unlinked after the commit


def test_a_pipeline_cancelled_before_it_runs_ends_cancelled_not_stopping(immediate_db, tmp_path, monkeypatch):
    """Scenario 23: cancel both Jobs as the pipeline starts. Every batch bails out,
    each chord's callback still fires, and both Jobs end CANCELLED with completed_at,
    so their rows read Cancelled, not Stopping."""
    import yaffo.tasks.implementations.import_photo as import_photo_mod
    from yaffo.lib.db.models import JOB_STATUS_CANCELLED
    from yaffo.web.routes.utilities.run_history import run_view
    engine, _ = immediate_db
    files = _make_files(tmp_path, 3)
    real_status = import_photo_mod.get_job_status

    def cancel_everything(session_factory, job_id):
        with _session(engine) as s:
            for job in s.query(Job).all():
                job.status = JOB_STATUS_CANCELLED
            s.commit()
        return real_status(session_factory, job_id)
    monkeypatch.setattr(import_photo_mod, "get_job_status", cancel_everything)

    jobs = enqueue_index_jobs(Session(engine), files)

    with _session(engine) as s:
        for job_id in (jobs.import_job_id, jobs.index_job_id):
            job = s.get(Job, job_id)
            assert job.status == JOB_STATUS_CANCELLED and job.completed_at is not None
            assert run_view(job).status_label == "Cancelled"
        assert s.query(MediaItem).count() == 0


def test_finalize_after_a_crashed_batch_accounts_for_every_item(immediate_db):
    """Scenario 33: when a chord member's worker crashes, the queue marks it errored
    and still fires the callback, so finalize_job runs with that batch's items never
    counted. The finished Job should still account for every item (the missing ones
    as errors), not read Completed at 60%."""
    engine, _ = immediate_db
    with _session(engine) as s:
        s.add(Job(id="idx", name="index_photos", status="RUNNING", task_count=20,
                  completed_count=12, error_count=0, cancelled_count=0))  # one 8-item batch crashed
        s.commit()

    job_completion.finalize_job(sessionmaker(engine), "idx")

    with _session(engine) as s:
        job = s.get(Job, "idx")
        assert job.completed_count + job.error_count + job.cancelled_count == job.task_count
        assert (job.status, job.error_count) == ("COMPLETED", 8)  # reads "Completed with errors"
        assert "never processed" in job.error


def test_finalize_counts_a_cancelled_jobs_unreported_items_as_cancelled(immediate_db):
    """Batches that saw the cancel before starting don't count their items, so the
    cancelled Job's unreported items become cancelled, not errors."""
    engine, _ = immediate_db
    with _session(engine) as s:
        s.add(Job(id="idx", name="index_photos", status="CANCELLED", task_count=20,
                  completed_count=5, error_count=0, cancelled_count=3))
        s.commit()

    job_completion.finalize_job(sessionmaker(engine), "idx")

    with _session(engine) as s:
        job = s.get(Job, "idx")
        assert (job.completed_count, job.error_count, job.cancelled_count) == (5, 0, 15)
        assert job.status == "CANCELLED" and job.completed_at is not None


def test_the_pipeline_is_queued_in_batches_and_the_index_stage_only_after_the_import(tmp_path, queued):
    """What the producer and start_index_stage hand to a real queue: import batches,
    then the callback that ends the import Job, then the index stage."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    files = [f"/photos/{i}.jpg" for i in range(IMPORT_BATCH_SIZE + 1)]

    with _session(engine) as session:
        jobs = enqueue_index_jobs(session, files)

    assert queued.calls == [
        ("import_photo_task", jobs.import_job_id, files[:IMPORT_BATCH_SIZE]),
        ("import_photo_task", jobs.import_job_id, files[IMPORT_BATCH_SIZE:]),
        ("complete_job_callback", jobs.import_job_id),
        ("start_index_stage", jobs.index_job_id),
    ]

    queued.pipelines.clear()
    # A pipeline step gets the previous step's result appended.
    index_stage.start_index_stage(jobs.index_job_id, None, task=TaskContext("stage", sessionmaker(engine)))

    batches = [files[i:i + INDEX_BATCH_SIZE] for i in range(0, len(files), INDEX_BATCH_SIZE)]
    assert queued.calls == [
        *(("index_photo_task", jobs.index_job_id, batch) for batch in batches),
        ("complete_job_callback", jobs.index_job_id),
    ]
    engine.dispose()

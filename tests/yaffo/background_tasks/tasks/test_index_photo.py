"""Regression: index_photo_task replaces a photo's faces on a re-run instead of
accumulating duplicates.

A task requeued after a host crash is re-run from scratch (at-least-once), so a
replay must converge to the same faces, and the superseded thumbnail crops must be
unlinked. Face thumbnail paths carry a uuid, so the Face.full_file_path unique
constraint can't catch a re-insert -- without the clear-then-insert guard a replay
would silently double every face.
"""
import hashlib
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from flask import has_app_context
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib.db import db
from yaffo.lib.db.models import (
    AUTOMATION_HANDLER_FILE_SYNC, AUTOMATION_STATUS_READY, Automation, Face, Job, MediaItem,
    JOB_STATUS_RUNNING, MEDIA_STATUS_INDEXED,
)
import yaffo.tasks.implementations.index_photo as index_photo_mod
from yaffo.tasks.implementations.index_photo import index_photo_task
from yaffo.lib.faces.face_analysis import DetectionSettings
from yaffo.lib.indexing.index_errors import IndexFailure
from yaffo.taskq import TaskContext
from tests.yaffo.fakes import FakeFaceDetector

pytestmark = pytest.mark.unit


def _fake_index_photo_factory(thumbnail_dir: Path):
    """Stand in for the real (dlib-backed) index_photo: write a real crop file under
    a fresh uuid name each call -- exactly the non-deterministic path that defeats
    the unique constraint -- and return one face pointing at it."""
    def fake_index_photo(path: Path, thumb_dir: Path, faces, detection, exif) -> dict:
        thumb = thumbnail_dir / f"face_{path.stem}_{uuid.uuid4().hex[:8]}.jpg"
        thumb.write_bytes(b"\xff\xd8\xff")
        return {
            "faces_data": [{
                "embedding": np.zeros(512, dtype=np.float32),
                "full_file_path": str(thumb),
                "location_top": 0, "location_right": 10,
                "location_bottom": 10, "location_left": 0,
                "estimated_age": 30, "gender": "M", "det_score": 0.9,
            }],
            "latitude": None, "longitude": None, "location_name": None,
            "date_taken": None, "year": None, "month": None, "device": None,
        }
    return fake_index_photo


@pytest.fixture
def db_for_index(tmp_path, monkeypatch):
    """A temp DB for the task's sessions, with the face-detection leaf and the
    thumbnail-dir lookup stubbed so the task runs without dlib."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}",
        connect_args={'check_same_thread': False},
    )
    db.metadata.create_all(engine)

    thumbnail_dir = tmp_path / "thumbs"
    thumbnail_dir.mkdir()
    monkeypatch.setattr(index_photo_mod, "get_current_thumbnail_dir", lambda session_factory: thumbnail_dir)
    monkeypatch.setattr(index_photo_mod, "get_exif_data_batch", lambda paths: dict.fromkeys(paths))
    monkeypatch.setattr(index_photo_mod, "index_photo", _fake_index_photo_factory(thumbnail_dir))

    yield engine, thumbnail_dir
    engine.dispose()


def _run(engine, job_id: str, files: list[str]) -> None:
    index_photo_task(job_id, files, task=TaskContext(
        "task-1", sessionmaker(engine), SimpleNamespace(faces=FakeFaceDetector())))


def test_reindex_replaces_faces_not_duplicates(db_for_index, tmp_path):
    engine, thumbnail_dir = db_for_index
    photo_file = tmp_path / "photo.jpg"
    photo_file.write_bytes(b"\xff\xd8\xff")
    job_id = "job-1"

    with Session(engine) as s:
        s.add(Job(id=job_id, name="index_photos", status=JOB_STATUS_RUNNING, task_count=1))
        s.add(MediaItem(full_file_path=str(photo_file)))
        s.commit()

    # First index pass.
    _run(engine, job_id, [str(photo_file)])

    with Session(engine) as s:
        media_item = s.query(MediaItem).one()
        faces = s.query(Face).all()
        assert len(faces) == 1
        assert media_item.status == MEDIA_STATUS_INDEXED
        first_thumb = Path(faces[0].full_file_path)
    assert first_thumb.exists()

    # Replay the same task -- simulates a requeue after a host crash.
    _run(engine, job_id, [str(photo_file)])

    with Session(engine) as s:
        faces = s.query(Face).all()
        assert len(faces) == 1                  # replaced, not doubled
        second_thumb = Path(faces[0].full_file_path)

    assert second_thumb.exists()
    assert second_thumb != first_thumb          # a fresh crop was written
    assert not first_thumb.exists()             # the superseded crop was unlinked
    assert list(thumbnail_dir.glob("*.jpg")) == [second_thumb]  # exactly one crop left


def _batch(engine, tmp_path, n, job_status=JOB_STATUS_RUNNING):
    files = []
    for i in range(n):
        f = tmp_path / f"photo_{i}.jpg"
        f.write_bytes(b"\xff\xd8\xff")
        files.append(str(f))
    with Session(engine) as s:
        s.add(Job(id="job-1", name="index_photos", status=job_status, task_count=n,
                  completed_count=0, error_count=0, cancelled_count=0))
        s.add_all(MediaItem(full_file_path=f) for f in files)
        s.commit()
    return files


def test_midbatch_cancellation_indexes_up_to_the_check_and_counts_the_rest(db_for_index, tmp_path, monkeypatch):
    """Scenario 8: the index task checks for a cancel every 5 photos; one cancelled
    at the second check indexes the first 5 and counts the other 7 as cancelled."""
    engine, _ = db_for_index
    files = _batch(engine, tmp_path, 12)
    statuses = iter([JOB_STATUS_RUNNING, "CANCELLED"])  # the start check, then the check at photo 5
    monkeypatch.setattr(index_photo_mod, "get_job_status", lambda session_factory, job_id: next(statuses))

    _run(engine, "job-1", files)

    with Session(engine) as s:
        job = s.get(Job, "job-1")
        assert (job.completed_count, job.cancelled_count) == (5, 7)
        assert s.query(MediaItem).filter_by(status=MEDIA_STATUS_INDEXED).count() == 5


def test_an_index_batch_stamps_its_start_and_refreshes_the_estimate(db_for_index, tmp_path):
    """Scenario 47 (index): a batch's progress write sets started_at and
    estimated_completed_at."""
    engine, _ = db_for_index
    files = _batch(engine, tmp_path, 3)
    with Session(engine) as s:
        job = s.get(Job, "job-1")
        job.task_count = 6  # half the job still to go
        s.commit()

    _run(engine, "job-1", files)

    with Session(engine) as s:
        job = s.get(Job, "job-1")
        assert job.started_at is not None
        assert job.estimated_completed_at is not None and job.estimated_completed_at >= job.started_at


def test_a_permanent_failure_marks_the_item_failed_and_a_success_clears_it(db_for_index, tmp_path, monkeypatch):
    from yaffo.lib.db.models import MEDIA_STATUS_FAILED
    from yaffo.lib.indexing.index_errors import IndexFailure, file_signature
    engine, thumbnail_dir = db_for_index
    files = _batch(engine, tmp_path, 1)
    real_index_photo = index_photo_mod.index_photo
    monkeypatch.setattr(index_photo_mod, "index_photo", lambda path, thumbs, faces, detection, exif: IndexFailure(
        "decode_error", "OSError: image file is truncated", permanent=True))

    _run(engine, "job-1", files)

    with Session(engine) as s:
        item = s.query(MediaItem).one()
        assert item.status == MEDIA_STATUS_FAILED
        assert (item.index_error, item.index_error_detail) == ("decode_error", "OSError: image file is truncated")
        assert item.index_failed_at is not None and item.index_failed_signature == file_signature(Path(files[0]))
        assert s.get(Job, "job-1").error_count == 1

    monkeypatch.setattr(index_photo_mod, "index_photo", real_index_photo)  # the stubbed success
    _run(engine, "job-1", files)  # the user retries

    with Session(engine) as s:
        item = s.query(MediaItem).one()
        assert item.status == MEDIA_STATUS_INDEXED
        assert (item.index_error, item.index_error_detail, item.index_failed_at, item.index_failed_signature) == (
            None, None, None, None)


def test_a_file_that_couldnt_be_reached_stays_imported_for_the_next_sync(db_for_index, tmp_path, monkeypatch):
    from yaffo.lib.indexing.index_errors import IndexFailure
    engine, _ = db_for_index
    files = _batch(engine, tmp_path, 1)
    monkeypatch.setattr(index_photo_mod, "index_photo", lambda path, thumbs, faces, detection, exif: IndexFailure(
        "unreadable", "OSError: [Errno 5] Input/output error", permanent=False))

    _run(engine, "job-1", files)

    with Session(engine) as s:
        item = s.query(MediaItem).one()
        assert item.status == "IMPORTED" and item.index_error is None


def test_indexing_records_the_files_sha1(db_for_index, tmp_path):
    """Sync imports match files already in the library by content hash."""
    engine, _ = db_for_index
    files = _batch(engine, tmp_path, 1)

    _run(engine, "job-1", files)

    with Session(engine) as s:
        assert s.query(MediaItem).one().sha1 == hashlib.sha1(Path(files[0]).read_bytes()).hexdigest()


@pytest.mark.parametrize("indexer, filename", [("index_photo", "a.jpg"), ("index_video", "a.mov")])
def test_saved_detection_settings_reach_the_indexer(db_for_index, tmp_path, monkeypatch, indexer, filename):
    """Workers have no Flask app context: the settings must come from the task's own
    session, not fall back to the defaults."""
    engine, _ = db_for_index
    with Session(engine) as s:
        s.add(Automation(
            slug="file_sync", name="File sync", is_system=True,
            handler=AUTOMATION_HANDLER_FILE_SYNC, status=AUTOMATION_STATUS_READY,
            config={"face_detection_threshold": "low", "face_detection_size": "large"},
        ))
        s.add(Job(id="job-1", name="index_photos", status=JOB_STATUS_RUNNING, task_count=1))
        s.commit()
    seen = []

    def record(path, thumbs, faces, detection, exif):
        seen.append(detection)
        return IndexFailure("unreadable", "stubbed", permanent=False)

    monkeypatch.setattr(index_photo_mod, indexer, record)

    _run(engine, "job-1", [str(tmp_path / filename)])

    assert not has_app_context()
    assert seen == [DetectionSettings(threshold=0.35, size=(960, 960))]


def test_detection_runs_with_no_write_open_and_settings_are_read_once_per_batch(db_for_index, tmp_path, monkeypatch):
    """Several workers index into one SQLite file, so a batch may only hold the write
    lock while it saves its results, never through detection."""
    engine, thumbnail_dir = db_for_index
    files = _batch(engine, tmp_path, 7)  # past the second cancellation check
    reads: list[str] = []

    def thumbnail_dir_setting(session_factory):
        reads.append("thumbnail_dir")
        return thumbnail_dir

    def detection_settings(session_factory):
        reads.append("detection")
        return DetectionSettings(threshold=0.5, size=(640, 640))
    monkeypatch.setattr(index_photo_mod, "get_current_thumbnail_dir", thumbnail_dir_setting)
    monkeypatch.setattr(index_photo_mod, "get_current_detection_settings", detection_settings)
    fake_index_photo = index_photo_mod.index_photo
    detected = []

    def index_while_another_worker_writes(path, thumbs, faces, detection, exif):
        other = sqlite3.connect(tmp_path / "test.db", timeout=0)
        other.execute("BEGIN IMMEDIATE")  # raises "database is locked" if the task holds the lock
        other.rollback()
        other.close()
        detected.append(str(path))
        return fake_index_photo(path, thumbs, faces, detection, exif)
    monkeypatch.setattr(index_photo_mod, "index_photo", index_while_another_worker_writes)

    _run(engine, "job-1", files)

    assert detected == files
    assert reads == ["thumbnail_dir", "detection"]
    with Session(engine) as s:
        assert s.get(Job, "job-1").completed_count == 7

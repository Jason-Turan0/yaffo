"""The prepare_search automation: what a run stores, skips and records."""
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from tests.yaffo.fakes import FakeFfmpeg, FakeSearchModel
from yaffo.lib import job_codes as codes
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    MEDIA_STATUS_INDEXED,
    Automation,
    ClassificationLabel,
    Job,
    MediaEmbedding,
    MediaItem,
    MediaLabel,
)
from yaffo.lib.automation import automation_runs
from yaffo.lib.db.repositories import media_repository, settings_repository
from yaffo.lib.indexing.index_photos import delete_orphaned_media_items, reset_media_items_for_reindex
from yaffo.lib.model_errors import ModelNotInstalled
from yaffo.lib.search.labels import CONVERTED_THROUGH
from yaffo.lib.search.search_model import EMBEDDING_DIM
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import PREPARE_SEARCH
from yaffo.taskq import TaskContext
from yaffo.tasks.implementations import prepare_search
from yaffo.tasks.implementations.prepare_search import prepare_search_task

pytestmark = pytest.mark.unit


def _see(image) -> np.ndarray:
    """Tells a wide photo from a tall one."""
    out = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    out[0 if image.width > image.height else 1] = 1
    return out


@pytest.fixture
def store(real_queue):
    return real_queue.store


@pytest.fixture
def engine(tmp_path, store):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    exif = Image.Exif()
    exif[274] = 6  # stored sideways
    Image.new("RGB", (90, 60)).save(tmp_path / "tall.jpg", exif=exif)
    (tmp_path / "broken.jpg").write_bytes(b"not a photo")
    with Session(engine) as session:
        session.add(Automation(id=1, slug="prepare_search", name="Prepare photo search", is_system=True,
                               enabled=True, handler="prepare_search"))
        for item, name in ((1, "tall.jpg"), (2, "broken.jpg"), (3, "unplugged/gone.jpg")):
            session.add(MediaItem(id=item, full_file_path=str(tmp_path / name), status=MEDIA_STATUS_INDEXED))
        session.commit()
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def events(monkeypatch):
    events = []
    monkeypatch.setattr(prepare_search, "emit_event", lambda kind, payload: events.append((kind, payload)))
    return events


def _run(engine, task_id="run-1", quiet=False, model=None, ffmpeg=None):
    services = SimpleNamespace(search=model or FakeSearchModel(image=_see), ffmpeg=ffmpeg or FakeFfmpeg())
    prepare_search_task(1, quiet, task=TaskContext(task_id, sessionmaker(engine), services))


def _stored(engine):
    with Session(engine) as session:
        return [(row.media_item_id, row.frame, None if row.vector is None else int(np.frombuffer(row.vector, np.float16).argmax()))
                for row in session.query(MediaEmbedding).order_by(MediaEmbedding.id)]


def test_stores_upright_photos_and_remembers_unreadable_ones(engine):
    _run(engine)
    assert _stored(engine) == [(1, 0, 1), (2, 0, None)]  # 3 is on a drive that isn't there
    with Session(engine) as session:
        job = session.get(Job, "run-1")
        assert job.status == JOB_STATUS_COMPLETED
        assert codes.OUTCOME_SEARCH_PREPARED in job.job_data and '"prepared": 1' in job.job_data


def test_a_quiet_run_without_work_leaves_no_history(engine):
    _run(engine)
    _run(engine, "run-2", quiet=True)
    _run(engine, "run-3")
    with Session(engine) as session:
        assert [job.id for job in session.query(Job).order_by(Job.id)] == ["run-1", "run-3"]


def test_a_video_gets_a_vector_per_frame_once_ffmpeg_is_there(engine, tmp_path, monkeypatch):
    (tmp_path / "clip.mp4").write_bytes(b"video")
    monkeypatch.setattr(prepare_search, "iter_video_frame_arrays",
                        lambda *_args: iter([np.zeros((2, 4, 3), np.uint8), np.zeros((4, 2, 3), np.uint8)]))
    with Session(engine) as session:
        session.add(MediaItem(id=4, full_file_path=str(tmp_path / "clip.mp4"), media_type="video",
                              duration_seconds=3, status=MEDIA_STATUS_INDEXED))
        session.commit()
    _run(engine, ffmpeg=FakeFfmpeg(installed=False))
    assert 4 not in {row[0] for row in _stored(engine)}
    _run(engine, "run-2")
    assert _stored(engine)[-2:] == [(4, 0, 0), (4, 1, 1)]


def test_a_missing_model_fails_a_run_by_hand_only(engine):
    model = FakeSearchModel(error=ModelNotInstalled("not there"), installed=False)
    _run(engine, "quiet", quiet=True, model=model)
    _run(engine, "by-hand", model=model)
    with Session(engine) as session:
        [job] = session.query(Job).all()
        assert (job.id, job.status) == ("by-hand", JOB_STATUS_FAILED)
    assert _stored(engine) == []


def test_leaves_the_work_to_a_run_that_is_waiting(engine):
    task_queue.enqueue(PREPARE_SEARCH, 1)
    _run(engine)
    assert _stored(engine) == []


def test_vectors_go_with_their_item_and_are_redone_after_a_reindex(engine):
    _run(engine)
    with Session(engine) as session:
        reset_media_items_for_reindex(session, [1])
        session.commit()
        assert [row[0] for row in _stored(engine)] == [2]
        session.query(MediaItem).filter_by(id=1).update({"status": MEDIA_STATUS_INDEXED})
        session.commit()
    _run(engine, "run-2")
    with Session(engine) as session:
        media_repository.delete_media_items(session, [1])
        delete_orphaned_media_items(session, [2])
    assert _stored(engine) == []


def _phrase(axis) -> np.ndarray:
    out = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    out[axis] = 1
    return out


def _add_labels(engine, *labels):
    with Session(engine) as session:
        session.add_all(ClassificationLabel(id=i, name=name, phrase=name, threshold=0.5) for i, name in labels)
        session.commit()


def _labels(engine):
    with Session(engine) as session:
        return {(row.media_item_id, row.label_id) for row in session.query(MediaLabel)}


def _labeler():
    return FakeSearchModel({"wide": _phrase(0), "tall": _phrase(1)}, image=_see)


def test_new_items_and_new_labels_are_matched_and_announced_once(engine, events):
    _add_labels(engine, (1, "Tall"), (2, "wide"))
    model = _labeler()
    _run(engine, model=model)
    assert _labels(engine) == {(1, 1)}
    assert events == [("media_labeled", {"media_item_ids": [1]})]
    assert model.unloads == 1  # the phrase encoder isn't needed for the photos

    _add_labels(engine, (3, "tall"))
    _run(engine, "run-2", quiet=True, model=_labeler())  # nothing to look at, but a label to match
    assert _labels(engine) == {(1, 1), (1, 3)}
    assert len(events) == 2

    _run(engine, "run-3", quiet=True, model=_labeler())
    _run(engine, "run-4", model=_labeler())
    assert len(events) == 2


def test_converted_labels_are_replaced_silently_as_items_are_prepared(engine, events, tmp_path):
    _add_labels(engine, (1, "tall"), (2, "wide"))
    with Session(engine) as session:
        session.add_all(MediaLabel(media_item_id=item, label_id=2, confidence=0.3) for item in (1, 2, 3))
        session.commit()
        settings_repository.save(session, CONVERTED_THROUGH, 3)
    _run(engine, model=_labeler())
    assert _labels(engine) == {(1, 1), (2, 2), (3, 2)}  # 2 can't be read and 3 isn't there: they keep theirs
    assert events == []

    # An item that was added since the conversion is news, although the old ones aren't done.
    Image.new("RGB", (90, 60)).save(tmp_path / "wide.jpg")
    with Session(engine) as session:
        session.add(MediaItem(id=4, full_file_path=str(tmp_path / "wide.jpg"), status=MEDIA_STATUS_INDEXED))
        session.commit()
    _run(engine, "run-2", model=_labeler())
    assert events == [("media_labeled", {"media_item_ids": [4]})]

    (tmp_path / "unplugged").mkdir()
    Image.new("RGB", (90, 60)).save(tmp_path / "unplugged/gone.jpg")
    _run(engine, "run-3", model=_labeler())
    assert len(events) == 1
    with Session(engine) as session:
        assert settings_repository.get(session, CONVERTED_THROUGH) == 0


@pytest.mark.parametrize("exhaust", [False, True])
def test_a_locked_database_keeps_what_was_saved_and_announces_it_once(engine, events, tmp_path, monkeypatch, exhaust):
    _add_labels(engine, (1, "tall"), (2, "wide"))
    Image.new("RGB", (90, 60)).save(tmp_path / "wide.jpg")
    with Session(engine) as session:
        session.query(MediaItem).filter(MediaItem.id > 1).delete()
        session.add(MediaItem(id=5, full_file_path=str(tmp_path / "wide.jpg"), status=MEDIA_STATUS_INDEXED))
        session.commit()
    monkeypatch.setattr(prepare_search, "_FLUSH_SIZE", 1)
    monkeypatch.setattr(automation_runs.time, "sleep", lambda _seconds: None)
    label_items, calls = prepare_search.label_items, []

    def locked(*args):
        calls.append(1)
        if len(calls) == 2 or (exhaust and len(calls) > 2):
            raise OperationalError("DELETE", {}, sqlite3.OperationalError("database is locked"))
        return label_items(*args)

    monkeypatch.setattr(prepare_search, "label_items", locked)
    _run(engine, model=_labeler())
    [(_, payload)] = events
    assert len(payload["media_item_ids"]) == (1 if exhaust else 2)
    assert {item for item, _ in _labels(engine)} == set(payload["media_item_ids"])
    assert {row[0] for row in _stored(engine)} == set(payload["media_item_ids"])  # vectors and labels go together
    with Session(engine) as session:
        assert session.get(Job, "run-1").status == (JOB_STATUS_FAILED if exhaust else JOB_STATUS_COMPLETED)

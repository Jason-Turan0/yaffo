"""The suggest_people automation: when it runs, waits, or leaves it to another run."""
from datetime import date, timedelta

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib import job_codes as codes
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    FACE_STATUS_ASSIGNED,
    FACE_STATUS_AUTO_IGNORED,
    FACE_STATUS_IGNORED,
    FACE_STATUS_UNASSIGNED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_RUNNING,
    Automation,
    Face,
    Job,
    MediaItem,
    SuggestedPerson,
    SuggestedPersonFace,
)
from yaffo.lib.db.repositories import suggested_person_repository as repo
from yaffo.lib.faces.similarity import serialize_embedding
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import AUTO_ASSIGN_FACES, SUGGEST_PEOPLE
from yaffo.taskq import TaskContext
from yaffo.taskq.store import Store
from yaffo.tasks.implementations.suggest_people import suggest_people_task

pytestmark = pytest.mark.unit


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "queue.db"))
    monkeypatch.setattr(task_queue, "_store", store)
    return store


@pytest.fixture
def engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Automation(id=1, slug="suggest_people", name="Suggest people", is_system=True,
                               enabled=True, handler="suggest_people", config={"min_days": 5}))
        session.commit()
    yield engine
    engine.dispose()


def _embedding(person: int, variant: int) -> bytes:
    face = np.random.default_rng(person).normal(size=512)
    face = face / np.linalg.norm(face) + np.random.default_rng(1000 + variant).normal(scale=0.01, size=512)
    return serialize_embedding((face / np.linalg.norm(face)).astype(np.float32))


def _add_person(session, person: int, days: int, first_id: int, status=FACE_STATUS_UNASSIGNED):
    for offset in range(days):
        item = first_id + offset
        day = date(2024, 1, 1) + timedelta(days=offset)
        session.add(MediaItem(id=item, full_file_path=f"/{item}.jpg", date_taken=f"{day.isoformat()}T10:00:00"))
        session.add(Face(id=item, media_item_id=item, status=status, det_score=0.9, embedding=_embedding(person, item)))
    session.commit()


def _run(engine, task_id="run-1"):
    suggest_people_task(1, task=TaskContext(task_id, sessionmaker(engine)))


def test_stores_unassigned_people_and_records_the_run(engine, store, queued):
    with Session(engine) as session:
        _add_person(session, 1, 40, first_id=1)
        _add_person(session, 2, 40, first_id=100, status=FACE_STATUS_IGNORED)
        _add_person(session, 3, 4, first_id=200)
    _run(engine)
    with Session(engine) as session:
        [suggestion], total = repo.get_open_suggestions(session, 5)
        assert (total, suggestion.photo_count, suggestion.day_count) == (1, 40, 40)
        assert len(suggestion.sample_faces) == 4
        job = session.get(Job, "run-1")
        assert job.status == JOB_STATUS_COMPLETED
        assert codes.load_job_data(job.job_data) == {
            "outcome": codes.OUTCOME_SUGGESTED, "people": 1, "details": {"min_days": 5}}
    assert queued.calls == []


def test_running_again_replaces_open_suggestions(engine, store, queued):
    with Session(engine) as session:
        _add_person(session, 1, 40, first_id=1)
    _run(engine)
    with Session(engine) as session:
        first = session.query(SuggestedPerson.id).scalar()
    _run(engine, "run-2")
    with Session(engine) as session:
        [again] = session.query(SuggestedPerson).all()
        assert again.id > first
        assert session.query(SuggestedPersonFace).count() == 40


def test_dismissed_people_stay_away_even_with_new_faces(engine, store, queued):
    with Session(engine) as session:
        _add_person(session, 1, 40, first_id=1)
    _run(engine)
    with Session(engine) as session:
        [suggestion], _ = repo.get_open_suggestions(session, 5)
        assert repo.dismiss_suggestion(session, suggestion.id) == 40
        assert {status for (status,) in session.query(Face.status)} == {FACE_STATUS_IGNORED}
        _add_person(session, 1, 20, first_id=300)
    _run(engine, "run-2")
    with Session(engine) as session:
        assert repo.get_open_suggestions(session, 5) == ([], 0)
        assert session.query(SuggestedPerson).count() == 1


def test_a_suggestion_only_counts_faces_still_unassigned(engine, store, queued):
    with Session(engine) as session:
        _add_person(session, 1, 40, first_id=1)
    _run(engine)
    with Session(engine) as session:
        session.query(Face).filter(Face.id <= 30).update({Face.status: FACE_STATUS_ASSIGNED})
        session.commit()
        [suggestion], _ = repo.get_open_suggestions(session, 5)
        assert suggestion.day_count == 10
        assert min(repo.get_open_face_ids(session, suggestion.id)) == 31


def test_faces_yaffo_ignored_are_suggested_and_can_be_dismissed(engine, store, queued):
    with Session(engine) as session:
        _add_person(session, 1, 40, first_id=1, status=FACE_STATUS_AUTO_IGNORED)
    _run(engine)
    with Session(engine) as session:
        [suggestion], _ = repo.get_open_suggestions(session, 5)
        assert suggestion.photo_count == 40
        assert repo.dismiss_suggestion(session, suggestion.id) == 40
        assert {status for (status,) in session.query(Face.status)} == {FACE_STATUS_IGNORED}


def _expect_retry(engine, queued):
    _run(engine)
    assert queued.calls == [("suggest_people_task", 1)]
    with Session(engine) as session:
        assert session.query(Job).filter(Job.id == "run-1").count() == 0


def test_waits_while_faces_are_being_assigned(engine, store, queued):
    store.insert_task(AUTO_ASSIGN_FACES.name, [1, [2]], {})
    _expect_retry(engine, queued)


def test_waits_while_photos_are_being_indexed(engine, store, queued):
    with Session(engine) as session:
        session.add(Job(id="index", name="index_photos", status=JOB_STATUS_RUNNING, task_count=3))
        session.commit()
    _expect_retry(engine, queued)


def test_leaves_the_work_to_a_run_already_waiting(engine, store, queued):
    store.insert_task(SUGGEST_PEOPLE.name, [1], {})
    _run(engine)
    assert queued.calls == []
    with Session(engine) as session:
        assert session.query(Job).count() == 0

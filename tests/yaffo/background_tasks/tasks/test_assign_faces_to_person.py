"""assign_faces_to_person: the queued half of a manual face assignment.

The route marks faces PROCESSING before queueing the task. A failure used to be
swallowed -- the queue recorded the task as done and the faces stayed PROCESSING
forever, invisible on the Unassigned Faces screen. On failure the task now puts them
back to UNASSIGNED and re-raises so the queue records an error.
"""
import importlib

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from yaffo.lib.db import db
from yaffo.lib.db.models import (
    EVENT_MEDIA_MODIFIED,
    FACE_STATUS_ASSIGNED,
    FACE_STATUS_PROCESSING,
    FACE_STATUS_UNASSIGNED,
    Face,
    MediaItem,
    Person,
    PersonFace,
)
from yaffo.lib.faces import assignment
from yaffo.taskq import TaskContext

pytestmark = pytest.mark.unit

# The tasks package re-exports the task under the module's own name.
mod = importlib.import_module("yaffo.tasks.implementations.assign_faces_to_person")


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    try:
        yield sessionmaker(engine)
    finally:
        engine.dispose()


@pytest.fixture
def context(session_factory) -> TaskContext:
    return TaskContext("task-1", session_factory)


def _seed(session_factory: sessionmaker[Session], person: bool = True) -> tuple[int | None, list[int]]:
    with session_factory() as session:
        media_item = MediaItem(full_file_path="/photos/a.jpg")
        session.add(media_item)
        session.flush()
        faces = [Face(media_item_id=media_item.id, status=FACE_STATUS_PROCESSING) for _ in range(3)]
        session.add_all(faces)
        person_row = Person(name="Ada") if person else None
        if person_row:
            session.add(person_row)
        session.commit()
        return (person_row.id if person_row else None), [face.id for face in faces]


def _statuses(session_factory: sessionmaker[Session], face_ids: list[int]) -> set[str]:
    with session_factory() as session:
        return {status for (status,) in session.query(Face.status).filter(Face.id.in_(face_ids))}


def test_assigns_processing_faces(session_factory, context, queued):
    person_id, face_ids = _seed(session_factory)

    mod.assign_faces_to_person(person_id, face_ids, task=context)

    assert _statuses(session_factory, face_ids) == {FACE_STATUS_ASSIGNED}


def test_failure_releases_faces_and_is_reported(session_factory, context, queued):
    _person_id, face_ids = _seed(session_factory, person=False)

    with pytest.raises(ValueError, match="not found"):
        mod.assign_faces_to_person(999, face_ids, task=context)

    assert _statuses(session_factory, face_ids) == {FACE_STATUS_UNASSIGNED}
    with session_factory() as session:
        assert session.query(PersonFace).count() == 0


def test_failure_after_commit_keeps_the_assignment(session_factory, context, queued, monkeypatch):
    person_id, face_ids = _seed(session_factory)

    def fail(*_args, **_kwargs):
        raise RuntimeError("embedding rebuild failed")

    monkeypatch.setattr(assignment, "update_person_embedding", fail)

    with pytest.raises(RuntimeError):
        mod.assign_faces_to_person(person_id, face_ids, task=context)

    # The link and status were committed before the rebuild; only PROCESSING
    # faces are released, so the completed assignment stands.
    assert _statuses(session_factory, face_ids) == {FACE_STATUS_ASSIGNED}


def test_emits_the_change_once_it_can_be_read_and_written_by_others(session_factory, context, monkeypatch):
    """The event starts automations in other sessions, so by then the assignment is
    committed and the task holds no write lock."""
    person_id, face_ids = _seed(session_factory)
    events = []

    def emit(event_type, payload):
        assert _statuses(session_factory, face_ids) == {FACE_STATUS_ASSIGNED}
        with session_factory() as other:
            other.connection().exec_driver_sql("PRAGMA busy_timeout = 0")
            other.add(Person(name="Grace"))
            other.commit()
        events.append((event_type, payload))

    monkeypatch.setattr(assignment, "emit_event", emit)

    mod.assign_faces_to_person(person_id, face_ids, task=context)

    assert events == [(EVENT_MEDIA_MODIFIED, {"media_item_ids": [1]})]


def test_assigning_now_can_skip_the_event(session_factory, queued):
    """Demo mode assigns in the web process, where nothing may be queued."""
    person_id, face_ids = _seed(session_factory)
    with session_factory() as session:
        assert assignment.assign_faces_to_person_now(
            session, person_id, face_ids, emit_change_event=False) == len(face_ids)

    assert _statuses(session_factory, face_ids) == {FACE_STATUS_ASSIGNED}
    assert queued.calls == []

"""Assigning chosen faces to a person, for the background task and for routes that do it
at once."""
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, joinedload

from yaffo.lib.automation.events import emit_event
from yaffo.lib.db.models import EVENT_MEDIA_MODIFIED, FACE_STATUS_ASSIGNED, Face, Person, PersonFace, RejectedMatch
from yaffo.lib.db.repositories.person_repository import update_person_embedding
from yaffo.lib.task_refs import ASSIGN_FACES_TO_PERSON, AUTO_ASSIGN_FACES

# Queue tasks that assign faces. While one is queued or running, PROCESSING faces may
# still be waiting for it, so they aren't stuck.
FACE_TASK_NAMES = [ASSIGN_FACES_TO_PERSON.name, AUTO_ASSIGN_FACES.name]


def assign_faces_to_person_now(
    session: Session,
    person_id: int,
    face_ids: list[int],
    *,
    emit_change_event: bool = True,
) -> int:
    person: Person | None = (
        session.query(Person)
        .options(joinedload(Person.stage_embeddings))
        .get(int(person_id))
    )
    if person is None:
        raise ValueError(f"Person {person_id} not found")

    faces = session.query(Face).filter(Face.id.in_(face_ids)).all()
    resolved_face_ids = [face.id for face in faces]
    if not resolved_face_ids:
        return 0

    session.query(PersonFace).filter(PersonFace.face_id.in_(resolved_face_ids)).delete(
        synchronize_session=False
    )
    # A list of rows, not .values(): one statement holds at most 32,766 parameters.
    session.execute(insert(PersonFace), [
        {"person_id": person_id, "face_id": face_id, "similarity": None}
        for face_id in resolved_face_ids
    ])
    session.query(Face).filter(Face.id.in_(resolved_face_ids)).update(
        {Face.status: FACE_STATUS_ASSIGNED}, synchronize_session=False
    )
    # Choosing them for this person takes back an earlier "not them".
    session.query(RejectedMatch).filter(
        RejectedMatch.person_id == person_id, RejectedMatch.face_id.in_(resolved_face_ids)
    ).delete(synchronize_session=False)
    media_item_ids = sorted({face.media_item_id for face in faces})
    session.commit()
    update_person_embedding(person_id, session)
    if emit_change_event:
        emit_event(EVENT_MEDIA_MODIFIED, {"media_item_ids": media_item_ids})
    return len(resolved_face_ids)

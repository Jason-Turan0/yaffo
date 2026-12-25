"""Stored suggestions of people to name (models.SuggestedPerson)."""
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np
from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session, joinedload

from yaffo.lib.db.models import (
    FACE_STATUS_IGNORED,
    MEDIA_TYPE_PHOTO,
    SUGGESTION_DISMISSED,
    SUGGESTION_OPEN,
    UNDECIDED_FACE_STATUSES,
    Face,
    MediaItem,
    SuggestedPerson,
    SuggestedPersonFace,
)
from yaffo.lib.faces.similarity import load_embedding, serialize_embedding
from yaffo.lib.faces.suggested_people import SuggestedGroup, UnknownFace

# Bounds a run's memory on a huge unreviewed library. The clearest faces are kept.
_MAX_UNKNOWN_FACES = 40_000
_SAMPLE_FACES = 4
# Assigning or ignoring faces elsewhere shrinks a stored suggestion. Below this it no longer
# shows someone who keeps turning up.
_MIN_DAYS_SHOWN = 2
_DAY = func.substr(MediaItem.date_taken, 1, 10)


@dataclass(frozen=True)
class OpenSuggestion:
    id: int
    photo_count: int
    day_count: int
    sample_faces: list[Face]


def get_unknown_faces(session: Session) -> list[UnknownFace]:
    rows = session.execute(
        select(Face.id, _DAY, Face.embedding, MediaItem.id, MediaItem.media_type, func.coalesce(Face.det_score, 1.0))
        .join(MediaItem, MediaItem.id == Face.media_item_id)
        .where(Face.status.in_(UNDECIDED_FACE_STATUSES), Face.embedding.is_not(None))
        .order_by(Face.det_score.desc(), Face.id)
        .limit(_MAX_UNKNOWN_FACES)
    )
    return [
        UnknownFace(face_id, day or None, media_item_id if media_type == MEDIA_TYPE_PHOTO else None,
                    load_embedding(embedding), confidence)
        for face_id, day, embedding, media_item_id, media_type, confidence in rows
    ]


def get_undecided_media_item_ids(session: Session) -> list[int]:
    """The photos and videos that still have a face nobody has decided about."""
    return list(session.scalars(
        select(Face.media_item_id).where(Face.status.in_(UNDECIDED_FACE_STATUSES)).distinct()))


def count_library_days(session: Session) -> int:
    return session.scalar(select(func.count(func.distinct(_DAY)))) or 0


def get_dismissed_embeddings(session: Session) -> list[np.ndarray]:
    return [load_embedding(embedding) for embedding in session.scalars(
        select(SuggestedPerson.embedding).where(SuggestedPerson.status == SUGGESTION_DISMISSED))]


def _same_suggestions(session: Session, groups: list[SuggestedGroup]) -> dict[int, int]:
    """Open suggestions that are the same person as one of the new `groups`, by the group's
    position. They share over half of the faces of each, so no two can claim one."""
    old_of: dict[int, int] = {}
    sizes: Counter[int] = Counter()
    for suggestion_id, face_id in session.execute(_open_faces(SuggestedPerson.id, Face.id)):
        old_of[face_id] = suggestion_id
        sizes[suggestion_id] += 1
    same = {}
    for index, group in enumerate(groups):
        shared = Counter(old_of[face_id] for face_id in group.face_ids if face_id in old_of)
        for suggestion_id, count in shared.most_common(1):
            if 2 * count > max(len(group.face_ids), sizes[suggestion_id]):
                same[index] = suggestion_id
    return same


def replace_open_suggestions(session: Session, groups: list[SuggestedGroup]) -> None:
    """Swap every open suggestion for `groups` in one transaction. Commits. Someone suggested
    again keeps their id, so naming them works on a page opened before this."""
    same = _same_suggestions(session, groups)
    session.query(SuggestedPersonFace).delete(synchronize_session=False)
    session.query(SuggestedPerson).filter(
        SuggestedPerson.status == SUGGESTION_OPEN, SuggestedPerson.id.not_in(same.values())
    ).delete(synchronize_session=False)
    for index, group in enumerate(groups):
        embedding = serialize_embedding(group.embedding)
        suggestion_id = same.get(index)
        if suggestion_id is None:
            suggestion = SuggestedPerson(embedding=embedding)
            session.add(suggestion)
            session.flush()
            suggestion_id = suggestion.id
        else:
            session.query(SuggestedPerson).filter_by(id=suggestion_id).update(
                {SuggestedPerson.embedding: embedding}, synchronize_session=False)
        session.execute(insert(SuggestedPersonFace), [
            {"face_id": face_id, "suggestion_id": suggestion_id} for face_id in group.face_ids])
    session.commit()


def _open_faces(*columns):
    """Select over the faces of open suggestions that nobody has dealt with since."""
    return (
        select(*columns)
        .select_from(SuggestedPersonFace)
        .join(SuggestedPerson, SuggestedPerson.id == SuggestedPersonFace.suggestion_id)
        .join(Face, Face.id == SuggestedPersonFace.face_id)
        .join(MediaItem, MediaItem.id == Face.media_item_id)
        .where(SuggestedPerson.status == SUGGESTION_OPEN, Face.status.in_(UNDECIDED_FACE_STATUSES))
    )


def get_open_suggestions(session: Session, limit: int) -> tuple[list[OpenSuggestion], int]:
    """The `limit` people seen on the most days, and how many there are in all."""
    photos, days = func.count(func.distinct(Face.media_item_id)), func.count(func.distinct(_DAY))
    rows = session.execute(
        _open_faces(SuggestedPerson.id, photos, days)
        .group_by(SuggestedPerson.id)
        .having(days >= _MIN_DAYS_SHOWN)
        .order_by(days.desc(), photos.desc(), SuggestedPerson.id)
    ).all()
    samples = _sample_faces(session, [row[0] for row in rows[:limit]])
    return [
        OpenSuggestion(suggestion_id, photo_count, day_count, samples[suggestion_id])
        for suggestion_id, photo_count, day_count in rows[:limit]
    ], len(rows)


def _sample_faces(session: Session, suggestion_ids: list[int]) -> dict[int, list[Face]]:
    """Each suggestion's clearest faces, from different days where possible so they aren't
    all from one event."""
    in_day = func.row_number().over(partition_by=(SuggestedPerson.id, _DAY), order_by=Face.det_score.desc())
    faces = _open_faces(Face.id, Face.det_score, SuggestedPerson.id.label("suggestion_id"), in_day.label("in_day")).where(
        SuggestedPerson.id.in_(suggestion_ids)).subquery()
    place = func.row_number().over(
        partition_by=faces.c.suggestion_id, order_by=(faces.c.in_day, faces.c.det_score.desc()))
    placed = select(faces.c.id, faces.c.suggestion_id, place.label("place")).subquery()
    samples = defaultdict(list)
    for suggestion_id, face in session.execute(
        select(placed.c.suggestion_id, Face).join(placed, placed.c.id == Face.id)
        .options(joinedload(Face.media_item))
        .where(placed.c.place <= _SAMPLE_FACES).order_by(placed.c.suggestion_id, placed.c.place)
    ):
        samples[suggestion_id].append(face)
    return samples


def get_open_faces(session: Session, suggestion_id: int) -> list[Face]:
    """All of a suggestion's faces with their photos, those least like its typical face
    first, so that any that don't belong are easy to spot. Empty if it's gone."""
    typical = session.scalar(select(SuggestedPerson.embedding).where(SuggestedPerson.id == suggestion_id))
    faces = list(session.scalars(
        _open_faces(Face).where(SuggestedPerson.id == suggestion_id).options(joinedload(Face.media_item))))
    if typical is None or not faces:
        return []
    likeness = np.einsum("fd,d->f", np.vstack([load_embedding(face.embedding) for face in faces]), load_embedding(typical))
    return [faces[row] for row in np.argsort(likeness, kind="stable")]


def get_open_face_ids(session: Session, suggestion_id: int) -> list[int]:
    """The faces naming or dismissing this suggestion applies to; empty if it's gone."""
    return list(session.scalars(_open_faces(Face.id).where(SuggestedPerson.id == suggestion_id)))


def delete_suggestion(session: Session, suggestion_id: int) -> None:
    session.query(SuggestedPersonFace).filter_by(suggestion_id=suggestion_id).delete(synchronize_session=False)
    session.query(SuggestedPerson).filter_by(id=suggestion_id).delete(synchronize_session=False)
    session.commit()


def dismiss_suggestion(session: Session, suggestion_id: int) -> int:
    """Ignore the suggestion's faces and never suggest that person again. Returns how
    many faces were ignored."""
    face_ids = get_open_face_ids(session, suggestion_id)
    if not face_ids:
        return 0
    session.query(Face).filter(Face.id.in_(face_ids), Face.status.in_(UNDECIDED_FACE_STATUSES)).update(
        {Face.status: FACE_STATUS_IGNORED}, synchronize_session=False)
    session.query(SuggestedPersonFace).filter_by(suggestion_id=suggestion_id).delete(synchronize_session=False)
    session.query(SuggestedPerson).filter_by(id=suggestion_id).update(
        {SuggestedPerson.status: SUGGESTION_DISMISSED}, synchronize_session=False)
    session.commit()
    return len(face_ids)

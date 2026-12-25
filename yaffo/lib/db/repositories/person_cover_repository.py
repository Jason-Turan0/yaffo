"""The face on each person's card.

The user can choose it. Otherwise the pick_covers task looks at a person's best
candidates and stores the winner. Until it has, or when it can't, the card uses the first
candidate: the clearest face, going by what indexing stored.
"""
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Select, case, exists, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from yaffo.lib.common import MEDIA_TYPE_PHOTO
from yaffo.lib.db.models import Face, MediaItem, Person, PersonFace

# A face this many pixels tall is big enough for a person's card; beyond it, clearer wins.
_COVER_FACE_HEIGHT = 200
# How much a face gains when it is the only one in its photo. A bonus rather than a rule:
# with few photos alone, someone's best one can be a blurry profile.
_ALONE_BONUS = 1.1
# Raise it when covers are scored differently, so everyone's is picked again.
_SCORING_VERSION = 1


@dataclass(frozen=True)
class CoverCandidate:
    face_id: int
    photo_path: str
    region: dict[str, int]
    upright_region: bool  # see faces/face_cover.py
    clarity: float
    similarity: float | None  # to the person's other faces


def _clarity() -> ColumnElement[Any]:
    """Clear, not a tiny crop, and preferably alone in the picture."""
    other = aliased(Face)
    in_company = exists().where(other.media_item_id == Face.media_item_id, other.id != Face.id)
    height = func.coalesce(Face.location_bottom - Face.location_top, 0)
    return (func.coalesce(Face.det_score, 0) * func.min(height, _COVER_FACE_HEIGHT) / _COVER_FACE_HEIGHT
            * case((in_company, 1.0), else_=_ALONE_BONUS))


def _still_theirs() -> ColumnElement[bool]:
    """Whether a person's stored cover face is still assigned to them."""
    theirs = aliased(PersonFace)
    return exists().where(theirs.person_id == Person.id, theirs.face_id == Person.cover_face_id).correlate(Person)


def get_cover_face_ids(session: Session) -> dict[int, int]:
    """The face for each person's card, by person id."""
    covers = {person_id: face_id for person_id, face_id in session.execute(
        select(Person.id, Person.cover_face_id).where(_still_theirs()))}
    without = [person_id for (person_id,) in session.execute(select(Person.id)) if person_id not in covers]
    return covers | _first_candidates(session, without)


def _first_candidates(session: Session, person_ids: Collection[int]) -> dict[int, int]:
    """Photos come before videos, which have no picture to cut a cover from."""
    if not person_ids:
        return {}
    from_photo = func.coalesce(MediaItem.media_type == MEDIA_TYPE_PHOTO, False)
    place = func.row_number().over(
        partition_by=PersonFace.person_id, order_by=(from_photo.desc(), _clarity().desc(), Face.id))
    ranked = (
        select(PersonFace.person_id, Face.id.label("face_id"), place.label("place"))
        .join(Face, Face.id == PersonFace.face_id)
        .outerjoin(MediaItem, MediaItem.id == Face.media_item_id)
        .where(PersonFace.person_id.in_(person_ids))
        .subquery()
    )
    rows = session.execute(select(ranked.c.person_id, ranked.c.face_id).where(ranked.c.place == 1))
    return {person_id: face_id for person_id, face_id in rows}


def get_people_to_pick_for(session: Session) -> dict[int, str]:
    """People whose faces changed since their cover was picked, with the signature to
    store when it has been. Leaves out people whose cover the user chose."""
    signature = func.printf("%d:%d:%d", _SCORING_VERSION, func.count(PersonFace.face_id), func.sum(PersonFace.face_id))
    rows = session.execute(
        select(Person.id, signature)
        .join(PersonFace, PersonFace.person_id == Person.id)
        .join(Face, Face.id == PersonFace.face_id)
        .join(MediaItem, MediaItem.id == Face.media_item_id)
        .where(MediaItem.media_type == MEDIA_TYPE_PHOTO, or_(Person.cover_is_chosen.is_(False), ~_still_theirs()))
        .group_by(Person.id)
        .having(func.coalesce(Person.cover_signature, "") != signature)
        .order_by(Person.id)
    )
    return {person_id: value for person_id, value in rows}


def _candidates(person_id: int) -> Select:
    clarity = _clarity().label("clarity")
    day = func.coalesce(func.date(MediaItem.date_taken), Face.id)
    in_day = func.row_number().over(partition_by=day, order_by=(clarity.desc(), Face.id)).label("in_day")
    return (
        select(Face.id, MediaItem.full_file_path, MediaItem.orientation, Face.location_top, Face.location_right,
               Face.location_bottom, Face.location_left, PersonFace.similarity, clarity, in_day)
        .join(PersonFace, PersonFace.face_id == Face.id)
        .join(MediaItem, MediaItem.id == Face.media_item_id)
        .where(PersonFace.person_id == person_id, MediaItem.media_type == MEDIA_TYPE_PHOTO,
               Face.location_top.is_not(None), Face.location_right.is_not(None),
               Face.location_bottom.is_not(None), Face.location_left.is_not(None))
    )


def get_candidates(session: Session, person_id: int, limit: int) -> list[CoverCandidate]:
    """The person's clearest faces, from different days where possible, so they aren't all
    from one badly lit event."""
    found = _candidates(person_id).subquery()
    rows = session.execute(
        select(found).order_by(found.c.in_day, found.c.clarity.desc(), found.c.id).limit(limit))
    return [
        CoverCandidate(
            face_id=row.id,
            photo_path=row.full_file_path,
            region={"top": row.location_top, "right": row.location_right,
                    "bottom": row.location_bottom, "left": row.location_left},
            upright_region=row.orientation is not None,
            clarity=float(row.clarity),
            similarity=row.similarity,
        )
        for row in rows
    ]


def store_picked_cover(session: Session, person_id: int, face_id: int | None, signature: str) -> None:
    """Commits. Leaves a cover alone that the user chose in the meantime."""
    session.execute(
        update(Person)
        .where(Person.id == person_id, or_(Person.cover_is_chosen.is_(False), ~_still_theirs()))
        .values(cover_face_id=face_id, cover_is_chosen=False, cover_signature=signature)
        .execution_options(synchronize_session=False))
    session.commit()


def choose_cover(session: Session, person_id: int, face_id: int) -> bool:
    """Make one of the person's faces their cover for good. False when it isn't theirs."""
    if session.scalar(select(PersonFace.face_id).filter_by(person_id=person_id, face_id=face_id)) is None:
        return False
    session.execute(update(Person).where(Person.id == person_id).values(cover_face_id=face_id, cover_is_chosen=True))
    session.commit()
    return True


def forget_cover(session: Session, person_id: int) -> None:
    """Go back to a picked cover, which is picked afresh."""
    session.execute(update(Person).where(Person.id == person_id).values(
        cover_face_id=None, cover_is_chosen=False, cover_signature=None))
    session.commit()

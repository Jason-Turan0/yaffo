"""Labels (`classification_labels`) and the photos and videos that have them
(`media_labels`). Matching them is in yaffo/lib/search/labels.py."""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from yaffo.lib.db.models import ClassificationLabel, MediaEmbedding, MediaLabel

# SQLite caps bound parameters per statement, so long id lists are deleted in parts.
_CHUNK = 500

# {(media item id, label id): score}
Matches = Mapping[tuple[int, int], float]


def get_labels(session: Session) -> list[ClassificationLabel]:
    return session.query(ClassificationLabel).order_by(func.lower(ClassificationLabel.name)).all()


def get_label_by_name(session: Session, name: str) -> ClassificationLabel | None:
    """Ignores case: "Beach" and "beach" would be told apart by nobody."""
    return next((label for label in get_labels(session) if label.name.casefold() == name.casefold()), None)


def create_label(session: Session, name: str, phrase: str, threshold: float) -> ClassificationLabel:
    """Commits. No photo has the label until it is matched (search/labels.py)."""
    label = ClassificationLabel(name=name, phrase=phrase, threshold=threshold)
    session.add(label)
    session.commit()
    return label


def delete_label(session: Session, label_id: int) -> None:
    """Commits. SQLite foreign keys are off, so its photos are let go explicitly."""
    session.query(MediaLabel).filter_by(label_id=label_id).delete()
    session.query(ClassificationLabel).filter_by(id=label_id).delete()
    session.commit()


def label_use_count(session: Session, label_id: int) -> int:
    """How many photos have this label."""
    return session.query(MediaLabel).filter_by(label_id=label_id).count()


def count_media_by_label(session: Session) -> dict[int, int]:
    """How many photos and videos in the library have each label. Unused ones are left out."""
    rows = session.query(MediaLabel.label_id, func.count()).group_by(MediaLabel.label_id).all()
    return {label_id: count for label_id, count in rows}


def replace_label_matches(session: Session, label_id: int, scores: Mapping[int, float]) -> set[int]:
    """Give the label to exactly the items in `scores`, among those whose vectors are
    stored: the others haven't been looked at yet and keep what they have. Returns the ids
    that gained or lost the label. Does not commit."""
    ready = set(session.scalars(select(MediaEmbedding.media_item_id).where(MediaEmbedding.vector.isnot(None)).distinct()))
    before = set(session.scalars(select(MediaLabel.media_item_id).where(MediaLabel.label_id == label_id))) & ready
    after = scores.keys() & ready
    _replace(session, ready, [label_id], {(item, label_id): scores[item] for item in after})
    return before ^ after


def replace_item_labels(session: Session, media_item_ids: Sequence[int], label_ids: Sequence[int],
                        matches: Matches) -> set[int]:
    """Give the items exactly `matches`, among the labels in `label_ids`. Returns the ids
    whose labels changed. Does not commit."""
    before: set[tuple[int, int]] = {
        tuple(row) for start in range(0, len(media_item_ids), _CHUNK)
        for row in session.execute(
            select(MediaLabel.media_item_id, MediaLabel.label_id)
            .where(MediaLabel.media_item_id.in_(media_item_ids[start:start + _CHUNK]),
                   MediaLabel.label_id.in_(label_ids)))
    }
    _replace(session, media_item_ids, label_ids, matches)
    return {item for item, _ in before ^ matches.keys()}


def _replace(session: Session, media_item_ids: Collection[int], label_ids: Sequence[int], matches: Matches) -> None:
    ids = list(media_item_ids)
    for start in range(0, len(ids), _CHUNK):
        session.query(MediaLabel).filter(
            MediaLabel.media_item_id.in_(ids[start:start + _CHUNK]), MediaLabel.label_id.in_(label_ids),
        ).delete(synchronize_session=False)
    if matches:
        session.execute(insert(MediaLabel), [
            {"media_item_id": item, "label_id": label, "confidence": score} for (item, label), score in matches.items()])

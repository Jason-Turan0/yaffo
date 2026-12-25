"""Stored search vectors: what the search model computed for each photo and video frame."""
from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

import numpy as np
from sqlalchemy import exists, func, insert, select
from sqlalchemy.orm import Session

from yaffo.lib.db.models import MEDIA_STATUS_INDEXED, MEDIA_TYPE_VIDEO, MediaEmbedding, MediaItem


class EmbeddingVersion(NamedTuple):
    """Changes whenever a vector is added or removed. Ids are never reused."""
    rows: int
    last_id: int


class PendingItem(NamedTuple):
    media_item_id: int
    path: str
    media_type: str
    duration_seconds: float | None


# One item's vectors, one per sampled frame. Empty when the file can't be read, which is
# stored too, so it isn't tried again on every run.
ItemVectors = tuple[int, Sequence[np.ndarray]]


def _missing():
    return ~exists().where(MediaEmbedding.media_item_id == MediaItem.id)


def get_version(session: Session) -> EmbeddingVersion:
    rows, last_id = session.execute(
        select(func.count(), func.max(MediaEmbedding.id)).where(MediaEmbedding.vector.isnot(None))).one()
    return EmbeddingVersion(rows, last_id or 0)


def load_vectors(session: Session, dimensions: int, after: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """(media item ids, float16 vectors) of the rows with an id above `after`."""
    rows = session.execute(
        select(MediaEmbedding.media_item_id, MediaEmbedding.vector)
        .where(MediaEmbedding.id > after, MediaEmbedding.vector.isnot(None)).order_by(MediaEmbedding.id)).all()
    ids = np.fromiter((row[0] for row in rows), dtype=np.int64, count=len(rows))
    return ids, np.frombuffer(b"".join(row[1] for row in rows), dtype=np.float16).reshape(-1, dimensions)


def count_missing(session: Session) -> int:
    """Indexed photos and videos that a search can't find yet."""
    return session.scalar(
        select(func.count()).select_from(MediaItem).where(MediaItem.status == MEDIA_STATUS_INDEXED, _missing())) or 0


def get_pending(session: Session, include_videos: bool) -> list[PendingItem]:
    """What still needs its vectors: photos first, since videos take much longer, and the
    newest of each first."""
    is_video = MediaItem.media_type == MEDIA_TYPE_VIDEO
    query = (
        select(MediaItem.id, MediaItem.full_file_path, MediaItem.media_type, MediaItem.duration_seconds)
        .where(MediaItem.status == MEDIA_STATUS_INDEXED, _missing())
        .order_by(is_video, MediaItem.date_taken.desc())
    )
    if not include_videos:
        query = query.where(~is_video)
    return [PendingItem(*row) for row in session.execute(query)]


def save(session: Session, items: Sequence[ItemVectors]) -> None:
    """Store the vectors of items that are still in the library, in place of earlier ones.
    Does not commit."""
    ids = [media_item_id for media_item_id, _ in items]
    delete_for_items(session, ids)
    present = set(session.scalars(select(MediaItem.id).where(MediaItem.id.in_(ids))))
    rows = [
        {"media_item_id": media_item_id, "frame": frame,
         "vector": None if vector is None else vector.astype(np.float16).tobytes()}
        for media_item_id, vectors in items if media_item_id in present
        for frame, vector in enumerate(vectors or [None])
    ]
    if rows:
        session.execute(insert(MediaEmbedding), rows)


def delete_for_items(session: Session, media_item_ids: Sequence[int]) -> None:
    """Does not commit."""
    session.query(MediaEmbedding).filter(MediaEmbedding.media_item_id.in_(media_item_ids)).delete(
        synchronize_session=False)

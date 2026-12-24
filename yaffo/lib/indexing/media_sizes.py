"""Fill in the width and height of photos indexed before Yaffo stored them.

Only each file's header is read. Files are read without holding a write lock, then each
chunk is written in one short transaction (the SQLite concurrency rule).
"""
from pathlib import Path

from sqlalchemy.orm import Query, Session

from yaffo.lib.db.models import MEDIA_STATUS_INDEXED, MEDIA_TYPE_PHOTO, MediaItem
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.image import upright_size

logger = get_logger(__name__)

CHUNK = 200


def _without_size(session: Session) -> Query:
    return session.query(MediaItem.id, MediaItem.full_file_path).filter(
        MediaItem.width.is_(None),
        MediaItem.media_type == MEDIA_TYPE_PHOTO,
        MediaItem.status == MEDIA_STATUS_INDEXED,
    )


def has_photos_without_size(session: Session) -> bool:
    return _without_size(session).first() is not None


def fill_media_sizes(session: Session) -> int:
    """Store the missing sizes and return how many were found. A file that can't be
    read (a disconnected drive, a damaged photo) keeps no size and is tried next time."""
    filled = 0
    last_id = 0
    while True:
        rows = _without_size(session).filter(MediaItem.id > last_id).order_by(MediaItem.id).limit(CHUNK).all()
        session.rollback()  # end the read transaction before the slow, lock-free part
        if not rows:
            return filled
        last_id = rows[-1][0]
        sizes: dict[int, tuple[int, int]] = {}
        for media_item_id, path in rows:
            try:
                sizes[media_item_id] = upright_size(Path(path))
            except Exception as error:  # noqa: BLE001 - one bad file mustn't stop the rest
                logger.debug("No size for %s: %s", path, error)
        for media_item_id, (width, height) in sizes.items():
            session.query(MediaItem).filter(MediaItem.id == media_item_id).update(
                {MediaItem.width: width, MediaItem.height: height}, synchronize_session=False)
        session.commit()
        filled += len(sizes)

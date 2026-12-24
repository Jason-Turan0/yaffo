"""Small copies of photos for the grids, so a page of cards doesn't load originals.

A preview is made the first time it is asked for and kept in `previews/` inside the
thumbnail folder. Its name holds the photo's id and a hash of the file's path, size and
modified time, so an edited or moved photo gets a new one.
"""
import hashlib
from pathlib import Path

from sqlalchemy.orm import Session

from yaffo.lib.db.models import MediaItem
from yaffo.lib.files import write_atomic
from yaffo.lib.indexing.thumbnail_marker import ensure_thumbnail_dir
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.image import preview_jpeg_bytes

logger = get_logger(__name__)

PREVIEW_DIR_NAME = "previews"
# Longest edge in pixels: sharp in a 180px-high row on a high-density screen.
PREVIEW_EDGE = 640
# Previews are spread over this many folders, so none holds a whole library.
_FOLDERS = 100


def _preview_path(thumbnail_dir: Path, media_item_id: int, source: Path) -> Path:
    stat = source.stat()
    key = f"{source}|{stat.st_mtime_ns}|{stat.st_size}|{PREVIEW_EDGE}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    folder = thumbnail_dir / PREVIEW_DIR_NAME / f"{media_item_id % _FOLDERS:02d}"
    return folder / f"{media_item_id}_{digest}.jpg"


def photo_preview(thumbnail_dir: Path | None, media_item_id: int, source: Path) -> Path | bytes:
    """The photo's preview: the kept file, or its bytes when it can't be kept (no
    thumbnail folder, or one that is disconnected or full). Raises when the photo
    can't be read."""
    if thumbnail_dir is None or not thumbnail_dir.is_dir():
        return preview_jpeg_bytes(source, PREVIEW_EDGE)
    path = _preview_path(thumbnail_dir, media_item_id, source)
    if path.is_file():
        return path
    data = preview_jpeg_bytes(source, PREVIEW_EDGE)
    try:
        ensure_thumbnail_dir(thumbnail_dir / PREVIEW_DIR_NAME)
        path.parent.mkdir(exist_ok=True)
        write_atomic(path, data)
        for older in path.parent.glob(f"{media_item_id}_*.jpg"):
            if older != path:
                older.unlink(missing_ok=True)
    except OSError as error:
        logger.warning("Could not keep the preview %s: %s", path, error)
        return data
    return path


def delete_orphaned_previews(session: Session, thumbnail_dir: Path) -> int:
    """Delete previews of photos that are no longer in the library."""
    # Listed before the ids are read: a photo added in between keeps its preview.
    previews = list((thumbnail_dir / PREVIEW_DIR_NAME).glob("*/*.jpg"))
    if not previews:
        return 0
    ids = {str(media_item_id) for (media_item_id,) in session.query(MediaItem.id)}
    deleted = 0
    for preview in previews:
        if preview.name.partition("_")[0] in ids:
            continue
        try:
            preview.unlink(missing_ok=True)
            deleted += 1
        except OSError as error:
            logger.warning("Could not delete the preview %s: %s", preview, error)
    return deleted

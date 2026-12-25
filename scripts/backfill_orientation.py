#!/usr/bin/env python3
"""One-off backfill: fill in `media_items.orientation`, and rotate the face boxes
of photos indexed before indexing went upright.

Indexing now transposes a photo by its EXIF orientation before face detection, so
boxes and face thumbnails land in upright, as-displayed pixel space — the space the
browser draws in. Photos indexed earlier hold boxes from the *raw* buffer, which for
an EXIF-rotated file point somewhere else entirely (on a portrait iPhone shot, a face
box can land on a chair). This rotates those boxes in place and re-cuts their
thumbnails from the upright image.

Faces, embeddings and person assignments are left alone: no re-detection happens
here, so nothing you have already assigned is lost. The embeddings of those older
faces were computed from sideways crops and are therefore weaker than they should be
— a full re-index would fix that, at the cost of the assignments.

Idempotent: `orientation IS NULL` is exactly the set of rows that predate the change,
so a second run finds nothing to do, and one that was stopped carries on. Yaffo can stay
open: photos are read without a transaction, then each batch is written at once. A photo
that is indexed again meanwhile is left as indexing stored it.

Run:  python -m scripts.backfill_orientation [--dry-run]
"""
import argparse
import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pillow_heif
from PIL import Image
from sqlalchemy import create_engine, event, inspect, select, update
from sqlalchemy.orm import Session

from yaffo.lib.common import DATA_DIR, MEDIA_TYPE_PHOTO
from yaffo.lib.db.models import Face, MediaItem
from yaffo.lib.files import write_atomic
from yaffo.lib.media.image import (
    ORIENTATION_UPRIGHT,
    exif_orientation,
    upright_box,
    upright_image_from_path,
)

BATCH = 200
READERS = 4
BUSY_TIMEOUT_MS = 60_000
TURNED = range(2, 9)  # the EXIF tags that turn or mirror a photo; some cameras write 0
THUMBNAIL_EDGE = 150  # matches index_photos.save_face_thumbnail

Box = tuple[int, int, int, int]  # top, right, bottom, left


@dataclass(frozen=True)
class OldFace:
    id: int
    thumbnail: str | None
    box: Box


@dataclass(frozen=True)
class Turned:
    """What reading one photo found: its orientation, and its faces' new boxes."""
    media_item_id: int
    orientation: int
    boxes: dict[int, Box]
    recut: int
    problem: str | None = None


def _raw_orientation_and_size(path: Path) -> tuple[int, tuple[int, int]]:
    """From the file's header. HEIC pictures come out of the decoder upright already, and
    without their EXIF, exactly as indexing saw them."""
    if path.suffix.lower() in (".heic", ".heif"):
        try:
            return ORIENTATION_UPRIGHT, pillow_heif.open_heif(str(path)).size
        except Exception:  # noqa: BLE001 - another format behind a .heic name
            pass
    with Image.open(path) as image:
        return exif_orientation(image), image.size


def _recut_thumbnails(photo_path: Path, faces: list[OldFace], boxes: dict[int, Box]) -> int:
    """Re-cut face thumbnails from the upright image, over the existing files so the Face
    rows keep pointing at them."""
    recut = 0
    image = upright_image_from_path(photo_path)
    for face in faces:
        if not face.thumbnail:
            continue
        top, right, bottom, left = boxes[face.id]
        crop = image.crop((left, top, right, bottom))
        crop.thumbnail((THUMBNAIL_EDGE, THUMBNAIL_EDGE))
        buffer = io.BytesIO()
        crop.save(buffer, "JPEG")
        write_atomic(Path(face.thumbnail), buffer.getvalue())
        recut += 1
    return recut


def _read(item: tuple[int, str], faces: list[OldFace], dry_run: bool) -> Turned | None:
    """None when the photo isn't there. Thumbnails are written before the boxes are stored:
    if the run stops in between, the next one makes them again."""
    media_item_id, path = item[0], Path(item[1])
    if not path.exists():
        return None
    try:
        orientation, (raw_width, raw_height) = _raw_orientation_and_size(path)
        if orientation not in TURNED or not faces:
            return Turned(media_item_id, orientation, {}, 0)
        boxes = {
            face.id: upright_box(
                top=face.box[0], right=face.box[1], bottom=face.box[2], left=face.box[3],
                orientation=orientation, raw_width=raw_width, raw_height=raw_height)
            for face in faces
        }
        return Turned(media_item_id, orientation, boxes, 0 if dry_run else _recut_thumbnails(path, faces, boxes))
    except Exception as error:  # noqa: BLE001 - one bad file shouldn't abort the run
        return Turned(media_item_id, ORIENTATION_UPRIGHT, {}, 0, problem=f"{path}: {error}")


def _faces_of(session: Session, media_item_ids: list[int]) -> dict[int, list[OldFace]]:
    faces: dict[int, list[OldFace]] = {}
    for face in session.execute(
        select(Face.id, Face.media_item_id, Face.full_file_path, Face.location_top, Face.location_right,
               Face.location_bottom, Face.location_left).where(Face.media_item_id.in_(media_item_ids))
    ):
        box = (face.location_top, face.location_right, face.location_bottom, face.location_left)
        if None not in box:
            faces.setdefault(face.media_item_id, []).append(OldFace(face.id, face.full_file_path, box))
    return faces


def _store(session: Session, results: list[Turned]) -> None:
    for turned in results:
        claimed = session.execute(
            update(MediaItem).where(MediaItem.id == turned.media_item_id, MediaItem.orientation.is_(None))
            .values(orientation=turned.orientation))
        if not claimed.rowcount:
            continue
        for face_id, (top, right, bottom, left) in turned.boxes.items():
            session.execute(update(Face).where(Face.id == face_id).values(
                location_top=top, location_right=right, location_bottom=bottom, location_left=left))
    session.commit()


def backfill_orientation(dry_run: bool = False) -> None:
    engine = create_engine(f"sqlite:///{DATA_DIR.database}")

    @event.listens_for(engine, "connect")
    def _wait_for_locks(connection, _record) -> None:
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")

    if not DATA_DIR.database.exists() or not any(
            column["name"] == "orientation" for column in inspect(engine).get_columns("media_items")):
        raise SystemExit(f"{DATA_DIR.database} has no orientation column. Start Yaffo once to update it.")

    print(f"Library: {DATA_DIR.database}")
    missing = unreadable = turned_photos = turned_faces = recut = 0
    with Session(engine) as session, ThreadPoolExecutor(READERS) as readers:
        pending = [(row.id, row.full_file_path) for row in session.execute(
            select(MediaItem.id, MediaItem.full_file_path)
            .where(MediaItem.media_type == MEDIA_TYPE_PHOTO, MediaItem.orientation.is_(None))
            .order_by(MediaItem.id))]
        print(f"{len(pending)} photo(s) without a recorded orientation.")
        for start in range(0, len(pending), BATCH):
            batch = pending[start:start + BATCH]
            faces = _faces_of(session, [media_item_id for media_item_id, _path in batch])
            session.rollback()
            results = list(readers.map(lambda item, found=faces: _read(item, found.get(item[0], []), dry_run), batch))
            read = [result for result in results if result is not None and result.problem is None]
            missing += results.count(None)
            for result in results:
                if result is not None and result.problem is not None:
                    unreadable += 1
                    print(f"  ! could not read {result.problem}")
            turned_photos += sum(bool(result.boxes) for result in read)
            turned_faces += sum(len(result.boxes) for result in read)
            recut += sum(result.recut for result in read)
            if not dry_run:
                _store(session, read)
            print(f"  … {start + len(batch)}/{len(pending)}", flush=True)
    engine.dispose()

    print(
        f"{'Would turn' if dry_run else 'Turned'} {turned_faces} face box(es) "
        f"across {turned_photos} EXIF-rotated photo(s); "
        f"{recut} thumbnail(s) re-cut; "
        f"{missing} file(s) missing on disk, {unreadable} unreadable."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="report what would change, write nothing")
    backfill_orientation(**vars(parser.parse_args()))

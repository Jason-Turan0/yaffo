"""Previews: made once, kept in the thumbnail folder, remade when the photo changes, and
removed with it."""
import os
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from yaffo.lib.db import db
from yaffo.lib.db.models import MEDIA_STATUS_INDEXED, MediaItem
from yaffo.lib.indexing.index_photos import delete_orphaned_thumbnails
from yaffo.lib.indexing.media_sizes import fill_media_sizes, has_photos_without_size
from yaffo.lib.indexing.thumbnail_marker import in_marked_thumbnail_dir
from yaffo.lib.media.image import ORIENTATION_UPRIGHT, upright_image_from_path, upright_size
from yaffo.lib.media.preview_cache import PREVIEW_EDGE, delete_orphaned_previews, photo_preview

pytestmark = pytest.mark.unit

REAL_HEIC = Path(__file__).parent / "test_data" / "heic" / "IMG_5195.HEIC"
QUARTER_TURN = 6


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with sessionmaker(engine)() as session:
        yield session
    engine.dispose()


def _photo(path: Path, size=(1600, 1200), orientation=ORIENTATION_UPRIGHT) -> Path:
    exif = Image.Exif()
    exif[274] = orientation
    Image.new("RGB", size, "teal").save(path, exif=exif)
    return path


def _previews(folder: Path) -> list[Path]:
    return list(folder.rglob("*.jpg"))


def test_a_preview_is_upright_small_and_kept(tmp_path):
    thumbnails = tmp_path / "thumbs"
    thumbnails.mkdir()
    photo = _photo(tmp_path / "a.jpg", orientation=QUARTER_TURN)

    preview = photo_preview(thumbnails, 7, photo)

    assert Image.open(preview).size == (PREVIEW_EDGE * 3 // 4, PREVIEW_EDGE)
    written = preview.stat().st_mtime_ns
    assert photo_preview(thumbnails, 7, photo) == preview
    assert preview.stat().st_mtime_ns == written
    # Never indexed as a photo of its own.
    assert in_marked_thumbnail_dir(preview)


def test_an_edited_photo_gets_a_new_preview_in_place_of_the_old(tmp_path):
    thumbnails = tmp_path / "thumbs"
    thumbnails.mkdir()
    photo = _photo(tmp_path / "a.jpg")
    old = photo_preview(thumbnails, 7, photo)
    other = photo_preview(thumbnails, 107, photo)  # shares the folder

    _photo(photo, size=(1200, 1200))
    os.utime(photo, (1, 1))
    new = photo_preview(thumbnails, 7, photo)

    assert Image.open(new).size == (PREVIEW_EDGE, PREVIEW_EDGE)
    assert sorted(_previews(thumbnails)) == sorted([new, other])
    assert old != new


@pytest.mark.parametrize("folder", [None, "disconnected"])
def test_without_a_thumbnail_folder_nothing_is_kept(tmp_path, folder):
    photo = _photo(tmp_path / "a.jpg")
    thumbnails = tmp_path / folder if folder else None

    assert isinstance(photo_preview(thumbnails, 1, photo), bytes)
    assert not (tmp_path / "disconnected").exists()


def test_cleanup_removes_only_previews_of_deleted_photos(tmp_path, session):
    thumbnails = tmp_path / "thumbs"
    thumbnails.mkdir()
    photo = _photo(tmp_path / "a.jpg")
    session.add(MediaItem(id=1, full_file_path=str(photo)))
    session.commit()
    kept = photo_preview(thumbnails, 1, photo)
    photo_preview(thumbnails, 2, photo)

    delete_orphaned_thumbnails(session, thumbnails)  # looks after crops and posters only
    assert len(_previews(thumbnails)) == 2
    assert delete_orphaned_previews(session, thumbnails) == 1
    assert _previews(thumbnails) == [kept]


@pytest.mark.parametrize("orientation", range(1, 9))
def test_size_from_the_header_matches_the_decoded_photo(tmp_path, orientation):
    photo = _photo(tmp_path / "a.jpg", size=(40, 30), orientation=orientation)
    assert upright_size(photo) == upright_image_from_path(photo).size


def test_heic_size_matches_the_decoded_photo(tmp_path):
    assert upright_size(REAL_HEIC) == upright_image_from_path(REAL_HEIC).size
    disguised = tmp_path / "jpeg.heic"
    Image.new("RGB", (32, 24)).save(disguised, format="JPEG")
    assert upright_size(disguised) == (32, 24)


def test_missing_sizes_are_filled_and_unreadable_files_left(tmp_path, session, monkeypatch):
    monkeypatch.setattr("yaffo.lib.indexing.media_sizes.CHUNK", 1)
    session.add_all([
        MediaItem(id=1, full_file_path=str(tmp_path / "gone.jpg"), status=MEDIA_STATUS_INDEXED),
        MediaItem(id=2, full_file_path=str(_photo(tmp_path / "a.jpg", (40, 30), QUARTER_TURN)),
                  status=MEDIA_STATUS_INDEXED),
        MediaItem(id=3, full_file_path=str(_photo(tmp_path / "b.jpg")), status=MEDIA_STATUS_INDEXED,
                  width=5, height=6),
    ])
    session.commit()

    assert fill_media_sizes(session) == 1

    sizes = {item.id: (item.width, item.height) for item in session.query(MediaItem)}
    assert sizes == {1: (None, None), 2: (30, 40), 3: (5, 6)}
    assert has_photos_without_size(session)

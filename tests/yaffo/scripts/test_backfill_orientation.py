"""The one-off that turns face boxes upright, on a library migrated the way the app does it."""
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from scripts import backfill_orientation as script
from yaffo.lib.common import DATA_DIR, MEDIA_TYPE_PHOTO
from yaffo.lib.data_dir import DataDir
from yaffo.lib.db.models import Face, MediaItem
from yaffo.scripts.db.migrate import run_migrations

pytestmark = pytest.mark.unit

QUARTER_TURN = 6
RAW_BOX = (100, 1100, 300, 900)
UPRIGHT_BOX = (900, 700, 1100, 500)


@pytest.fixture
def session(tmp_path, monkeypatch):
    data_dir = DataDir(root=tmp_path, assets=DATA_DIR.assets)
    monkeypatch.setattr(script, "DATA_DIR", data_dir)
    run_migrations(data_dir)
    engine = create_engine(f"sqlite:///{data_dir.database}")
    with sessionmaker(engine)() as session:
        yield session
    engine.dispose()


def _add(session, tmp_path, name, *, orientation, box, width=800, exif_tag=QUARTER_TURN) -> int:
    photo, thumbnail = tmp_path / f"{name}.jpg", tmp_path / f"face_{name}.jpg"
    image = Image.new("RGB", (1200, 800), "teal")
    ImageDraw.Draw(image).rectangle((900, 100, 1100, 300), fill="red")
    exif = Image.Exif()
    exif[274] = exif_tag
    image.save(photo, exif=exif)
    Image.new("RGB", (150, 150), "navy").save(thumbnail)
    item = MediaItem(full_file_path=str(photo), media_type=MEDIA_TYPE_PHOTO, orientation=orientation, width=width)
    session.add(item)
    session.flush()
    top, right, bottom, left = box
    face = Face(full_file_path=str(thumbnail), media_item_id=item.id, location_top=top, location_right=right,
                location_bottom=bottom, location_left=left)
    session.add(face)
    session.commit()
    return face.id


def _box(session, face_id) -> tuple:
    session.expire_all()
    face = session.get(Face, face_id)
    return face.location_top, face.location_right, face.location_bottom, face.location_left


def _center(tmp_path, name):
    return Image.open(tmp_path / f"face_{name}.jpg").convert("RGB").getpixel((75, 75))


def test_old_boxes_are_turned_once_and_their_thumbnails_recut(session, tmp_path):
    old = _add(session, tmp_path, "old", orientation=None, box=RAW_BOX)
    # Already upright, with no size recorded yet: must not be turned again.
    current = _add(session, tmp_path, "current", orientation=QUARTER_TURN, box=UPRIGHT_BOX, width=None)

    for _run in range(2):
        script.backfill_orientation()
        assert _box(session, old) == UPRIGHT_BOX
        assert _box(session, current) == UPRIGHT_BOX

    assert _center(tmp_path, "old")[0] > 200
    assert _center(tmp_path, "current")[0] < 50


def test_a_dry_run_changes_nothing(session, tmp_path):
    old = _add(session, tmp_path, "old", orientation=None, box=RAW_BOX)

    script.backfill_orientation(dry_run=True)

    assert _box(session, old) == RAW_BOX
    assert _center(tmp_path, "old")[0] < 50


def test_a_photo_indexed_again_meanwhile_is_left_alone(session, tmp_path, monkeypatch):
    old = _add(session, tmp_path, "old", orientation=None, box=RAW_BOX)
    read = script._read

    def index_again_after_reading(*args):
        result = read(*args)
        item = session.query(MediaItem).one()
        item.orientation = QUARTER_TURN
        session.query(Face).update(dict(zip(
            ("location_top", "location_right", "location_bottom", "location_left"), UPRIGHT_BOX)))
        session.commit()
        return result

    monkeypatch.setattr(script, "_read", index_again_after_reading)
    script.backfill_orientation()

    assert _box(session, old) == UPRIGHT_BOX


def test_missing_and_unreadable_photos_wait_for_a_later_run(session, tmp_path):
    for name in ("gone", "broken", "fine"):
        _add(session, tmp_path, name, orientation=None, box=RAW_BOX)
    (tmp_path / "gone.jpg").unlink()
    (tmp_path / "broken.jpg").write_bytes(b"not a picture")

    script.backfill_orientation()

    session.expire_all()
    waiting = [Path(item.full_file_path).stem for item in session.query(MediaItem).filter_by(orientation=None)]
    assert waiting == ["gone", "broken"]


def test_a_library_without_the_column_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(script, "DATA_DIR", DataDir(root=tmp_path / "empty", assets=DATA_DIR.assets))
    with pytest.raises(SystemExit, match="Start Yaffo once"):
        script.backfill_orientation()


def test_a_photo_with_a_meaningless_tag_keeps_its_boxes_and_thumbnails(session, tmp_path):
    face = _add(session, tmp_path, "zero", orientation=None, box=RAW_BOX, exif_tag=0)

    script.backfill_orientation()

    assert _box(session, face) == RAW_BOX
    assert _center(tmp_path, "zero")[0] < 50

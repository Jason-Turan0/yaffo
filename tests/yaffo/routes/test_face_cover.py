"""The People page's covers: a wider crop than the face's thumbnail, cut on request."""
import io

import pytest
from PIL import Image, ImageDraw

from yaffo.lib.common import MEDIA_TYPE_PHOTO, MEDIA_TYPE_VIDEO
from yaffo.lib.db import db
from yaffo.lib.db.models import FACE_STATUS_ASSIGNED, Face, MediaItem, Person, PersonFace
from yaffo.lib.db.repositories.person_cover_repository import get_cover_face_ids, get_people_to_pick_for
from yaffo.lib.faces.face_cover import COVER_EDGE
from yaffo.lib.task_refs import PICK_COVERS

pytestmark = pytest.mark.unit

QUARTER_TURN = 6
THUMBNAIL_SIZE = (150, 150)


def _add_face(tmp_path, *, box=(300, 500, 500, 300), size=(1200, 800), orientation=1, exif=1,
              media_type=MEDIA_TYPE_PHOTO, name="a", det_score=0.9) -> Face:
    """A teal photo with a red face at `box` (top, right, bottom, left) in its raw pixels."""
    top, right, bottom, left = box
    photo = tmp_path / f"{name}.jpg"
    image = Image.new("RGB", size, "teal")
    ImageDraw.Draw(image).rectangle((left, top, right, bottom), fill="red")
    tags = Image.Exif()
    tags[274] = exif
    image.save(photo, exif=tags)
    thumbnail = tmp_path / f"face_{name}.jpg"
    Image.new("RGB", THUMBNAIL_SIZE, "red").save(thumbnail)
    item = MediaItem(full_file_path=str(photo), media_type=media_type, orientation=orientation)
    db.session.add(item)
    db.session.flush()
    face = Face(full_file_path=str(thumbnail), media_item_id=item.id, status=FACE_STATUS_ASSIGNED,
                det_score=det_score, location_top=top, location_right=right, location_bottom=bottom,
                location_left=left)
    db.session.add(face)
    db.session.commit()
    return face


def _picture(response) -> Image.Image:
    assert response.status_code == 200
    return Image.open(io.BytesIO(response.data)).convert("RGB")


def _is_red(pixel) -> bool:
    return pixel[0] > 200 and pixel[1] < 60


def test_a_cover_has_room_around_the_face(client, tmp_path):
    cover = _picture(client.get(f"/faces/{_add_face(tmp_path).id}/cover"))

    assert cover.size == (360, 360)  # 1.8 times the 200px face, never enlarged
    assert _is_red(cover.getpixel((180, 180)))
    assert not _is_red(cover.getpixel((40, 40)))


def test_a_cover_of_a_big_face_is_shrunk(client, tmp_path):
    face = _add_face(tmp_path, box=(500, 1500, 1500, 500), size=(2400, 2400))

    assert _picture(client.get(f"/faces/{face.id}/cover")).size == (COVER_EDGE, COVER_EDGE)


def test_a_cover_stays_square_and_inside_the_photo(client, tmp_path):
    corner = _add_face(tmp_path, box=(0, 200, 200, 0), name="corner")
    whole = _add_face(tmp_path, box=(0, 290, 290, 0), size=(400, 300), name="whole")

    cover = _picture(client.get(f"/faces/{corner.id}/cover"))
    assert cover.size == (360, 360)
    assert _is_red(cover.getpixel((5, 5)))
    assert _picture(client.get(f"/faces/{whole.id}/cover")).size == (300, 300)


def test_a_face_saved_before_photos_were_turned_upright_is_still_found(client, tmp_path):
    face = _add_face(tmp_path, box=(100, 1100, 300, 900), exif=QUARTER_TURN, orientation=None)

    assert _is_red(_picture(client.get(f"/faces/{face.id}/cover")).getpixel((180, 180)))


def test_the_browser_keeps_a_cover_until_the_face_or_photo_changes(client, tmp_path):
    face = _add_face(tmp_path)
    url = f"/faces/{face.id}/cover"
    etag = client.get(url).headers["ETag"]

    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
    face = db.session.get(Face, face.id)
    face.location_left += 10
    db.session.commit()
    moved = client.get(url, headers={"If-None-Match": etag})
    assert moved.status_code == 200
    Image.new("RGB", (900, 900), "navy").save(tmp_path / "a.jpg")
    assert client.get(url, headers={"If-None-Match": moved.headers["ETag"]}).status_code == 200


@pytest.mark.parametrize("problem", ["missing photo", "unreadable photo", "video", "no region"])
def test_the_thumbnail_stands_in_when_no_cover_can_be_cut(client, tmp_path, problem):
    face = _add_face(tmp_path, media_type=MEDIA_TYPE_VIDEO if problem == "video" else MEDIA_TYPE_PHOTO)
    if problem == "missing photo":
        (tmp_path / "a.jpg").unlink()
    elif problem == "unreadable photo":
        (tmp_path / "a.jpg").write_bytes(b"not a picture")
    elif problem == "no region":
        face.location_top = None
        db.session.commit()

    assert _picture(client.get(f"/faces/{face.id}/cover")).size == THUMBNAIL_SIZE


def test_an_unknown_face_is_not_found(client):
    assert client.get("/faces/999/cover").status_code == 404


def test_people_are_shown_by_a_photo_face_when_they_have_one(client, tmp_path):
    video = _add_face(tmp_path, media_type=MEDIA_TYPE_VIDEO, name="video", det_score=0.95)
    photo = _add_face(tmp_path, name="photo", det_score=0.7)
    only_video = _add_face(tmp_path, media_type=MEDIA_TYPE_VIDEO, name="only")
    both, one = Person(name="Both"), Person(name="One")
    db.session.add_all([both, one])
    db.session.flush()
    db.session.add_all([PersonFace(person_id=both.id, face_id=video.id), PersonFace(person_id=both.id, face_id=photo.id),
                        PersonFace(person_id=one.id, face_id=only_video.id)])
    db.session.commit()

    assert get_cover_face_ids(db.session) == {both.id: photo.id, one.id: only_video.id}
    assert f"/faces/{photo.id}/cover" in client.get("/people").get_data(as_text=True)


@pytest.mark.parametrize("alone_score, alone_wins", [(0.88, True), (0.7, False)])
def test_a_photo_of_someone_alone_is_preferred_unless_it_is_much_less_clear(client, tmp_path, alone_score, alone_wins):
    together = _add_face(tmp_path, name="together", det_score=0.92)
    db.session.add(Face(media_item_id=together.media_item_id, status=FACE_STATUS_ASSIGNED, det_score=0.9))
    alone = _add_face(tmp_path, name="alone", det_score=alone_score)
    person = Person(name="Maya")
    db.session.add(person)
    db.session.flush()
    db.session.add_all([PersonFace(person_id=person.id, face_id=face.id) for face in (together, alone)])
    db.session.commit()

    assert get_cover_face_ids(db.session) == {person.id: alone.id if alone_wins else together.id}


@pytest.fixture
def maya(tmp_path) -> Person:
    """Someone with two faces, `first` the clearer."""
    first, second = _add_face(tmp_path, name="first", det_score=0.9), _add_face(tmp_path, name="second", det_score=0.6)
    person = Person(name="Maya")
    db.session.add(person)
    db.session.flush()
    db.session.add_all([PersonFace(person_id=person.id, face_id=face.id) for face in (first, second)])
    db.session.commit()
    return person


def _cover(person_id) -> int:
    db.session.expire_all()
    return get_cover_face_ids(db.session)[person_id]


def test_a_chosen_cover_stays_until_yaffo_may_pick_again(client, maya):
    url, page = f"/people/{maya.id}/cover", f"/people/{maya.id}/faces"
    assert _cover(maya.id) == 1
    assert "Let Yaffo Pick the Cover" not in client.get(page).get_data(as_text=True)

    assert client.post(url, data={"faces": "2"}).status_code == 302
    assert _cover(maya.id) == 2
    assert get_people_to_pick_for(db.session) == {}
    assert "Let Yaffo Pick the Cover" in client.get(page).get_data(as_text=True)

    client.post(url)
    assert _cover(maya.id) == 1
    assert list(get_people_to_pick_for(db.session)) == [maya.id]


def test_only_a_face_of_theirs_can_be_the_cover(client, tmp_path, maya):
    stranger = _add_face(tmp_path, name="stranger")
    client.post(f"/people/{maya.id}/cover", data={"faces": str(stranger.id)})
    assert _cover(maya.id) == 1


def test_a_chosen_cover_that_moves_to_someone_else_is_replaced(client, maya):
    client.post(f"/people/{maya.id}/cover", data={"faces": "2"})
    client.post(f"/people/{maya.id}/faces/remove", data={"faces": "2"})
    assert _cover(maya.id) == 1
    assert list(get_people_to_pick_for(db.session)) == [maya.id]


@pytest.mark.parametrize("installed", [True, False])
def test_the_people_page_has_covers_picked_when_faces_changed(client, maya, queued, monkeypatch, installed):
    monkeypatch.setattr("yaffo.lib.faces.face_analysis.FaceDetector.is_installed", lambda _self: installed)
    monkeypatch.setattr("yaffo.lib.search.media_search.MediaSearch.is_installed", lambda _self: installed)
    client.get("/people")
    assert queued.calls == ([(PICK_COVERS.name,)] if installed else [])

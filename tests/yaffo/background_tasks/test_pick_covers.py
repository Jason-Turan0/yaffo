"""Picking the face on each person's card."""
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from tests.yaffo.fakes import FakeFaceDetector, FakeSearchModel
from yaffo.lib.db import db
from yaffo.lib.db.models import FACE_STATUS_ASSIGNED, Face, MediaItem, Person, PersonFace
from yaffo.lib.db.repositories.person_cover_repository import (
    choose_cover, get_candidates, get_cover_face_ids, get_people_to_pick_for,
)
from yaffo.lib.faces.face_analysis import DetectedFace
from yaffo.lib.model_errors import ModelLoadFailed
from yaffo.taskq import TaskContext
from yaffo.tasks.cover_score import BAD_COVERS, GOOD_COVER, facing_camera, light, looks_like_them, sharpness
from yaffo.tasks.implementations.pick_covers import pick_covers_task

pytestmark = pytest.mark.unit

MAYA = 1


def _face(left_eye, right_eye, nose, box=(0, 100, 100, 0)) -> DetectedFace:
    mouth = [(35, 75), (65, 75)]
    return DetectedFace(*box, embedding=np.zeros(1), landmarks=np.array([left_eye, right_eye, nose, *mouth], dtype=float))


LEVEL = _face((30, 40), (70, 40), (50, 60))


def _detector(installed=True, **kwargs):
    detector = FakeFaceDetector(kwargs.pop("faces", [LEVEL]), **kwargs)
    detector.is_installed = lambda: installed
    return detector


def _search(**kwargs):
    good, bad = np.array([1.0, 0.0]), np.array([0.0, 1.0])
    return FakeSearchModel({GOOD_COVER: good, **dict.fromkeys(BAD_COVERS, bad)}, image=lambda _image: good, **kwargs)


@pytest.fixture
def engine(tmp_path):
    """Maya's clearest face, going by the detector, is on a dark photo."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Person(id=MAYA, name="Maya"))
        for i, (shade, det_score) in enumerate([(10, 0.9), (130, 0.8)], start=1):
            photo = tmp_path / f"{i}.png"
            Image.new("RGB", (600, 600), (shade,) * 3).save(photo)
            session.add(MediaItem(id=i, full_file_path=str(photo), orientation=1, date_taken=f"2020-01-0{i}T10:00:00"))
            session.flush()
            session.add(Face(id=i, media_item_id=i, status=FACE_STATUS_ASSIGNED, det_score=det_score,
                             location_top=100, location_right=400, location_bottom=400, location_left=100))
            session.flush()
            session.add(PersonFace(person_id=MAYA, face_id=i))
        session.commit()
    yield engine
    engine.dispose()


def _run(engine, faces=None, search=None):
    services = SimpleNamespace(faces=faces or _detector(), search=search or _search())
    pick_covers_task(task=TaskContext("run-1", sessionmaker(engine), services))
    return services


def _state(engine):
    with Session(engine) as session:
        return get_cover_face_ids(session)[MAYA], list(get_people_to_pick_for(session))


def test_the_better_looking_face_is_stored_and_not_scored_again(engine):
    assert _state(engine) == (1, [MAYA])
    services = _run(engine)
    assert _state(engine) == (2, [])
    assert services.search.unloads == 1

    again = _run(engine)
    assert again.faces.shapes == [] and again.search.asked == []


def test_a_change_of_faces_has_the_cover_picked_again(engine):
    _run(engine)
    with Session(engine) as session:
        session.query(PersonFace).filter_by(face_id=2).delete()
        session.commit()
    assert _state(engine) == (1, [MAYA])
    _run(engine)
    assert _state(engine) == (1, [])


def test_a_chosen_cover_is_left_alone(engine):
    with Session(engine) as session:
        assert choose_cover(session, MAYA, 1)
    assert _run(engine).faces.shapes == []
    assert _state(engine) == (1, [])


def test_an_unreadable_photo_is_passed_over(engine, tmp_path):
    (tmp_path / "2.png").unlink()
    _run(engine)
    assert _state(engine) == (1, [])


def test_nobody_is_stored_while_their_photos_are_disconnected(engine, tmp_path):
    for photo in tmp_path.glob("*.png"):
        photo.unlink()
    _run(engine)
    assert _state(engine) == (1, [MAYA])


@pytest.mark.parametrize("services", [
    {"faces": _detector(installed=False)},
    {"search": _search(installed=False)},
    {"faces": _detector(error=ModelLoadFailed("broken"))},
    {"search": _search(error=ModelLoadFailed("broken"))},
])
def test_without_a_working_model_the_clearest_face_stays(engine, services):
    _run(engine, **services)
    assert _state(engine) == (1, [MAYA])


def test_candidates_come_from_different_days_first(engine, tmp_path):
    with Session(engine) as session:
        session.query(MediaItem).update({"date_taken": "2020-01-01T10:00:00"})
        session.add(MediaItem(id=3, full_file_path=str(tmp_path / "3.png"), date_taken="2021-05-05T10:00:00"))
        session.add(Face(id=3, media_item_id=3, status=FACE_STATUS_ASSIGNED, det_score=0.3, location_top=0,
                         location_right=9, location_bottom=9, location_left=0))
        session.flush()
        session.add(PersonFace(person_id=MAYA, face_id=3))
        session.commit()
        assert [c.face_id for c in get_candidates(session, MAYA, 3)] == [1, 3, 2]
        assert len(get_candidates(session, MAYA, 2)) == 2


def test_light_and_sharpness():
    noise = Image.fromarray(np.random.default_rng(0).integers(60, 190, (200, 200), dtype=np.uint8))
    flat = Image.new("L", (200, 200), 130)
    assert light(flat) == 1
    assert light(Image.new("L", (200, 200), 15)) == light(Image.new("L", (200, 200), 250)) == 0
    assert sharpness(noise) > 0.9
    assert sharpness(flat) == 0


def test_facing_the_camera():
    center = (50, 50)
    assert facing_camera([LEVEL], center) == 1
    assert facing_camera([_face((30, 40), (70, 40), (68, 60))], center) == 0  # turned away
    assert facing_camera([_face((40, 30), (40, 70), (20, 50))], center) == 0  # on its side
    assert facing_camera([], center) == 0
    elsewhere = _face((330, 40), (370, 40), (368, 60), box=(0, 400, 100, 300))
    assert facing_camera([elsewhere, LEVEL], center) == 1


def test_a_face_unlike_the_persons_others_scores_low():
    assert looks_like_them(None) == looks_like_them(0.6) == 1
    assert looks_like_them(0.1) == 0

"""Grouping unknown faces into people worth naming."""
from dataclasses import replace

import numpy as np
import pytest

from yaffo.lib.faces.face_clusters import cluster_faces
from yaffo.lib.faces.suggested_people import UnknownFace, required_days, suggest_people

pytestmark = pytest.mark.unit

RNG_SEED = 3


def _someone(seed: int) -> np.ndarray:
    face = np.random.default_rng(seed).normal(size=512)
    return face / np.linalg.norm(face)


def _faces(person: int, days: list[str | None], first_id: int = 1) -> list[UnknownFace]:
    rng = np.random.default_rng(RNG_SEED + person)
    faces = []
    for offset, day in enumerate(days):
        face = _someone(person) + rng.normal(scale=0.015, size=512)
        faces.append(UnknownFace(first_id + offset, day, first_id + offset, (face / np.linalg.norm(face)).astype(np.float32), 0.9))
    return faces


def _days(count: int) -> list[str]:
    return [f"2024-05-{day:02}" for day in range(1, count + 1)]


def test_counts_days_not_photos():
    party_guest = _faces(1, ["2024-05-01"] * 40)
    cousin = _faces(2, _days(5), first_id=100)
    [suggestion] = suggest_people(party_guest + cousin, 5)
    assert sorted(suggestion.face_ids) == [100, 101, 102, 103, 104]
    assert suggestion.day_count == 5


def test_undated_photos_join_the_group_but_not_the_count():
    faces = _faces(1, [*_days(4), None, None])
    assert suggest_people(faces, 5) == []
    [suggestion] = suggest_people(faces, 4)
    assert len(suggestion.face_ids) == 6


def test_most_days_come_first():
    result = suggest_people(_faces(1, _days(5)) + _faces(2, _days(9), first_id=50), 5)
    assert [suggestion.day_count for suggestion in result] == [9, 5]


def test_a_dismissed_person_is_not_suggested_again():
    first, second = _faces(1, _days(6)), _faces(2, _days(6), first_id=50)
    dismissed = suggest_people(first, 5)[0].embedding
    [left] = suggest_people(_faces(1, _days(8), first_id=200) + second, 5, [dismissed])
    assert min(left.face_ids) == 50


def test_different_people_chained_together_are_not_one_suggestion():
    """Each face is close to the next, but the first and last are nothing alike."""
    people = [_someone(seed) for seed in range(6)]
    chain = [
        (1 - step) * here + step * there
        for here, there in zip(people, people[1:], strict=False)
        for step in np.linspace(0, 1, 5, endpoint=False)
    ]
    faces = [UnknownFace(i, f"2024-06-{i + 1:02}", i, (face / np.linalg.norm(face)).astype(np.float32), 0.9)
             for i, face in enumerate(chain)]
    assert len(cluster_faces([face.id for face in faces], [face.embedding for face in faces], 0.5)) == 1
    assert all(len(suggestion.face_ids) < len(faces) / 2 for suggestion in suggest_people(faces, 3))


def test_look_alikes_in_the_same_photos_are_told_apart():
    """Siblings can be alike enough to group, but two faces in one photo are two people."""
    shared, one, other = _someone(1), _someone(2), _someone(3)
    faces = []
    for photo, day in enumerate(_days(8)):
        for sibling, own in enumerate((one, other)):
            face = np.sqrt(0.55) * shared + np.sqrt(0.45) * own
            face += np.random.default_rng(photo * 2 + sibling).normal(scale=0.01, size=512)
            faces.append(UnknownFace(photo * 2 + sibling, day, photo, (face / np.linalg.norm(face)).astype(np.float32), 0.9))
    assert len(cluster_faces([face.id for face in faces], [face.embedding for face in faces], 0.5)) == 1
    suggestions = suggest_people(faces, 5)
    assert sorted(sorted(suggestion.face_ids) for suggestion in suggestions) == [
        list(range(0, 16, 2)), list(range(1, 16, 2))]


def test_the_same_face_many_times_in_one_video_is_one_person():
    faces = [replace(face, photo_id=None) for face in _faces(1, ["2024-05-01"] * 6 + _days(5))]
    assert len(suggest_people(faces, 5)[0].face_ids) == 11


@pytest.mark.parametrize("confidences, suggested", [([0.6] * 5 + [0.9], False), ([0.6, 0.6] + [0.8] * 4, True)])
def test_a_group_of_mostly_unclear_faces_is_not_a_person(confidences, suggested):
    faces = [replace(face, confidence=confidence)
             for face, confidence in zip(_faces(1, _days(6)), confidences, strict=True)]
    assert bool(suggest_people(faces, 5)) == suggested


def test_nothing_to_suggest():
    assert suggest_people([], 5) == []


@pytest.mark.parametrize("setting, library_days, expected", [(5, 29, 2), (5, 30, 5), (2, 400, 2), (20, 1, 2)])
def test_small_libraries_need_fewer_days(setting, library_days, expected):
    assert required_days(setting, library_days) == expected

"""Finding people worth naming: faces nobody is assigned to that keep turning up.

Counting the days a face was photographed on, rather than its photos, separates someone
in the user's life from a stranger who is in every picture of one party.
"""
from collections.abc import Collection
from dataclasses import dataclass

import numpy as np

from yaffo.lib.faces.face_clusters import cluster_faces

SUGGEST_PEOPLE_DEFAULT_DAYS = 5
# A library covering few days would never reach the usual number, just when suggestions
# help most, so it uses a lower one.
SMALL_LIBRARY_DAYS = 30
SMALL_LIBRARY_MIN_DAYS = 2

# Faces are grouped at the first similarity. A group that isn't one person (see
# _is_one_person) is split at the next one, and dropped if it's still mixed after the last.
# Without this, poor-quality faces chain into one huge meaningless group.
_SIMILARITIES = (0.5, 0.6, 0.7)
_MIN_COHESION = 0.6
# Someone is in a photo once, give or take a mirror or a collage. More repeats than this
# share means look-alikes, such as siblings, were grouped together.
_MAX_REPEATED_SHARE = 0.1
# How sure the detector was of a group's typical face. The backs of heads, blurs and
# things that aren't faces look alike to the face model, however many days they span.
# In a library of 73,000 faces, a group of 1,773 of those had 0.60; real people had 0.70 up.
_MIN_TYPICAL_CONFIDENCE = 0.67
# As alike as faces must be to be grouped, so a group like a dismissed one is that person.
_DISMISSED_SIMILARITY = _SIMILARITIES[0]


@dataclass(frozen=True)
class UnknownFace:
    id: int
    day: str | None  # YYYY-MM-DD
    photo_id: int | None  # None for a video, where one person has many faces
    embedding: np.ndarray
    confidence: float  # the detector's, 0-1


@dataclass(frozen=True)
class SuggestedGroup:
    face_ids: list[int]
    embedding: np.ndarray  # the most typical face's
    day_count: int


def required_days(setting: int, library_days: int) -> int:
    return min(setting, SMALL_LIBRARY_MIN_DAYS) if library_days < SMALL_LIBRARY_DAYS else setting


def _cohesion(embeddings: np.ndarray) -> float:
    """1 when every face is the same, lower the more they differ."""
    return float(np.linalg.norm(embeddings.mean(axis=0)))


def _is_one_person(group: np.ndarray, embeddings: np.ndarray, faces: list[UnknownFace]) -> bool:
    photos = [faces[row].photo_id for row in group if faces[row].photo_id is not None]
    repeated = len(photos) - len(set(photos))
    return (repeated <= _MAX_REPEATED_SHARE * len(photos)
            and _cohesion(embeddings[group]) >= _MIN_COHESION
            and float(np.median([faces[row].confidence for row in group])) >= _MIN_TYPICAL_CONFIDENCE)


def _one_person_groups(
    rows: np.ndarray, embeddings: np.ndarray, faces: list[UnknownFace], similarities: tuple[float, ...],
) -> list[np.ndarray]:
    if not similarities:
        return []
    groups = []
    for _label, members in cluster_faces(rows.tolist(), list(embeddings[rows]), similarities[0]):
        group = np.array(members)
        if _is_one_person(group, embeddings, faces):
            groups.append(group)
        else:
            groups.extend(_one_person_groups(group, embeddings, faces, similarities[1:]))
    return groups


def suggest_people(
    faces: list[UnknownFace], min_days: int, dismissed: Collection[np.ndarray] = (),
) -> list[SuggestedGroup]:
    """Groups of the same unknown face seen on at least `min_days` days, most days first.
    Photos without a date don't count towards the days. Groups that look like a
    `dismissed` face are left out."""
    if not faces:
        return []
    embeddings = np.vstack([face.embedding for face in faces]).astype(np.float32)
    suggestions = []
    for group in _one_person_groups(np.arange(len(faces)), embeddings, faces, _SIMILARITIES):
        members = [faces[row] for row in group]
        days = {face.day for face in members if face.day is not None}
        if len(days) < min_days:
            continue
        # einsum rather than `@`: Apple's BLAS emits spurious overflow warnings here.
        closeness = np.einsum("fd,d->f", embeddings[group], embeddings[group].mean(axis=0))
        typical = embeddings[group[int(closeness.argmax())]]
        if any(float(np.einsum("d,d->", typical, face)) >= _DISMISSED_SIMILARITY for face in dismissed):
            continue
        suggestions.append(SuggestedGroup(
            face_ids=[face.id for face in members],
            embedding=typical,
            day_count=len(days),
        ))
    return sorted(suggestions, key=lambda s: (s.day_count, len(s.face_ids)), reverse=True)

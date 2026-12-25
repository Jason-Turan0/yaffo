"""Pick the face on each person's card, for people whose faces changed since last time.

The People page queues it. It compares each person's best candidates by looking at the
photos, which takes a few seconds a person, so the result is stored.
"""
from pathlib import Path

import numpy as np

from yaffo.lib.db.repositories.person_cover_repository import (
    CoverCandidate, get_candidates, get_people_to_pick_for, store_picked_cover,
)
from yaffo.lib.faces.face_analysis import (
    DEFAULT_DETECTION_SIZE, DEFAULT_DETECTION_THRESHOLD, DETECTION_SIZES, DETECTION_THRESHOLDS, DetectionSettings,
    FaceDetector,
)
from yaffo.lib.faces.face_cover import cut_cover
from yaffo.lib.logging_config import get_logger
from yaffo.lib.model_errors import ModelUnavailable
from yaffo.lib.search.search_model import SearchModel
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import PICK_COVERS
from yaffo.taskq import TaskContext
from yaffo.tasks.cover_score import (
    BAD_COVERS, GOOD_COVER, CoverPhrases, cover_score, facing_camera, fits_description, light, looks_like_them,
    sharpness,
)
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__)

CANDIDATES = 30
_DETECTION = DetectionSettings(
    threshold=DETECTION_THRESHOLDS[DEFAULT_DETECTION_THRESHOLD], size=DETECTION_SIZES[DEFAULT_DETECTION_SIZE])


def _score(candidate: CoverCandidate, faces: FaceDetector, search: SearchModel, phrases: CoverPhrases) -> float:
    cut = cut_cover(Path(candidate.photo_path), candidate.region, candidate.upright_region)
    return cover_score(
        clarity=candidate.clarity,
        light=light(cut.face),
        sharpness=sharpness(cut.face),
        facing=facing_camera(faces.detect(np.asarray(cut.cover), _DETECTION), cut.face_center),
        description=fits_description(search.embed_image(cut.cover), phrases),
        likeness=looks_like_them(candidate.similarity),
    )


def _best(
    candidates: list[CoverCandidate], faces: FaceDetector, search: SearchModel, phrases: CoverPhrases,
) -> int | None:
    """The best candidate's face, or None when no photo could be read."""
    scores: dict[int, float] = {}
    for candidate in candidates:
        try:
            scores[candidate.face_id] = _score(candidate, faces, search, phrases)
        except ModelUnavailable:
            raise
        except Exception as error:  # noqa: BLE001 - one bad or unplugged photo shouldn't stop the rest
            logger.warning("Could not score face %s for a cover: %s", candidate.face_id, error)
    return max(scores, key=lambda face_id: scores[face_id]) if scores else None


@task_queue.implements(PICK_COVERS)
def pick_covers_task(*, task: TaskContext[WorkerServices]) -> None:
    """Replay-safe: each person is stored as they are done, so a requeued run only finds the
    rest. Someone whose photos can't be read now is left for a later run."""
    faces, search = task.services.faces, task.services.search
    if not (faces.is_installed() and search.is_installed()):
        return
    with task.session_factory() as session:
        people = get_people_to_pick_for(session)
        if not people:
            return
        try:
            phrases = CoverPhrases(search.embed_phrase(GOOD_COVER), [search.embed_phrase(bad) for bad in BAD_COVERS])
            for person_id, signature in people.items():
                candidates = get_candidates(session, person_id, CANDIDATES)
                session.rollback()  # looking at photos is slow; don't hold a read transaction
                best = _best(candidates, faces, search, phrases)
                if best is not None or not candidates:
                    store_picked_cover(session, person_id, best, signature)
        except ModelUnavailable as error:
            logger.warning("Could not pick covers: %s", error)
        finally:
            search.unload()  # the phrase encoder is large, and rarely needed here

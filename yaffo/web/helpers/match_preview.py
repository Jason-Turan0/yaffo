"""What auto-assign would do at each match threshold, tried on the faces already assigned.

The settings form shows this while the threshold is being chosen. It scores all the faces
together and applies the automation's own rule (lib/faces/match_rule) at every threshold,
so the browser needs one request however often the value changes.

Current assignments are not verified, and they shaped the reference faces they are
scored against, so this describes a setting's effect rather than its accuracy.
"""
from dataclasses import dataclass

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib.db.repositories import person_repository
from yaffo.lib.faces.match_rule import decide_match
from yaffo.lib.faces.similarity import load_embedding, ui_threshold_to_similarity

UI_THRESHOLDS = range(101)


@dataclass(frozen=True)
class MatchOutcomes:
    """Face counts per threshold, indexed by the 0-100 UI value."""
    same_person: list[int]
    other_person: list[int]
    unclear: list[int]
    no_match: list[int]


@dataclass(frozen=True)
class MatchPreview:
    total: int
    clear_winner: MatchOutcomes
    best_match: MatchOutcomes


def _unit(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)


def _outcomes(
    best: np.ndarray, second: np.ndarray, same: np.ndarray, *, always_use_best: bool,
) -> MatchOutcomes:
    outcomes = MatchOutcomes([], [], [], [])
    for ui_value in UI_THRESHOLDS:
        assign, unclear = decide_match(
            best, second, ui_threshold_to_similarity(ui_value), always_use_best=always_use_best)
        outcomes.same_person.append(int((assign & same).sum()))
        outcomes.other_person.append(int((assign & ~same).sum()))
        outcomes.unclear.append(int(unclear.sum()))
        outcomes.no_match.append(int((~assign & ~unclear).sum()))
    return outcomes


def build_match_preview(session: Session) -> MatchPreview:
    people = person_repository.get_people_with_embeddings(session)
    galleries = [
        _unit(np.vstack([load_embedding(stage.avg_embedding) for stage in person.stage_embeddings]))
        for person in people
    ]
    column = {person.id: index for index, person in enumerate(people)}
    best, second, same = [np.empty(0)], [np.empty(0)], [np.empty(0, dtype=bool)]

    for batch in person_repository.assigned_embedding_batches(session):
        faces = _unit(np.vstack([load_embedding(embedding) for _person_id, embedding in batch]))
        # einsum rather than `@`: Apple's BLAS emits spurious overflow warnings here.
        scores = np.column_stack([
            np.einsum("fd,rd->fr", faces, gallery).max(axis=1) for gallery in galleries
        ])
        own = np.array([column[person_id] for person_id, _embedding in batch])
        ranked = np.sort(scores, axis=1)
        best.append(ranked[:, -1])
        second.append(ranked[:, -2] if len(people) > 1 else np.full(len(batch), -np.inf))
        same.append(scores.argmax(axis=1) == own)

    best_scores, second_scores, same_person = (np.concatenate(parts) for parts in (best, second, same))
    return MatchPreview(
        total=len(best_scores),
        clear_winner=_outcomes(best_scores, second_scores, same_person, always_use_best=False),
        best_match=_outcomes(best_scores, second_scores, same_person, always_use_best=True),
    )

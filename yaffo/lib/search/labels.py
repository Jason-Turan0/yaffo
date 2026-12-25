"""Labels as saved searches: which photos and videos a label's phrase fits.

A label is matched with the whole library once, when it is saved (web) or when a worker
finds it unmatched. From then on its stored vector is all that new photos are compared with.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib.db.models import AUTOMATION_HANDLER_PREPARE_SEARCH, ClassificationLabel
from yaffo.lib.db.repositories import (
    automation_repository, classification_repository, media_embedding_repository,
)
from yaffo.lib.db.repositories.media_embedding_repository import ItemVectors
from yaffo.lib.db.repositories.settings_repository import Setting
from yaffo.lib.search.media_search import MediaSearch, rank
from yaffo.lib.search.search_model import EMBEDDING_DIM, SearchModel
from yaffo.lib.search.tokenizer import clean_phrase
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import PREPARE_SEARCH

# The cutoff of a label that nobody has looked at: one that comes with Yaffo or that an
# automation adds. Stricter than a search (MATCH_THRESHOLD), which is where the label page
# starts, so that a search and the label saved from it show the same photos. Measured on hand-checked photos (benchmarks/labels).
LABEL_THRESHOLD = 0.093

# Labels from before they were saved searches (migration 024) are matched anew, item by
# item. That isn't news about the items, so up to this id nothing is announced. 0 once the
# whole library is done.
CONVERTED_THROUGH = Setting("labels_converted_through_id", "int", 0, int, str)


@dataclass(frozen=True)
class LabelMatcher:
    """The matched labels, ready to compare new photos with."""
    ids: list[int]
    thresholds: np.ndarray
    vectors: np.ndarray  # one row per label

    def scores(self, item: ItemVectors) -> dict[tuple[int, int], float]:
        """The labels that fit an item, by (media item id, label id). A video counts with
        its best frame."""
        media_item_id, frames = item
        if not self.ids or not len(frames):
            return {}
        with np.errstate(all="ignore"):  # see media_search.rank
            best = (self.vectors @ np.stack(frames).T).max(axis=1)
        return {(media_item_id, self.ids[i]): float(best[i]) for i in np.flatnonzero(best >= self.thresholds)}


def load_matcher(session: Session) -> LabelMatcher:
    labels = [label for label in classification_repository.get_labels(session) if label.vector is not None]
    return LabelMatcher(
        [label.id for label in labels],
        np.array([label.threshold for label in labels], dtype=np.float32),
        np.frombuffer(b"".join(label.vector for label in labels), dtype=np.float32).reshape(-1, EMBEDDING_DIM),
    )


def label_items(session: Session, items: Sequence[ItemVectors]) -> set[int]:
    """Label items from their new vectors. Returns the ids whose labels changed. Does not
    commit, so that an item's vectors and labels are saved together."""
    matcher = load_matcher(session)
    readable = [item for item in items if len(item[1])]
    matches: dict[tuple[int, int], float] = {}
    for item in readable:
        matches |= matcher.scores(item)
    return classification_repository.replace_item_labels(session, [item[0] for item in readable], matcher.ids, matches)


def has_unmatched_labels(session: Session) -> bool:
    return session.query(ClassificationLabel.id).filter(ClassificationLabel.vector.is_(None)).first() is not None


def match_new_labels(session: Session, model: SearchModel) -> set[int]:
    """Match every label that hasn't been yet. Returns the ids whose labels changed."""
    waiting = [(label.id, label.phrase) for label in classification_repository.get_labels(session)
               if label.vector is None]
    if not waiting:
        return set()
    media_item_ids, vectors = media_embedding_repository.load_vectors(session, EMBEDDING_DIM)
    session.rollback()
    changed: set[int] = set()
    try:
        for label_id, phrase in waiting:
            vector = model.embed_phrase(clean_phrase(phrase))
            label = session.get(ClassificationLabel, label_id)
            if label is None or label.phrase != phrase or label.vector is not None:
                session.rollback()
                continue  # deleted or edited meanwhile
            label.vector = vector.astype(np.float32).tobytes()
            changed |= classification_repository.replace_label_matches(
                session, label_id, dict(rank(media_item_ids, vectors, vector, label.threshold)))
            session.commit()
    finally:
        model.unload()  # the phrase encoder takes over 1 GB, and photos don't need it
    return changed


def save_label(session: Session, search: MediaSearch, label: ClassificationLabel | None, name: str, phrase: str,
               threshold: float) -> tuple[ClassificationLabel, set[int]]:
    """Create `label` or change it, and match it with the library. Returns it with the ids
    that gained or lost it. Raises ModelUnavailable when the model can't be used."""
    vector = search.embed(phrase)
    if label is None:
        label = ClassificationLabel()
        session.add(label)
    label.name, label.phrase, label.threshold = name, phrase, threshold
    label.vector = vector.astype(np.float32).tobytes()
    session.flush()
    # From here on this transaction holds the write lock, so the worker can't add photos
    # that these scores would miss.
    scores = dict(search.scores(session, phrase, threshold))
    changed = classification_repository.replace_label_matches(session, label.id, scores)
    session.commit()
    return label, changed


def queue_label_matching(session: Session) -> None:
    """Have a worker match labels that were added without a search."""
    automation = automation_repository.get_by_slug(session, AUTOMATION_HANDLER_PREPARE_SEARCH)
    if automation is not None:
        task_queue.enqueue(PREPARE_SEARCH, automation.id, True)

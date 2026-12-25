"""Finds the photos and videos a phrase describes.

`MediaSearch` belongs to the web process. It keeps the phrase encoder and every stored
vector in memory while people are searching, and frees both (over 1 GB) once nobody has
searched for a while.
"""
from __future__ import annotations

import threading
from functools import lru_cache

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib.db.repositories import media_embedding_repository
from yaffo.lib.db.repositories.media_embedding_repository import EmbeddingVersion
from yaffo.lib.search.search_model import EMBEDDING_DIM, MATCH_THRESHOLD, SearchModel
from yaffo.lib.search.tokenizer import clean_phrase

_IDLE_SECONDS = 600
_REMEMBERED_PHRASES = 256
_CHUNK = 8192  # rows widened to float32 at a time


def rank(media_item_ids: np.ndarray, vectors: np.ndarray, phrase: np.ndarray,
         threshold: float) -> list[tuple[int, float]]:
    """(id, score) of the items that score at least `threshold` against `phrase`, best
    first. A video has a row per sampled frame and counts with its best one."""
    # numpy's matmul reports overflows that didn't happen on Apple silicon.
    with np.errstate(all="ignore"):
        scores = np.concatenate([
            vectors[start:start + _CHUNK].astype(np.float32) @ phrase for start in range(0, len(vectors), _CHUNK)
        ]) if len(vectors) else np.empty(0, dtype=np.float32)
    fits = np.flatnonzero(scores >= threshold)
    best_first = fits[np.argsort(-scores[fits], kind="stable")]
    _, first = np.unique(media_item_ids[best_first], return_index=True)
    best_first = best_first[np.sort(first)]
    return list(zip(media_item_ids[best_first].tolist(), scores[best_first].tolist()))


class MediaSearch:
    def __init__(self, model: SearchModel, idle_seconds: float = _IDLE_SECONDS) -> None:
        self.model = model
        self._idle_seconds = idle_seconds
        self._lock = threading.Lock()
        self._embed = lru_cache(maxsize=_REMEMBERED_PHRASES)(model.embed_phrase)
        self._timer: threading.Timer | None = None
        self._forget_vectors()

    def is_installed(self) -> bool:
        return self.model.is_installed()

    def matches(self, session: Session, text: str) -> list[int]:
        """Ids of the items that `text` describes, best first. Raises ModelUnavailable when
        the model can't be used."""
        return [media_item_id for media_item_id, _ in self.scores(session, text, MATCH_THRESHOLD)]

    def embed(self, text: str) -> np.ndarray:
        """The unit vector of what `text` says. Raises ModelUnavailable."""
        with self._lock:
            self._free_when_idle()
            return self._embed(clean_phrase(text))

    def scores(self, session: Session, text: str, threshold: float) -> list[tuple[int, float]]:
        """(id, score) of the items that score at least `threshold`, best first. Raises
        ModelUnavailable."""
        phrase = clean_phrase(text)
        if not phrase:
            return []
        with self._lock:
            self._free_when_idle()
            vector = self._embed(phrase)
            self._refresh(session)
            ids, vectors = self._ids, self._vectors
        return rank(ids, vectors, vector, threshold)

    def _refresh(self, session: Session) -> None:
        """Bring the vectors in line with the database: read only the new rows when rows
        were just added, as they are while a library is being prepared."""
        version = media_embedding_repository.get_version(session)
        if version == self._version:
            return
        ids, vectors = media_embedding_repository.load_vectors(session, EMBEDDING_DIM, after=self._version.last_id)
        if version.rows != self._version.rows + len(ids):
            self._forget_vectors()
            ids, vectors = media_embedding_repository.load_vectors(session, EMBEDDING_DIM)
        self._ids = np.concatenate([self._ids, ids])
        self._vectors = np.concatenate([self._vectors, vectors])
        self._version = version

    def _forget_vectors(self) -> None:
        self._version = EmbeddingVersion(rows=0, last_id=0)
        self._ids = np.empty(0, dtype=np.int64)
        self._vectors = np.empty((0, EMBEDDING_DIM), dtype=np.float16)

    def _free_when_idle(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self._idle_seconds, self._free)
        self._timer.daemon = True
        self._timer.start()

    def _free(self) -> None:
        with self._lock:
            self.model.unload()
            self._forget_vectors()

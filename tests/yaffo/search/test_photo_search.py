"""Phrases to tokens, vectors to ranked photos, and what the web process keeps in memory."""
import json
import time

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.yaffo.fakes import FakeSearchModel
from yaffo.lib.db import db
from yaffo.lib.db.models import MEDIA_STATUS_INDEXED, MediaItem
from yaffo.lib.db.repositories import media_embedding_repository as repo
from yaffo.lib.search.media_search import MediaSearch, rank
from yaffo.lib.search.search_model import EMBEDDING_DIM, MATCH_THRESHOLD
from yaffo.lib.search.tokenizer import TOKEN_COUNT, PhraseTokenizer, clean_phrase

pytestmark = pytest.mark.unit


def vector(**axes: float) -> np.ndarray:
    """A vector with the given values: `vector(x0=0.5)`."""
    out = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    for name, value in axes.items():
        out[int(name[1:])] = value
    return out


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([MediaItem(id=i, full_file_path=f"/{i}.jpg", status=MEDIA_STATUS_INDEXED) for i in range(1, 7)])
        session.commit()
        yield session
    engine.dispose()


def test_phrases_are_cleaned_like_the_training_text():
    assert clean_phrase("  Mom's  BIRTHDAY,\n party! ") == "moms birthday party"
    assert clean_phrase("?!") == ""


def test_tokenizer_merges_in_rank_order_and_falls_back_to_bytes(tmp_path):
    file = tmp_path / "tokenizer.json"
    space = "\u2581"
    vocab = {"a": 10, "b": 11, "c": 12, "bc": 13, "ab": 14, space: 15, f"{space}a": 16, "<0xC3>": 17, "<0xA9>": 18}
    file.write_text(json.dumps({"model": {"vocab": vocab, "merges": [["b", "c"], ["a", "b"], [space, "a"]]}}))
    tokenizer = PhraseTokenizer(file)

    def ids(text):
        row = tokenizer.encode(text)[0]
        assert len(row) == TOKEN_COUNT
        return row[:list(row).index(1)].tolist()

    assert ids("abc") == [10, 13]  # "bc" ranks before "ab"
    assert ids("ab a") == [14, 16]
    assert ids("\u00e9") == [17, 18]
    assert len(ids("c" * 100)) == TOKEN_COUNT - 1


def test_rank_keeps_what_fits_and_counts_a_video_once():
    vectors = np.array([vector(x0=0.2), vector(x0=0.05), vector(x0=0.1), vector(x0=0.4)], dtype=np.float16)
    ranked = rank(np.array([1, 2, 3, 3]), vectors, vector(x0=1), 0.08)
    assert [(item, round(score, 2)) for item, score in ranked] == [(3, 0.4), (1, 0.2)]
    assert rank(np.array([1]), vectors[1:2], vector(x0=1), 0.08) == []
    assert rank(np.empty(0, dtype=np.int64), np.empty((0, EMBEDDING_DIM), np.float16), vector(x0=1), 0.08) == []


def test_search_follows_the_database(session):
    model = FakeSearchModel({"beach": vector(x0=1)})
    search = MediaSearch(model)
    assert search.matches(session, "beach") == []

    repo.save(session, [(1, [vector(x0=0.3)]), (2, [vector(x1=0.3)]), (3, [])])
    session.commit()
    assert search.matches(session, "Beach!") == [1]
    repo.save(session, [(4, [vector(x1=1), vector(x0=0.5)])])  # added
    session.commit()
    assert search.matches(session, "beach") == [4, 1]
    repo.save(session, [(4, [vector(x0=MATCH_THRESHOLD / 2)])])  # replaced
    session.commit()
    assert search.matches(session, "beach") == [1]
    repo.delete_for_items(session, [1])
    session.commit()
    assert search.matches(session, "beach") == []
    assert model.asked == ["beach"]  # the phrase was encoded once


def test_nothing_to_search_for_does_not_load_the_model(session):
    model = FakeSearchModel()
    assert MediaSearch(model).matches(session, "...") == []
    assert model.asked == []


def test_memory_is_freed_when_nobody_searches(session):
    model = FakeSearchModel({"beach": vector(x0=1)})
    repo.save(session, [(1, [vector(x0=0.3)])])
    session.commit()
    search = MediaSearch(model, idle_seconds=0.05)
    assert search.matches(session, "beach") == [1]
    deadline = time.monotonic() + 5
    while not model.unloads and time.monotonic() < deadline:
        time.sleep(0.01)
    assert model.unloads == 1
    assert search.matches(session, "beach") == [1]


def test_saving_skips_items_that_left_the_library(session):
    repo.save(session, [(1, [vector(x0=1)]), (99, [vector(x0=1)])])
    session.commit()
    assert repo.get_version(session).rows == 1


def test_pending_lists_newest_photos_first_and_videos_last(session):
    session.query(MediaItem).filter_by(id=1).update({"media_type": "video", "date_taken": "2025-01-01"})
    session.query(MediaItem).filter_by(id=2).update({"date_taken": "2020-01-01"})
    session.query(MediaItem).filter_by(id=3).update({"date_taken": "2024-01-01"})
    session.query(MediaItem).filter_by(id=4).update({"status": "IMPORTED"})
    repo.save(session, [(5, []), (6, [vector(x0=1)])])  # 5 couldn't be read
    session.commit()

    assert [item.media_item_id for item in repo.get_pending(session, include_videos=True)] == [3, 2, 1]
    assert [item.media_item_id for item in repo.get_pending(session, include_videos=False)] == [3, 2]
    assert repo.count_missing(session) == 3

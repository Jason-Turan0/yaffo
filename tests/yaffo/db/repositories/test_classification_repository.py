"""Which photos get and lose a label, and what the repository reports as changed."""
import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from yaffo.lib.db import db
from yaffo.lib.db.models import MediaItem, MediaLabel
from yaffo.lib.db.repositories import classification_repository as repo
from yaffo.lib.db.repositories import media_embedding_repository

pytestmark = pytest.mark.unit


@pytest.fixture
def session(tmp_path):
    """Items 1 and 2 are ready for search, 3 isn't, and 4 can't be read. Labels 1 and 2."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(MediaItem(id=i, full_file_path=f"/p/{i}.jpg") for i in range(1, 5))
        session.commit()
        repo.create_label(session, "dog", "dog", 0.1)
        repo.create_label(session, "Beach", "beach", 0.1)
        media_embedding_repository.save(session, [(1, [np.ones(3)]), (2, [np.ones(3)] * 2), (4, [])])
        session.commit()
        yield session
    engine.dispose()


def _labels(session):
    return {(row.media_item_id, row.label_id, row.confidence) for row in session.query(MediaLabel)}


def test_a_label_moves_among_ready_items_only(session):
    session.add_all([MediaLabel(media_item_id=i, label_id=1, confidence=0.9) for i in (1, 3, 4)])
    session.add(MediaLabel(media_item_id=1, label_id=2, confidence=0.7))
    assert repo.replace_label_matches(session, 1, {2: 0.5}) == {1, 2}
    assert _labels(session) == {(2, 1, 0.5), (3, 1, 0.9), (4, 1, 0.9), (1, 2, 0.7)}
    assert repo.replace_label_matches(session, 1, {2: 0.6}) == set()  # only the score changed
    assert (2, 1, 0.6) in _labels(session)


def test_items_keep_labels_that_were_not_compared(session):
    session.add_all([MediaLabel(media_item_id=1, label_id=1, confidence=0.9),
                     MediaLabel(media_item_id=1, label_id=2, confidence=0.9)])
    assert repo.replace_item_labels(session, [1, 2, 3], [1], {(2, 1): 0.4, (3, 1): 0.3}) == {1, 2, 3}
    assert _labels(session) == {(1, 2, 0.9), (2, 1, 0.4), (3, 1, 0.3)}
    assert repo.replace_item_labels(session, [2, 3], [1], {(2, 1): 0.4}) == {3}


def test_more_items_than_fit_in_one_statement(session, monkeypatch):
    monkeypatch.setattr(repo, "_CHUNK", 1)
    repo.replace_item_labels(session, [1, 2], [1, 2], {(1, 1): 0.4, (2, 2): 0.4})
    assert repo.replace_item_labels(session, [1, 2], [1, 2], {}) == {1, 2}
    assert _labels(session) == set()


def test_labels_are_found_by_name_whatever_the_case_and_deleted_with_their_photos(session):
    assert [label.name for label in repo.get_labels(session)] == ["Beach", "dog"]
    beach = repo.get_label_by_name(session, "bEACH")
    session.add_all([MediaLabel(media_item_id=1, label_id=beach.id), MediaLabel(media_item_id=1, label_id=1)])
    session.commit()
    assert repo.count_media_by_label(session) == {1: 1, beach.id: 1}
    repo.delete_label(session, beach.id)
    assert repo.get_label_by_name(session, "beach") is None
    assert repo.count_media_by_label(session) == {1: 1}

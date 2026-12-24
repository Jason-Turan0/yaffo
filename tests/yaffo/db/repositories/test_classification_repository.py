"""Repository tests for classification labels — focused on bulk_replace_media_labels,
which the classify-labels job uses to flush a whole batch of assignments in one
short, idempotent transaction (delete the photos' prior labels, then bulk insert)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from yaffo.lib.db import db
from yaffo.lib.db.models import ClassificationLabel, MediaItem, MediaLabel
from yaffo.lib.db.repositories import classification_repository as repo

pytestmark = pytest.mark.unit


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    with Session(engine) as sess:
        yield sess
    engine.dispose()


@pytest.fixture
def seeded(session):
    """Two photos and two labels; returns (media_item_ids, label_ids)."""
    media_items = [MediaItem(full_file_path=f"/p/{i}.jpg") for i in range(2)]
    labels = [ClassificationLabel(name=n) for n in ("dog", "beach")]
    session.add_all(media_items + labels)
    session.commit()
    return [p.id for p in media_items], [label.id for label in labels]


def _labels_for(session, media_item_id):
    rows = session.query(MediaLabel).filter_by(media_item_id=media_item_id).all()
    return {(r.label_id, r.confidence) for r in rows}


def test_bulk_insert_assigns_each_photo(session, seeded):
    (p0, p1), (dog, beach) = seeded
    repo.bulk_replace_media_labels(session, [
        repo.MediaLabelAssignment(p0, [(dog, 0.9), (beach, 0.4)]),
        repo.MediaLabelAssignment(p1, [(beach, 0.8)]),
    ])
    assert _labels_for(session, p0) == {(dog, 0.9), (beach, 0.4)}
    assert _labels_for(session, p1) == {(beach, 0.8)}


def test_bulk_replace_wipes_prior_labels(session, seeded):
    (p0, _), (dog, beach) = seeded
    repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [(dog, 0.9)])])
    # Re-running with a different set replaces, not appends.
    repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [(beach, 0.5)])])
    assert _labels_for(session, p0) == {(beach, 0.5)}


def test_bulk_replace_skips_unchanged_labels(session, seeded):
    (p0, _), (dog, _) = seeded
    assert repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [(dog, 0.9)])]) == [p0]

    assert repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [(dog, 0.9)])]) == []
    assert _labels_for(session, p0) == {(dog, 0.9)}


def test_empty_assignments_clears_photo(session, seeded):
    (p0, _), (dog, _) = seeded
    repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [(dog, 0.9)])])
    repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [])])  # still listed -> stale labels cleared
    assert _labels_for(session, p0) == set()


def test_empty_results_is_noop(session, seeded):
    (p0, _), (dog, _) = seeded
    repo.bulk_replace_media_labels(session, [repo.MediaLabelAssignment(p0, [(dog, 0.9)])])
    repo.bulk_replace_media_labels(session, [])  # untouched photos keep their labels
    assert _labels_for(session, p0) == {(dog, 0.9)}

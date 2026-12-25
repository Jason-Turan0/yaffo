import importlib
import sqlite3

import pytest

from yaffo.lib.search.labels import LABEL_THRESHOLD

pytestmark = pytest.mark.unit

INIT = importlib.import_module("yaffo.scripts.db.migrations.000_MIGRATION_20260620_INIT")
MIGRATION = importlib.import_module("yaffo.scripts.db.migrations.024_MIGRATION_20261225_labels_as_searches")


@pytest.fixture
def conn():
    """The tables as they are when 024 runs, as far as it cares."""
    conn = sqlite3.connect(":memory:")
    INIT.migrate(conn)
    conn.execute("ALTER TABLE photos RENAME TO media_items")
    conn.execute("ALTER TABLE photo_labels RENAME TO media_labels")
    conn.execute("ALTER TABLE media_labels RENAME COLUMN photo_id TO media_item_id")
    return conn


def _labels(conn):
    return conn.execute("SELECT name, phrase, threshold, vector FROM classification_labels ORDER BY name").fetchall()


def _id(conn, name):
    return conn.execute("SELECT id FROM classification_labels WHERE name = ?", (name,)).fetchone()[0]


def test_a_new_library_gets_the_starter_labels_and_no_old_automation(conn):
    for _ in range(2):
        MIGRATION.migrate(conn)
    assert _labels(conn) == [(name, name, MIGRATION.THRESHOLD, None) for name in MIGRATION.STARTER_LABELS]
    assert MIGRATION.THRESHOLD == LABEL_THRESHOLD
    assert conn.execute("SELECT count(*) FROM automations WHERE slug = 'classify_labels'").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM automation_triggers WHERE automation_id NOT IN "
                        "(SELECT id FROM automations)").fetchone() == (0,)
    assert conn.execute("SELECT * FROM application_settings WHERE name LIKE 'labels%'").fetchall() == []


def test_keeps_labels_in_use_with_their_photos_and_the_run_history(conn):
    conn.execute("INSERT INTO media_items (id, full_file_path) VALUES (7, '/7.jpg')")
    conn.executemany("INSERT INTO classification_labels (name, prompt, enabled) VALUES (?, ?, ?)",
                     [("Video games", "a screenshot of a game", 0), ("Unused", None, 1), ("Lego", " ", 1)])
    dog, games, lego = _id(conn, "dog"), _id(conn, "Video games"), _id(conn, "Lego")
    conn.executemany("INSERT INTO media_labels (media_item_id, label_id, confidence) VALUES (7, ?, 0.3)",
                     [(dog,), (games,), (lego,)])
    conn.execute("INSERT INTO automations (slug, name, is_system, published_code) "
                 "VALUES ('cats', 'Cats', 0, 'if \"Cat\" in labels:')")
    [old] = conn.execute("SELECT id FROM automations WHERE slug = 'classify_labels'").fetchone()
    conn.execute("INSERT INTO jobs (id, name, status, automation_id) VALUES ('j', 'classify_labels', 'COMPLETED', ?)",
                 (old,))
    MIGRATION.migrate(conn)
    assert [row[:2] for row in _labels(conn)] == [
        ("Lego", "Lego"), ("Video games", "a screenshot of a game"), ("cat", "cat"), ("dog", "dog")]
    assert _id(conn, "dog") == dog
    assert conn.execute("SELECT count(*) FROM media_labels").fetchone() == (3,)
    assert conn.execute("SELECT id, automation_id FROM jobs").fetchall() == [("j", None)]
    assert conn.execute("SELECT type, value FROM application_settings WHERE name = 'labels_converted_through_id'"
                        ).fetchall() == [("int", "7")]


def test_a_library_that_turned_labeling_off_stays_without(conn):
    conn.execute("UPDATE automations SET enabled = 0 WHERE slug = 'classify_labels'")
    MIGRATION.migrate(conn)
    assert _labels(conn) == []

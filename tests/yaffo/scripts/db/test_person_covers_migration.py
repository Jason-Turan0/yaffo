import importlib
import sqlite3

import pytest

pytestmark = pytest.mark.unit


def test_migration_adds_the_cover_columns_once():
    migration = importlib.import_module("yaffo.scripts.db.migrations.025_MIGRATION_20261225_person_covers")
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT)")
    connection.execute("INSERT INTO people (name) VALUES ('Existing person')")

    migration.migrate(connection)
    migration.migrate(connection)

    row = connection.execute("SELECT cover_face_id, cover_is_chosen, cover_signature FROM people").fetchone()
    assert row == (None, 0, None)

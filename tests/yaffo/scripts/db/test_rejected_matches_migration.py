import importlib
import sqlite3

import pytest

pytestmark = pytest.mark.unit


def test_migration_adds_the_table_once():
    migration = importlib.import_module("yaffo.scripts.db.migrations.026_MIGRATION_20261225_rejected_matches")
    connection = sqlite3.connect(":memory:")

    migration.migrate(connection)
    connection.execute("INSERT INTO rejected_matches VALUES (1, 2)")
    migration.migrate(connection)

    assert connection.execute("SELECT * FROM rejected_matches").fetchall() == [(1, 2)]

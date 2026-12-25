import importlib
import sqlite3

import pytest

from yaffo.lib.db.models import AUTOMATION_HANDLER_PREPARE_SEARCH, SYSTEM_AUTOMATION_TEXT

pytestmark = pytest.mark.unit


def test_adds_the_table_and_an_enabled_automation_once():
    conn = sqlite3.connect(":memory:")
    importlib.import_module("yaffo.scripts.db.migrations.000_MIGRATION_20260620_INIT").migrate(conn)
    migration = importlib.import_module("yaffo.scripts.db.migrations.023_MIGRATION_20261225_media_embeddings")
    for _ in range(2):
        migration.migrate(conn)
    [(automation_id, name, description, enabled)] = conn.execute(
        "SELECT id, name, description, enabled FROM automations WHERE slug = 'prepare_search'").fetchall()
    assert (name, description) == tuple(map(str, SYSTEM_AUTOMATION_TEXT[AUTOMATION_HANDLER_PREPARE_SEARCH]))
    assert enabled == 1
    assert conn.execute("SELECT trigger_type, event_type, cron FROM automation_triggers WHERE automation_id = ? "
                        "ORDER BY id", (automation_id,)).fetchall() == [
        ("event", "media_indexed", None), ("schedule", None, "20 * * * *")]
    assert conn.execute("SELECT count(*) FROM media_embeddings").fetchone() == (0,)

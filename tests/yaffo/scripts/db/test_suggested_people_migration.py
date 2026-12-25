import importlib
import sqlite3

import pytest

from yaffo.lib.db.models import AUTOMATION_HANDLER_SUGGEST_PEOPLE, SYSTEM_AUTOMATION_TEXT

pytestmark = pytest.mark.unit


def test_adds_tables_and_an_enabled_automation_once():
    conn = sqlite3.connect(":memory:")
    init = importlib.import_module("yaffo.scripts.db.migrations.000_MIGRATION_20260620_INIT")
    init.migrate(conn)
    # 002 renames the event the trigger subscribes to; the names here are the current ones.
    migration = importlib.import_module("yaffo.scripts.db.migrations.022_MIGRATION_20261224_suggested_people")
    for _ in range(2):
        migration.migrate(conn)
    [(automation_id, name, description, enabled, config)] = conn.execute(
        "SELECT id, name, description, enabled, config FROM automations WHERE slug = 'suggest_people'").fetchall()
    assert (name, description) == tuple(map(str, SYSTEM_AUTOMATION_TEXT[AUTOMATION_HANDLER_SUGGEST_PEOPLE]))
    assert (enabled, config) == (1, '{"min_days": 5}')
    assert conn.execute("SELECT trigger_type, event_type, cron FROM automation_triggers WHERE automation_id = ? "
                        "ORDER BY id", (automation_id,)).fetchall() == [
        ("event", "media_indexed", None), ("schedule", None, "30 4 * * *")]
    assert conn.execute("SELECT count(*) FROM suggested_people").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM suggested_people_faces").fetchone() == (0,)

"""Suggested people: unknown faces that keep turning up, for the user to name.

Adds `suggested_people` and `suggested_people_faces`, and seeds the built-in
suggest_people automation, enabled, with its two triggers: after photos are indexed, and
once a day.

Mirrored in yaffo/lib/db/models.py; 000 also creates the tables. Idempotent.

The runner manages the transaction and records this migration; do not open a
connection or commit here.
"""
import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS suggested_people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT NOT NULL DEFAULT 'OPEN',
            embedding BLOB NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS suggested_people_faces (
            face_id INTEGER PRIMARY KEY REFERENCES faces(id) ON DELETE CASCADE,
            suggestion_id INTEGER NOT NULL REFERENCES suggested_people(id) ON DELETE CASCADE
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_suggested_people_faces_suggestion_id "
        "ON suggested_people_faces(suggestion_id)"
    )
    conn.execute("""
        INSERT OR IGNORE INTO automations (slug, name, description, is_system, enabled, handler, status, config)
        VALUES ('suggest_people', 'Suggest people',
                'After photos are indexed, find unknown faces that keep turning up and suggest them on the People page for you to name.',
                1, 1, 'suggest_people', 'READY', '{"min_days": 5}')
    """)
    for trigger_type, cron, event_type in (("event", None, "media_indexed"), ("schedule", "30 4 * * *", None)):
        conn.execute("""
            INSERT INTO automation_triggers (automation_id, trigger_type, enabled, cron, event_type)
            SELECT a.id, ?, 1, ?, ? FROM automations a
            WHERE a.slug = 'suggest_people' AND NOT EXISTS (
                SELECT 1 FROM automation_triggers t WHERE t.automation_id = a.id AND t.trigger_type = ?
            )
        """, (trigger_type, cron, event_type, trigger_type))

"""Search by description: what the search model computed for each photo and video frame.

Adds `media_embeddings`, and seeds the built-in prepare_search automation, enabled, with
its two triggers: after photos are indexed, and every hour, which covers the library that
was there before and files that were unavailable.

Mirrored in yaffo/lib/db/models.py; 000 also creates the table. Idempotent.

The runner manages the transaction and records this migration; do not open a
connection or commit here.
"""
import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS media_embeddings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            media_item_id INTEGER NOT NULL REFERENCES media_items(id) ON DELETE CASCADE,
            frame INTEGER NOT NULL DEFAULT 0,
            vector BLOB,
            UNIQUE (media_item_id, frame)
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO automations (slug, name, description, is_system, enabled, handler, status)
        VALUES ('prepare_search', 'Prepare photo search',
                'Look at each photo and video once, so you can find it by describing what it shows, and give it the labels that fit.',
                1, 1, 'prepare_search', 'READY')
    """)
    for trigger_type, cron, event_type in (("event", None, "media_indexed"), ("schedule", "20 * * * *", None)):
        conn.execute("""
            INSERT INTO automation_triggers (automation_id, trigger_type, enabled, cron, event_type)
            SELECT a.id, ?, 1, ?, ? FROM automations a
            WHERE a.slug = 'prepare_search' AND NOT EXISTS (
                SELECT 1 FROM automation_triggers t WHERE t.automation_id = a.id AND t.trigger_type = ?
            )
        """, (trigger_type, cron, event_type, trigger_type))

"""The face on each person's card: `people.cover_face_id`, whether the user chose it, and
which faces it was picked from.

Mirrored in yaffo/lib/db/models.py and 000_INIT. Idempotent.

The runner manages the transaction and records this migration; do not open a
connection or commit here.
"""
import sqlite3

_COLUMNS = {
    "cover_face_id": "INTEGER",
    "cover_is_chosen": "BOOLEAN NOT NULL DEFAULT 0",
    "cover_signature": "TEXT",
}


def migrate(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(people)")}
    for name, definition in _COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE people ADD COLUMN {name} {definition}")

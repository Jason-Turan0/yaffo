"""Labels become saved searches: a name, a phrase and a cutoff, matched with the vectors that
photo search already stores (023). The classify_labels automation and its settings go.

Labels with photos, or named in an automation, are kept; the unused rest of the 64 that
000 seeds goes. A built-in label's phrase is its name, which the search model matches better
than the old prompts; a label the user wrote a prompt for keeps that. Photos keep their
present labels until prepare_search gets to them, and nothing is announced for the change
(labels_converted_through_id, see yaffo/lib/search/labels.py).

A library that is left without labels gets the starter set, unless labeling was turned off.

Mirrored in yaffo/lib/db/models.py. Idempotent.

The runner manages the transaction and records this migration; do not open a
connection or commit here.
"""
import sqlite3

STARTER_LABELS = (
    "beach", "birthday party", "cat", "christmas", "concert", "document", "dog", "fireworks",
    "flowers", "food", "halloween", "mountains", "snow", "sunset", "wedding",
)
# yaffo.lib.search.labels.LABEL_THRESHOLD when this was written.
THRESHOLD = 0.093


def migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(classification_labels)")}
    if "phrase" in columns:
        return
    automation = conn.execute("SELECT id, enabled FROM automations WHERE slug = 'classify_labels'").fetchone()

    code = "\n".join(
        text.casefold() for row in conn.execute(
            "SELECT coalesce(published_code, ''), coalesce(working_code, ''), coalesce(config, '') "
            "FROM automations WHERE is_system = 0")
        for text in row)
    with_photos = {row[0] for row in conn.execute("SELECT DISTINCT label_id FROM media_labels")}
    labels = conn.execute("SELECT id, name, prompt, is_default, created_at FROM classification_labels").fetchall()
    kept = [
        (label_id, name, name if is_default else (prompt or "").strip() or name, THRESHOLD, created_at)
        for label_id, name, prompt, is_default, created_at in labels
        if label_id in with_photos or f"'{name.casefold()}'" in code or f'"{name.casefold()}"' in code
    ]

    conn.execute("DROP TABLE classification_labels")
    conn.execute("""
        CREATE TABLE classification_labels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            phrase TEXT NOT NULL,
            threshold REAL NOT NULL,
            vector BLOB,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.executemany(
        "INSERT INTO classification_labels (id, name, phrase, threshold, created_at) VALUES (?, ?, ?, ?, ?)", kept)
    if labels and not kept and automation is not None and automation[1]:
        conn.executemany("INSERT INTO classification_labels (name, phrase, threshold) VALUES (?, ?, ?)",
                         [(name, name, THRESHOLD) for name in STARTER_LABELS])

    last_id = conn.execute("SELECT max(id) FROM media_items").fetchone()[0]
    if last_id:
        conn.execute("INSERT INTO application_settings (name, type, value) VALUES (?, 'int', ?)",
                     ("labels_converted_through_id", str(last_id)))

    if automation is not None:
        conn.execute("UPDATE jobs SET automation_id = NULL WHERE automation_id = ?", (automation[0],))
        conn.execute("DELETE FROM automation_triggers WHERE automation_id = ?", (automation[0],))
        conn.execute("DELETE FROM automations WHERE id = ?", (automation[0],))

"""Database migration runner.

Migrations are numbered Python modules under `migrations/`, each exposing
`migrate(conn)` and written in the raw-sqlite3 style of the INIT migration. They
run in numeric order; the ones already recorded in the `schema_migrations` table
are skipped, so every migration applies exactly once. Each runs in its own
transaction (committed only if it succeeds). Before applying anything, the current
database is copied to a timestamped backup.

    from yaffo.scripts.db.migrate import run_migrations
    run_migrations(DATA_DIR)

To add a migration: drop `N_MIGRATION_<yyyymmdd>_<name>.py` into `migrations/`
with the next number and a `def migrate(conn): ...`. Do not commit inside it.
"""
from __future__ import annotations

import importlib.util
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from yaffo.lib.common import DATA_DIR
from yaffo.lib.data_dir import DataDir
from yaffo.lib.db.migration_files import discover_migrations, migration_number
from yaffo.lib.logging_config import WEB_LOG_FILE, configure_logging, get_logger

logger = get_logger(__name__)


def _load_migration(path: Path):
    spec = importlib.util.spec_from_file_location(f"_yaffo_migration_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _applied_numbers(conn: sqlite3.Connection) -> set[int]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "  name TEXT PRIMARY KEY,"
        "  applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.commit()
    applied = set()
    for name, in conn.execute("SELECT name FROM schema_migrations"):
        number = migration_number(name)
        if number is not None:
            applied.add(number)
    return applied


def _backup(data_dir: DataDir) -> Path:
    database = data_dir.database
    data_dir.backups.mkdir(parents=True, exist_ok=True)
    dest = data_dir.backups / f"{database.stem}-{datetime.now():%Y%m%d_%H%M%S}{database.suffix}"
    shutil.copy2(database, dest)
    logger.info(f"backed up database to {dest}")
    return dest


def run_migrations(data_dir: DataDir) -> None:
    database = data_dir.database
    data_dir.root.mkdir(parents=True, exist_ok=True)
    db_existed = database.exists()  # connecting below would create it

    # autocommit=False (PEP 249 semantics) so each migration — DDL included — runs
    # inside one transaction we commit on success or roll back on failure.
    conn = sqlite3.connect(database, autocommit=False)
    try:
        applied_numbers = _applied_numbers(conn)
        pending = [(number, path) for number, path in discover_migrations() if number not in applied_numbers]
        if not pending:
            logger.info("database schema up to date")
            return

        # snapshot before mutating an existing database; surfaced on failure so a
        # manual restore is a single copy. The failed migration is rolled back, so
        # the live DB stays consistent — the backup is a belt-and-suspenders.
        backup = _backup(data_dir) if db_existed else None
        for number, path in pending:
            try:
                _load_migration(path).migrate(conn)
                conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (path.stem,))
                conn.commit()
                logger.info(f"applied migration {path.stem}")
            except Exception:
                conn.rollback()
                logger.exception(f"migration {path.stem} failed; rolled back")
                if backup is not None:
                    logger.error(f"to restore the pre-migration database: cp '{backup}' '{database}'")
                raise
    finally:
        conn.close()


if __name__ == "__main__":
    configure_logging(WEB_LOG_FILE)
    run_migrations(DATA_DIR)

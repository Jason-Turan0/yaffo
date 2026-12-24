"""The database migrations shipped with this build. `yaffo.scripts.db.migrate` runs them."""
from __future__ import annotations

import re
from pathlib import Path

from yaffo.lib.common import BUNDLE_ROOT

# Migrations are loaded by file path, not imported: their names start with a digit, and the
# packaged app ships them as data at this same path (see yaffo.spec).
MIGRATIONS_DIR = BUNDLE_ROOT / "yaffo" / "scripts" / "db" / "migrations"
_NAME_RE = re.compile(r"^(\d+)_.*\.py$")


def discover_migrations() -> list[tuple[int, Path]]:
    """All migrations as (number, path), ordered by their numeric prefix."""
    found = []
    for path in MIGRATIONS_DIR.glob("*.py"):
        match = _NAME_RE.match(path.name)
        if match:
            found.append((int(match.group(1)), path))
    found.sort(key=lambda item: item[0])
    return found


def bundled_migrations() -> list[tuple[int, str]]:
    """(number, name) of every migration shipped with this build, in order."""
    return [(number, path.stem) for number, path in discover_migrations()]


def migration_number(name: str) -> int | None:
    match = _NAME_RE.match(f"{name}.py")
    return int(match.group(1)) if match else None

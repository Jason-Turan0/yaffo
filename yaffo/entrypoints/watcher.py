"""Entry point of the file watcher process."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from yaffo.background_tasks import watcher
from yaffo.bootstrap import create_session_factory
from yaffo.common import DB_PATH
from yaffo.logging_config import get_logger

logger = get_logger(__name__, "watcher")


@dataclass(frozen=True)
class WatcherDeps:
    session_factory: sessionmaker[Session]


def build(db_path: Path) -> WatcherDeps:
    return WatcherDeps(session_factory=create_session_factory(db_path, logger))


def main() -> None:
    deps = build(DB_PATH)
    watcher.run(deps.session_factory)

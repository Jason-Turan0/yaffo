"""Entry point of the file watcher process."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from yaffo.bootstrap import create_session_factory
from yaffo.lib.common import DB_PATH
from yaffo.lib.logging_config import WATCHER_LOG_FILE, configure_logging, get_logger
from yaffo.tasks import watcher

logger = get_logger(__name__)


@dataclass(frozen=True)
class WatcherDeps:
    session_factory: sessionmaker[Session]


def build(db_path: Path) -> WatcherDeps:
    return WatcherDeps(session_factory=create_session_factory(db_path, logger))


def main() -> None:
    configure_logging(WATCHER_LOG_FILE)
    deps = build(DB_PATH)
    watcher.run(deps.session_factory)

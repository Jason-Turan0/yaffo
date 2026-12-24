"""Entry point of the task queue host.

Nothing here may import the task modules, directly or indirectly: the host has to survive
the crashes they cause.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from yaffo.tasks.periodic import PERIODIC_TASKS
from yaffo.tasks.task_failures import record_task_failure
from yaffo.bootstrap import create_session_factory
from yaffo.lib.common import DATA_DIR
from yaffo.lib.config import get_int as get_config_int
from yaffo.entrypoints import task_worker
from yaffo.lib.logging_config import BACKGROUND_TASKS_LOG_FILE, configure_logging, get_logger
from yaffo.taskq.host import Host, default_workers

logger = get_logger(__name__)


@dataclass(frozen=True)
class TaskHostDeps:
    session_factory: sessionmaker[Session]
    worker_entry: Callable[..., None]


def build(db_path: Path) -> TaskHostDeps:
    return TaskHostDeps(
        session_factory=create_session_factory(db_path, logger),
        worker_entry=task_worker.main,
    )


def _parse_args() -> argparse.Namespace:
    # Defaults from config.toml ([tasks] workers / recycle); a CLI flag still wins
    # over the config value, which wins over the built-in fallback.
    parser = argparse.ArgumentParser(description="Run the yaffo task queue host")
    parser.add_argument(
        "-w", "--workers", type=int,
        default=get_config_int("tasks", "workers", default_workers()),
    )
    parser.add_argument(
        "-r", "--recycle", type=int,
        default=get_config_int("tasks", "recycle", 100),
        help="recycle each worker after this many tasks (caps native memory)",
    )
    return parser.parse_args()


def main() -> None:
    configure_logging(BACKGROUND_TASKS_LOG_FILE)
    args = _parse_args()
    deps = build(DATA_DIR.database)
    Host(
        filename=str(DATA_DIR.queue_database),
        periodic=PERIODIC_TASKS,
        num_workers=args.workers,
        max_tasks_per_worker=args.recycle,
        worker_entry=deps.worker_entry,
        on_task_failed=partial(record_task_failure, deps.session_factory),
    ).start()

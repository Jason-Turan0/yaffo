"""Entry point of a task worker, the child process that runs tasks.

The host starts it with multiprocessing's `spawn`, which pickles the target by name, so
`main` has to stay a module-level function. The task modules load inside `worker_main`,
never when this module is imported: the host imports it too, to pass `main` on.
"""
from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from yaffo.bootstrap import create_session_factory
from yaffo.lib.common import DB_PATH
from yaffo.lib.logging_config import get_logger
from yaffo.taskq.worker import worker_main

logger = get_logger(__name__, "background_tasks")


@dataclass(frozen=True)
class TaskWorkerDeps:
    session_factory: sessionmaker[Session]


def build(db_path: Path) -> TaskWorkerDeps:
    return TaskWorkerDeps(session_factory=create_session_factory(db_path, logger))


def main(
    inbox: "mp.Queue",
    outbox: "mp.Queue",
    worker_id: int,
    max_tasks: int,
    bootstrap: str,
    queue_ref: str,
) -> None:
    deps = build(DB_PATH)
    worker_main(
        inbox, outbox, worker_id, max_tasks, bootstrap, queue_ref,
        session_factory=deps.session_factory,
    )

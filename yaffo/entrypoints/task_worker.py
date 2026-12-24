"""Entry point of a task worker, the child process that runs tasks.

The host starts it with multiprocessing's `spawn`, which pickles the target by name, so
`main` has to stay a module-level function. The task modules load inside `worker_main`,
never when this module is imported: the host imports it too, to pass `main` on.
"""
from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session, sessionmaker

from yaffo.bootstrap import create_session_factory
from yaffo.lib.common import ASSET_DIR, DB_PATH, FFMPEG_DIR, MODEL_CACHE_DIR
from yaffo.lib.logging_config import get_logger
from yaffo.taskq.worker import worker_main

if TYPE_CHECKING:
    from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__, "background_tasks")


@dataclass(frozen=True)
class TaskWorkerDeps:
    session_factory: sessionmaker[Session]
    services: WorkerServices


def build(db_path: Path, models_dir: Path, asset_dir: Path, ffmpeg_dir: Path) -> TaskWorkerDeps:
    # Imported here on purpose: the host imports this module too, and has no use for the
    # models or the tools.
    from yaffo.lib.faces.face_analysis import FaceDetector  # noqa: PLC0415
    from yaffo.lib.labeling.image_classifier import LabelModel  # noqa: PLC0415
    from yaffo.lib.media.exiftool import ExifTool  # noqa: PLC0415
    from yaffo.lib.media.ffmpeg import Ffmpeg  # noqa: PLC0415
    from yaffo.tasks.services import WorkerServices  # noqa: PLC0415

    return TaskWorkerDeps(
        session_factory=create_session_factory(db_path, logger),
        services=WorkerServices(
            faces=FaceDetector(models_dir),
            labels=LabelModel(models_dir),
            exiftool=ExifTool(asset_dir),
            ffmpeg=Ffmpeg(ffmpeg_dir),
        ),
    )


def main(
    inbox: "mp.Queue",
    outbox: "mp.Queue",
    worker_id: int,
    max_tasks: int,
    bootstrap: str,
    queue_ref: str,
) -> None:
    deps = build(DB_PATH, MODEL_CACHE_DIR, ASSET_DIR, FFMPEG_DIR)
    worker_main(
        inbox, outbox, worker_id, max_tasks, bootstrap, queue_ref,
        session_factory=deps.session_factory, services=deps.services,
    )

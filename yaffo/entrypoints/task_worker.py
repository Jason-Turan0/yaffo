"""Entry point of a task worker, the child process that runs tasks.

The host starts it with multiprocessing's `spawn`, which pickles the target by name, so
`main` has to stay a module-level function. The task modules load inside `worker_main`,
never when this module is imported: the host imports it too, to pass `main` on.
"""
from __future__ import annotations

import multiprocessing as mp
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session, sessionmaker

from yaffo.bootstrap import create_session_factory
from yaffo.lib.common import ASSET_DIR, DB_PATH, FFMPEG_DIR, MODEL_CACHE_DIR, ROOT_DIR
from yaffo.lib.config import get_int as get_config_int
from yaffo.lib.logging_config import BACKGROUND_TASKS_LOG_FILE, configure_logging, get_logger
from yaffo.taskq.worker import worker_main

if TYPE_CHECKING:
    from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__)


@dataclass(frozen=True)
class TaskWorkerDeps:
    session_factory: sessionmaker[Session]
    services: WorkerServices


def build(db_path: Path, models_dir: Path, asset_dir: Path, ffmpeg_dir: Path,
          model_log_dir: Path, data_dir: Path) -> TaskWorkerDeps:
    # Imported here on purpose: the host imports this module too, and has no use for the
    # models, the tools or the AI clients.
    from yaffo.lib.faces.face_analysis import FaceDetector  # noqa: PLC0415
    from yaffo.lib.labeling.image_classifier import LabelModel  # noqa: PLC0415
    from yaffo.lib.media.exiftool import ExifTool  # noqa: PLC0415
    from yaffo.lib.media.ffmpeg import Ffmpeg  # noqa: PLC0415
    from yaffo.lib.secrets import secret_store  # noqa: PLC0415
    from yaffo.lib.site_agents.api_keys import ApiKeys  # noqa: PLC0415
    from yaffo.lib.site_agents.model_clients import AgentLimits, ModelClients  # noqa: PLC0415
    from yaffo.lib.sync.peer_client import http_transport  # noqa: PLC0415
    from yaffo.lib.trash import move_to_trash  # noqa: PLC0415
    from yaffo.tasks.services import WorkerServices  # noqa: PLC0415

    secrets = secret_store(os.environ)
    return TaskWorkerDeps(
        session_factory=create_session_factory(db_path, logger),
        services=WorkerServices(
            faces=FaceDetector(models_dir),
            labels=LabelModel(models_dir),
            exiftool=ExifTool(asset_dir),
            ffmpeg=Ffmpeg(ffmpeg_dir),
            model_clients=ModelClients(
                AgentLimits(
                    max_iterations=get_config_int("ai", "max_iterations", AgentLimits.max_iterations),
                    # Thinking shares this budget, so a tiny value would cut off every answer.
                    max_output_tokens=get_config_int(
                        "ai", "max_output_tokens", AgentLimits.max_output_tokens, minimum=1024),
                ),
                model_log_dir,
            ),
            api_keys=ApiKeys(secrets, os.environ),
            secrets=secrets,
            peer_transport=http_transport(data_dir),
            trash=move_to_trash,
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
    configure_logging(BACKGROUND_TASKS_LOG_FILE)
    deps = build(DB_PATH, MODEL_CACHE_DIR, ASSET_DIR, FFMPEG_DIR, ROOT_DIR / "model_logs", ROOT_DIR)
    worker_main(
        inbox, outbox, worker_id, max_tasks, bootstrap, queue_ref,
        session_factory=deps.session_factory, services=deps.services,
    )

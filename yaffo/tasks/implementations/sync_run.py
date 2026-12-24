"""Run a sync automation in a worker, recorded as a Job (the run history).

Enqueued by invoke_automation for automations with a `sync` column, under a lock
named for the automation, so one sync never runs twice at once (an overlapping run
is skipped; whatever it would have done is picked up by the run in progress or the
next one). The Job's id is the queue task id, so a crash retry records on the same
Job. The engine returns codes; the Job stores them and the run history translates
them (job_codes.py).
"""
from sqlalchemy.orm import Session

from yaffo.lib.db.models import Automation, Job, MediaItem, JOB_STATUS_COMPLETED, JOB_STATUS_FAILED
from yaffo.lib.db.repositories.job_repository import (
    is_job_cancelled, open_run_job, refresh_estimated_completion,
)
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.secrets import SecretStore
from yaffo.lib.sync.engine import run_sync
from yaffo.lib.sync.peer_client import Transport
from yaffo.lib.sync.run_common import RunContext
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import SYNC_RUN
from yaffo.lib.trash import Trash
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices
from yaffo.lib.indexing.index_jobs import enqueue_index_jobs, reindex_media_items
from yaffo.lib.clock import utcnow
from yaffo.lib import job_codes as codes

logger = get_logger(__name__)


def _index_files(session: Session, paths: list[str], automation_id: int) -> None:
    enqueue_index_jobs(session, paths, automation_id=automation_id)


def _reindex_items(session: Session, media_item_ids: list[int]) -> None:
    items = session.query(MediaItem).filter(MediaItem.id.in_(media_item_ids)).all()
    if items:
        reindex_media_items(session, items)


def _write_progress(session: Session, job_id: str, done: int, total: int) -> None:
    """Show a long run's progress on its Job. Called between batches, after the engine
    has committed the batch, so this commit carries only the counts."""
    session.query(Job).filter_by(id=job_id).update({"task_count": total, "completed_count": done})
    refresh_estimated_completion(session, job_id)
    session.commit()


def run_and_record_sync(
    session: Session, automation: Automation, job_id: str, exiftool: ExifTool, secrets: SecretStore,
    peer_transport: Transport, trash: Trash,
) -> Job | None:
    job = open_run_job(session, job_id, name=automation.slug, automation_id=automation.id,
                       message=automation.name)
    if job is None:
        logger.info(f"sync '{automation.slug}' run {job_id} already ended; not running it again")
        return None
    run = RunContext(exiftool=exiftool, secrets=secrets, peer_transport=peer_transport, trash=trash, job_id=job.id,
                     index_files=_index_files, reindex_items=_reindex_items,
                     should_cancel=lambda: is_job_cancelled(session, job.id),
                     on_progress=lambda done, total: _write_progress(session, job.id, done, total))
    try:
        result = run_sync(session, automation.id, run)
    except Exception as e:
        session.rollback()
        logger.error(f"sync '{automation.slug}' run {job.id} failed: {e}", exc_info=True)
        job = session.get(Job, job.id)
        if not is_job_cancelled(session, job.id):
            job.status = JOB_STATUS_FAILED
        job.error = str(e)
        job.job_data = codes.with_problem(job.job_data, codes.PROBLEM_TASK_ERROR)
        job.completed_at = utcnow()
        session.commit()
        return job
    job = session.get(Job, job.id)
    if not is_job_cancelled(session, job.id):
        job.status = JOB_STATUS_FAILED if result.failed_run else JOB_STATUS_COMPLETED
    job.job_data = result.job_data()
    job.error = result.error
    done = sum(v for k, v in result.params.items()
               if k not in ("unchanged", "folder") and isinstance(v, int) and not isinstance(v, bool))
    job.task_count = job.completed_count = done
    job.error_count = result.params.get("failed", 0) + result.params.get("unsupported", 0)
    job.completed_at = utcnow()
    session.commit()
    return job


@task_queue.implements(SYNC_RUN)
def sync_run_task(automation_id: int, *, task: TaskContext[WorkerServices]) -> None:
    with task.session_factory() as session:
        automation = session.get(Automation, automation_id)
        if automation is None or automation.sync is None:
            logger.warning(f"sync_run_task: sync automation {automation_id} not found")
            return
        run_and_record_sync(session, automation, task.id, task.services.exiftool, task.services.secrets,
                            task.services.peer_transport, task.services.trash)

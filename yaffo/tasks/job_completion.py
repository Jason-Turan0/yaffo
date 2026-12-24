"""Ending a Job once its tasks have finished."""
from collections.abc import Callable

from sqlalchemy.orm import Session

from yaffo.lib.automation.events import emit_job_completed_event
from yaffo.lib.clock import utcnow
from yaffo.lib.db.models import Job, JOB_STATUS_CANCELLED, JOB_STATUS_COMPLETED
from yaffo.lib.job_codes import PROBLEM_ITEMS_UNPROCESSED, with_problem
from yaffo.lib.logging_config import get_logger

logger = get_logger(__name__, 'background_tasks')


def finalize_job(session_factory: Callable[[], Session], job_id: str) -> None:
    """Mark a job COMPLETED and emit its completion event.

    The shared terminal step for the chord completion path. Idempotent and safe
    to call once a job's tasks have all finished: a CANCELLED job keeps its status
    but gets completed_at (its work has now stopped), and an already-COMPLETED job
    is a no-op. Chord-dispatched jobs
    reach here via complete_job_callback, which only fires once every member finished.

    Every item is accounted for at the end. A batch whose worker crashed never
    wrote its counts (the queue marks it errored and still fires the callback), so
    items no batch reported count as errors -- or, on a cancelled job, as cancelled
    (a batch that saw the cancel before starting doesn't count its items).
    """
    with session_factory() as session:
        try:
            job = session.query(Job).filter_by(id=job_id).first()
            if not job:
                logger.error(f"Job {job_id} not found in finalize_job")
                return
            if job.status == JOB_STATUS_COMPLETED:
                return
            unreported = _unreported_items(job)
            if job.status == JOB_STATUS_CANCELLED:
                job.cancelled_count = (job.cancelled_count or 0) + unreported
                if job.completed_at is None:
                    job.completed_at = utcnow()
                session.commit()
                return
            if unreported:
                job.error_count = (job.error_count or 0) + unreported
                job.error = job.error or f"{unreported} item(s) were never processed: a worker stopped unexpectedly"
                job.job_data = with_problem(job.job_data, PROBLEM_ITEMS_UNPROCESSED, count=unreported)
                logger.warning(f"Job {job_id}: {unreported} item(s) unreported by its batches; counted as errors")
            job.status = JOB_STATUS_COMPLETED
            job.completed_at = utcnow()
            session.commit()
            logger.info(
                f"Job {job_id} completed: {job.completed_count} completed, "
                f"{job.error_count} errors, {job.cancelled_count} cancelled"
            )
            emit_job_completed_event(session, job)
        except Exception as e:
            logger.error(f"Error finalizing job {job_id}: {e}", exc_info=True)
            session.rollback()


def _unreported_items(job: Job) -> int:
    """Items no batch counted as completed, errored or cancelled."""
    reported = (job.completed_count or 0) + (job.error_count or 0) + (job.cancelled_count or 0)
    return max((job.task_count or 0) - reported, 0)

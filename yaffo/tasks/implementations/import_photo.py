from pathlib import Path

from yaffo.lib.common import media_type_for_path
from yaffo.lib.db.models import Job, MediaItem, JOB_STATUS_CANCELLED, JOB_STATUS_RUNNING, JOB_STATUS_PENDING
from yaffo.lib.logging_config import get_logger
from yaffo.tasks.task_reads import get_job_status
from yaffo.lib.db.repositories.job_repository import earliest_started_at, refresh_estimated_completion
from yaffo.lib.clock import utcnow
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import IMPORT_PHOTO
from yaffo.taskq import TaskContext

logger = get_logger(__name__, 'background_tasks')


@task_queue.implements(IMPORT_PHOTO)
def import_photo_task(job_id: str, file_path_batch: list[str], *, task: TaskContext) -> None:
    """
    Background task to import photos - create photos in database.
    Supports graceful cancellation and crash recovery.
    """
    logger.debug(f"Starting import_photo_task for job {job_id} with {len(file_path_batch)} files")
    verified_paths : list[Path] = []
    error_count = 0
    cancel_count = 0
    check_cancel_frequency = 5
    batch_started_at = utcnow()
    job_status = get_job_status(task.session_factory, job_id)
    if job_status == JOB_STATUS_CANCELLED:
        return

    for index, file_path in enumerate(file_path_batch):
        if index % check_cancel_frequency == 0:
            job_status = get_job_status(task.session_factory, job_id)
            if job_status == JOB_STATUS_CANCELLED:
                cancel_count = len(file_path_batch) - index
                logger.info(f"Job {job_id} cancelled at photo {index}/{len(file_path_batch)}")
                break

        logger.debug(f"Importing photo {file_path}")
        path = Path(file_path)
        if not path.exists():
            logger.warning(f"Invalid path {file_path}")
            error_count += 1
            continue
        verified_paths.append(path)

    with task.session_factory() as session:
        try:
            job = session.query(Job).filter_by(id=job_id).first()
            if not job:
                logger.error(f"Job {job_id} not found")
                return

            for path in verified_paths:
                media_item = MediaItem(
                    full_file_path=str(path),
                    media_type=media_type_for_path(path),
                )
                session.add(media_item)
                session.flush()
            processed_count = len(verified_paths)
            update_job_params = {
                'completed_count': Job.completed_count + processed_count,
                'cancelled_count': Job.cancelled_count + cancel_count,
                'error_count': Job.error_count + error_count,
                'started_at': earliest_started_at(batch_started_at),
            }
            if job_status == JOB_STATUS_PENDING:
                update_job_params['status'] = JOB_STATUS_RUNNING

            session.query(Job).filter_by(id=job_id).update(update_job_params)
            refresh_estimated_completion(session, job_id)
            session.commit()
            logger.debug(
                f"Completed job {job_id} batch: processed={processed_count}, errors={error_count}, cancelled={cancel_count}")

        except Exception as e:
            logger.error(f"Error in import_photo_task for job {job_id}: {e}", exc_info=True)
            session.rollback()
            session.query(Job).filter_by(id=job_id).update({
                'error_count': Job.error_count + len(file_path_batch)
            })
            session.commit()

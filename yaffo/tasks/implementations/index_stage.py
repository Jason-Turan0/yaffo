import json
from itertools import batched

from yaffo.lib.db.models import Job
from yaffo.lib.logging_config import get_logger
from yaffo.lib.indexing.index_jobs import INDEX_BATCH_SIZE
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import COMPLETE_JOB_CALLBACK, INDEX_PHOTO, START_INDEX_STAGE
from yaffo.taskq import TaskContext, chord

logger = get_logger(__name__, 'background_tasks')


@task_queue.implements(START_INDEX_STAGE)
def start_index_stage(index_job_id: str, prev_result=None, *, task: TaskContext) -> None:
    """Dispatch the index chord once the import job has finished.

    Runs as the continuation of the import completion step (so the Photo rows
    the index tasks read are guaranteed to exist). The files to index are read
    back from the index Job's job_data rather than threaded through the pipeline.
    `index_job_id` is the bound argument; `prev_result` only receives a value
    when the upstream step returns non-None (the task queue appends the previous
    result to a pipeline step's args) -- the completion steps return None, so it
    stays unused. An empty index set still goes through the chord: an empty group
    is immediately done, so the callback fires once and finalizes the job.
    """
    with task.session_factory() as session:
        job = session.query(Job).filter_by(id=index_job_id).first()
        if not job:
            logger.error(f"Index job {index_job_id} not found in start_index_stage")
            return
        files_to_index = json.loads(job.job_data).get('files_to_index', [])

    members = [
        INDEX_PHOTO.s(index_job_id, list(batch))
        for batch in batched(files_to_index, INDEX_BATCH_SIZE)
    ]
    task_queue.enqueue(chord(members, COMPLETE_JOB_CALLBACK.s(index_job_id)))
    logger.info(f"Dispatched index chord for job {index_job_id} ({len(files_to_index)} files)")

from yaffo.background_tasks.job_completion import finalize_job
from yaffo.task_queue import task_queue
from yaffo.task_refs import COMPLETE_JOB_CALLBACK
from yaffo.taskq import TaskContext


@task_queue.implements(COMPLETE_JOB_CALLBACK)
def complete_job_callback(job_id: str, results=None, *, task: TaskContext) -> None:
    """Chord callback: fires once every member task of a job's chord has
    finished, so the Job's counts are already final -- just finalize. `job_id` is
    the bound argument; the task queue appends the member return values as `results`, which
    are unused (the callback is purely a completion barrier). An empty group is
    immediately done, so this still fires once (with an empty results list) and
    finalizes an empty import/index stage."""
    finalize_job(task.session_factory, job_id)

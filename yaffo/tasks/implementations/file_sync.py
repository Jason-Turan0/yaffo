from yaffo.lib.indexing.file_sync import run_file_sync
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import FILE_SYNC
from yaffo.taskq import TaskContext


@task_queue.implements(FILE_SYNC)
def file_sync_task(
    automation_id: int | None = None, scope_paths: list[str] | None = None, *, task: TaskContext,
) -> None:
    """Reconcile the photo index with disk. Enqueued by the schedule dispatcher
    (the 'file_sync' automation handler) or directly; runs the same sync as the
    manual index-photos button (via run_file_sync), so the import/index Jobs it
    creates appear in the UI exactly like a hand-triggered sync. The declaration's lock
    skips the run if a previous file-sync is still going, so slow scans can't pile up.
    `automation_id` tags the created Jobs as that automation's run. The run's Job
    id is the queue task id, so a crash retry records on the same Job."""
    with task.session_factory() as session:
        run_file_sync(session, automation_id=automation_id, scope_paths=scope_paths, job_id=task.id)

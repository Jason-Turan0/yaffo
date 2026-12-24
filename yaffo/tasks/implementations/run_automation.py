from yaffo.lib.automation.automation_runs import run_and_record
from yaffo.lib.automation.events import EventContext
from yaffo.lib.db.models import Automation
from yaffo.lib.logging_config import get_logger
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import RUN_AUTOMATION_CODE
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__)


@task_queue.implements(RUN_AUTOMATION_CODE)
def run_automation_code_task(automation_id: int, context_payload: dict | None = None, *,
                             task: TaskContext[WorkerServices]) -> None:
    """Run a custom automation's Starlark code in a worker, recording the run as a
    Job (the run history).

    Enqueued by the dispatchers for code-backed automations (handler is None).
    `context_payload` is the EventContext fields for an event or schedule run.
    The sandbox returns failures as data, so a bad script
    becomes a FAILED Job, not a raised exception. The Job's id is the queue task id,
    so a crash retry records on the same Job."""
    with task.session_factory() as session:
        automation = session.query(Automation).filter_by(id=automation_id).first()
        if automation is None:
            logger.warning(f"run_automation_code_task: automation {automation_id} not found")
            return
        context = EventContext(**context_payload) if context_payload else None
        run_and_record(session, automation, context, task.services.trash, job_id=task.id)

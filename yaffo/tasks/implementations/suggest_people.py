"""System automation `suggest_people`: find unknown faces that keep turning up and store
them as suggestions, which the People page shows for the user to name.

It looks at every unassigned face each time, so one run after an import is enough. While
photos are being indexed or faces assigned it tries again later, and when another run is
already waiting it leaves the work to that one.
"""
from yaffo.lib import job_codes as codes
from yaffo.lib.automation.automation_config import AUTOMATION_CONFIG, config_value
from yaffo.lib.automation.automation_runs import RunOutcome, record_run
from yaffo.lib.automation.progress_reporter import ProgressReporter
from yaffo.lib.db.models import AUTOMATION_HANDLER_SUGGEST_PEOPLE, Automation
from yaffo.lib.db.repositories import suggested_person_repository as suggestions
from yaffo.lib.faces.assignment import FACE_TASK_NAMES
from yaffo.lib.faces.suggested_people import required_days, suggest_people
from yaffo.lib.indexing.index_jobs import active_library_jobs
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import SUGGEST_PEOPLE
from yaffo.taskq import TaskContext
from yaffo.taskq.store import STATUS_READY, STATUS_RUNNING

_RETRY_DELAY_S = 60
_MIN_DAYS_FIELD = next(
    field for field in AUTOMATION_CONFIG[AUTOMATION_HANDLER_SUGGEST_PEOPLE] if field.key == "min_days")


@task_queue.implements(SUGGEST_PEOPLE)
def suggest_people_task(automation_id: int, *, task: TaskContext) -> None:
    if task_queue.store.status_counts([SUGGEST_PEOPLE.name]).get(STATUS_READY, 0):
        return
    with task.session_factory() as session:
        automation = session.get(Automation, automation_id)
        if automation is None:
            return
        face_tasks = task_queue.store.status_counts(FACE_TASK_NAMES)
        if face_tasks.get(STATUS_READY, 0) or face_tasks.get(STATUS_RUNNING, 0) or active_library_jobs(session):
            task_queue.schedule(SUGGEST_PEOPLE, (automation_id,), delay=_RETRY_DELAY_S)
            return

        def work(_progress_reporter: ProgressReporter) -> RunOutcome:
            days = required_days(
                int(config_value(automation, _MIN_DAYS_FIELD)), suggestions.count_library_days(session))
            groups = suggest_people(
                suggestions.get_unknown_faces(session), days, suggestions.get_dismissed_embeddings(session))
            suggestions.replace_open_suggestions(session, groups)
            return RunOutcome(codes.OUTCOME_SUGGESTED, {"people": len(groups)}, {"min_days": days})

        record_run(session, automation, work, job_id=task.id)

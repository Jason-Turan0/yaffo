from yaffo.lib.clock import utcnow

from yaffo.lib.automation.automation_dispatch import invoke_automation
from yaffo.lib.automation.automation_runs import record_dispatch_failure
from yaffo.lib.automation.schedule import compute_next_run
from yaffo.lib.automation.schedule_scope import selected_paths, media_item_ids
from yaffo.lib.automation.events import EventContext
from yaffo.lib.db.models import Automation, AutomationTrigger, TRIGGER_TYPE_EVENT, TRIGGER_TYPE_SCHEDULE
from yaffo.lib.db.repositories.job_repository import has_running_run
from yaffo.lib.logging_config import get_logger
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import DISPATCH_SCHEDULED_TASKS
from yaffo.taskq import TaskContext

logger = get_logger(__name__, 'background_tasks')


def _dispatch_due_event_triggers(session, now) -> None:
    """Start the runs event dispatch deferred through a settle window (see
    tasks/event_filters.py). A trigger whose automation is still running is
    left due and tried on the next tick, so the change that deferred it isn't lost.
    The deferred run starts with an empty causal chain: it's started by the tick, not
    by the event."""
    due = (
        session.query(AutomationTrigger)
        .join(Automation)
        .filter(
            AutomationTrigger.trigger_type == TRIGGER_TYPE_EVENT,
            AutomationTrigger.next_run_at.isnot(None),
            AutomationTrigger.next_run_at <= now,
            AutomationTrigger.enabled.is_(True),
            Automation.enabled.is_(True),
        )
        .all()
    )
    for trigger in due:
        if has_running_run(session, trigger.automation_id):
            continue
        try:
            trigger.next_run_at = None
            trigger.last_run_at = now
            session.commit()
            if not invoke_automation(trigger.automation, EventContext(event_type=trigger.event_type)):
                raise ValueError("Automation has no runnable handler or published code")
            logger.info(f"Dispatched deferred '{trigger.automation.slug}' for {trigger.event_type}")
        except Exception as exc:
            logger.exception(f"Failed to dispatch deferred trigger {trigger.id}")
            session.rollback()
            trigger = session.get(AutomationTrigger, trigger.id)
            if trigger is not None:
                record_dispatch_failure(session, trigger.automation, trigger.id, None, exc, trigger_type="event")
                session.commit()


@task_queue.implements(DISPATCH_SCHEDULED_TASKS)
def dispatch_scheduled_tasks(*, task: TaskContext) -> None:
    """Fire every schedule trigger whose next_run_at has passed, then advance it.

    The one registered periodic task: the task-queue host enqueues it every minute,
    and it drives all schedule-triggered automations. Firing keys off
    `next_run_at` (not exact cron-matching) so a trigger still runs on the first
    tick after its slot even if this dispatcher is delayed by queue latency. A
    freshly enabled trigger (next_run_at NULL) is initialised to its next slot
    here rather than firing immediately. Event triggers are dispatched elsewhere."""
    now = utcnow()
    with task.session_factory() as session:
        try:
            triggers = (
                session.query(AutomationTrigger)
                .join(Automation)
                .filter(
                    AutomationTrigger.trigger_type == TRIGGER_TYPE_SCHEDULE,
                    AutomationTrigger.enabled.is_(True),
                    Automation.enabled.is_(True),
                )
                .all()
            )
            for trigger in triggers:
                try:
                    if trigger.next_run_at is None:
                        trigger.next_run_at = compute_next_run(trigger.cron, now)
                        session.commit()
                        continue
                    if trigger.next_run_at > now:
                        continue
                    # A sync still running keeps its due slot for the next tick: the
                    # queue lock would drop this run, and a continuation the running
                    # sync just scheduled (see sync/run_common.py) would be lost.
                    if trigger.automation.sync is not None and has_running_run(session, trigger.automation_id):
                        continue

                    paths = selected_paths(session, trigger.config)
                    context = EventContext(
                        event_type=None,
                        media_item_ids=media_item_ids(session, paths),
                        scope_paths=[str(path) for path in paths],
                    )
                    if not invoke_automation(trigger.automation, context):
                        raise ValueError("Automation has no runnable handler or published code")
                    trigger.last_run_at = now
                    logger.info(f"Dispatched automation '{trigger.automation.slug}'")

                    trigger.next_run_at = compute_next_run(trigger.cron, now)
                    session.commit()
                except Exception as exc:
                    logger.exception(
                        f"Failed to dispatch trigger {trigger.id} (cron={trigger.cron!r})"
                    )
                    trigger_id = trigger.id
                    session.rollback()
                    try:
                        trigger = session.get(AutomationTrigger, trigger_id)
                        if trigger is not None:
                            record_dispatch_failure(session, trigger.automation, trigger.id,
                                                    trigger.next_run_at, exc)
                            trigger.next_run_at = compute_next_run(trigger.cron, now)
                            session.commit()
                    except Exception:
                        session.rollback()
                        logger.exception(f"Could not record dispatch failure for trigger {trigger_id}")
            _dispatch_due_event_triggers(session, now)
        except Exception:
            session.rollback()
            logger.exception("dispatch_scheduled_tasks failed")

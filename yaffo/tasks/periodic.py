"""Declarative list of periodic tasks for the host to enqueue.

Kept deliberately free of task-code imports: the host reads this to schedule ticks
without importing the task modules. Their code is in tasks/, and workers run it."""
from yaffo.lib.task_refs import DISPATCH_SCHEDULED_TASKS, SWEEP_ORPHANED_JOBS
from yaffo.taskq import CronSpec, crontab

# (registered task name, cron spec): schedule-based automations, and finishing Jobs
# whose last write was lost (tasks/orphaned_jobs.py), both every minute.
PERIODIC_TASKS: list[tuple[str, CronSpec]] = [
    (DISPATCH_SCHEDULED_TASKS.name, crontab(minute="*")),
    (SWEEP_ORPHANED_JOBS.name, crontab(minute="*")),
]

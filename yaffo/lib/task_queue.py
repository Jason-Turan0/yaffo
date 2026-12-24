"""The app's task queue object.

Producers (the web app, the watcher, tasks that queue more work) and the workers share
the same SQLite file; the host supervises the workers that run the tasks. See
yaffo/taskq. Importing this module loads no task code.
"""
from yaffo.lib.common import QUEUE_DB_PATH
from yaffo.taskq import TaskQueue

task_queue = TaskQueue(
    filename=str(QUEUE_DB_PATH),
    immediate=False,
)

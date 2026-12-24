"""Declarations of the app's background tasks, for any code that queues work.

Each one is a `TaskRef` constant with the task's name, priority and lock:

    GENERATE_PAGE = TaskRef("generate_page_task", priority=PRIORITY_INTERACTIVE)

Queue it with `task_queue.enqueue(GENERATE_PAGE, ...)`. The code that runs it is in
yaffo/background_tasks/tasks/, under `@task_queue.implements(GENERATE_PAGE)`. This module
imports only yaffo.taskq, so using a declaration never loads a task's code.

Queued work is stored under the name, so keep it when the function is renamed or moved.
tests/yaffo/test_task_refs.py checks that every declaration has one implementation.
"""

"""Declarations of the app's background tasks, for any code that queues work.

Each one is a `TaskRef` constant with the task's name, priority and lock:

    GENERATE_PAGE = TaskRef("generate_page_task", priority=PRIORITY_INTERACTIVE)

A person is waiting on `PRIORITY_INTERACTIVE` work, so it runs ahead of queued bulk work.
Queue it with `task_queue.enqueue(GENERATE_PAGE, ...)`. The code that runs it is in
yaffo/tasks/implementations/, under `@task_queue.implements(GENERATE_PAGE)`. This module
imports only yaffo.taskq, so using a declaration never loads a task's code.

Queued work is stored under the name, so keep it when the function is renamed or moved.
tests/yaffo/test_task_refs.py checks that every declaration has one implementation.
"""
from yaffo.taskq import PRIORITY_INTERACTIVE, TaskRef

# Indexing, importing and thumbnails
IMPORT_PHOTO = TaskRef("import_photo_task")
START_INDEX_STAGE = TaskRef("start_index_stage")
INDEX_PHOTO = TaskRef("index_photo_task")
COMPLETE_JOB_CALLBACK = TaskRef("complete_job_callback")
REGENERATE_THUMBNAILS = TaskRef("regenerate_thumbnails_task")
FILL_MEDIA_SIZES = TaskRef("fill_media_sizes_task", lock_name="fill-media-sizes")
FILE_SYNC = TaskRef("file_sync_task", lock_name="file-sync")

# AI generation and the assistant
GENERATE_PAGE = TaskRef("generate_page_task", priority=PRIORITY_INTERACTIVE)
GENERATE_THEME = TaskRef("generate_theme_task", priority=PRIORITY_INTERACTIVE)
GENERATE_AUTOMATION = TaskRef("generate_automation_task", priority=PRIORITY_INTERACTIVE)
GENERATE_ADAPTER = TaskRef("generate_adapter_task", priority=PRIORITY_INTERACTIVE)
ASSISTANT_RUN = TaskRef("assistant_run_task", priority=PRIORITY_INTERACTIVE)

# Faces, labels and locations
ASSIGN_FACES_TO_PERSON = TaskRef("assign_faces_to_person", priority=PRIORITY_INTERACTIVE)
AUTO_ASSIGN_FACES = TaskRef("auto_assign_faces_automation_task")
SUGGEST_PEOPLE = TaskRef("suggest_people_task")
PICK_COVERS = TaskRef("pick_covers_task", lock_name="pick-covers")
PREPARE_SEARCH = TaskRef("prepare_search_task", lock_name="prepare-search")
ASSIGN_LOCATION_NAME = TaskRef("assign_location_name_automation_task")
GEOTAG_FROM_NEIGHBORS = TaskRef("geotag_from_neighbors_automation_task")
EXPORT_PHOTO_TAG = TaskRef("export_photo_tag_task")

# Duplicates, sync, automations and scheduled tasks
FIND_DUPLICATES = TaskRef("find_duplicates_task")
REMOVE_DUPLICATES = TaskRef("remove_duplicates_task")
DUPLICATE_SCAN = TaskRef("duplicate_scan_task")
SYNC_RUN = TaskRef("sync_run_task")  # Queued under a lock per automation: see enqueue_sync_run.
RUN_AUTOMATION_CODE = TaskRef("run_automation_code_task")
DISPATCH_EVENT = TaskRef("dispatch_event_task")
# The host queues these two every minute (tasks/periodic.py).
DISPATCH_SCHEDULED_TASKS = TaskRef("dispatch_scheduled_tasks", priority=PRIORITY_INTERACTIVE)
SWEEP_ORPHANED_JOBS = TaskRef("sweep_orphaned_jobs", priority=PRIORITY_INTERACTIVE)

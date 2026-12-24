from yaffo.lib.automation.events import EventContext
from yaffo.lib.automation.registry import HANDLERS
from yaffo.lib.db.models import Automation
from yaffo.lib.logging_config import get_logger
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import RUN_AUTOMATION_CODE, SYNC_RUN

logger = get_logger(__name__, 'background_tasks')


def sync_lock_name(automation_id: int) -> str:
    return f"sync-{automation_id}"


def enqueue_sync_run(automation_id: int) -> None:
    """Queue a sync run, skipped if this sync is already running."""
    task_queue.enqueue_locked(SYNC_RUN, sync_lock_name(automation_id), automation_id)


def invoke_automation(automation: Automation, context: EventContext | None) -> bool:
    """Fire an automation, routing by tier: a sync automation goes to the sync engine
    (one run per sync at a time); a system automation goes through its registered
    HANDLERS entry; a custom (code-backed) one is enqueued on the Starlark executor. Returns whether it fired (False for a misconfigured row,
    so the schedule dispatcher won't stamp last_run_at).

    Shared by the schedule and event dispatchers and the "Run now" button."""
    if automation.sync is not None:
        enqueue_sync_run(automation.id)
        return True

    handler = HANDLERS.get(automation.handler)
    if handler is not None:
        handler(automation, context)
        return True

    if automation.published_code:
        payload = None if context is None else {
            "event_type": context.event_type,
            "job_id": context.job_id,
            "media_item_ids": context.media_item_ids,
            "groups": context.groups,
            "origin_automation_ids": context.origin_automation_ids,
            "scope_paths": context.scope_paths,
            "album_id": context.album_id,
            "change": context.change,
            "sync_automation_ids": context.sync_automation_ids,
            "device_id": context.device_id,
        }
        task_queue.enqueue(RUN_AUTOMATION_CODE, automation.id, payload)
        return True

    logger.warning(
        f"automation '{automation.slug}' has neither a known handler "
        f"('{automation.handler}') nor published code; skipping"
    )
    return False

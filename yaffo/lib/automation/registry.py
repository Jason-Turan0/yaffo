"""What each built-in (system) automation queues when it fires.

`HANDLERS` maps `Automation.handler` to a function that queues that automation's task.
Custom automations have no handler: their published code runs instead (see
automation_dispatch.invoke_automation).

A handler takes the firing automation and the `EventContext` of the event or schedule that
fired it, or None. This module loads no task code, so routes can fire automations too.
"""
from typing import Callable

from yaffo.lib.automation.events import MANUAL_RUN_EVENT_TYPE, EventContext
from yaffo.lib.db.models import (
    AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME,
    AUTOMATION_HANDLER_AUTO_ASSIGN_FACES,
    AUTOMATION_HANDLER_DUPLICATE_SCAN,
    AUTOMATION_HANDLER_EXPORT_PHOTO_TAG,
    AUTOMATION_HANDLER_FILE_SYNC,
    AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS,
    AUTOMATION_HANDLER_PREPARE_SEARCH,
    AUTOMATION_HANDLER_SUGGEST_PEOPLE,
    Automation,
)
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import (
    ASSIGN_LOCATION_NAME,
    AUTO_ASSIGN_FACES,
    DUPLICATE_SCAN,
    EXPORT_PHOTO_TAG,
    FILE_SYNC,
    GEOTAG_FROM_NEIGHBORS,
    PREPARE_SEARCH,
    SUGGEST_PEOPLE,
)
from yaffo.taskq import TaskRef

AutomationHandler = Callable[[Automation, EventContext | None], None]


def _for_media_items(ref: TaskRef) -> AutomationHandler:
    """Queue `ref` for the media items the event or schedule selected."""
    def handler(automation: Automation, context: EventContext | None) -> None:
        task_queue.enqueue(ref, automation.id, context.media_item_ids if context else [])
    return handler


def _for_media_items_with_origin(ref: TaskRef) -> AutomationHandler:
    """The same for a task that emits events itself: it also needs the automations that
    led here, so the loop guard can break cycles."""
    def handler(automation: Automation, context: EventContext | None) -> None:
        task_queue.enqueue(
            ref, automation.id,
            context.media_item_ids if context else [],
            context.origin_automation_ids if context else [],
        )
    return handler


def _duplicate_scan(automation: Automation, context: EventContext | None) -> None:
    """Without a context, scan the whole library."""
    if context is None:
        task_queue.enqueue(DUPLICATE_SCAN, automation.id)
    else:
        task_queue.enqueue(DUPLICATE_SCAN, automation.id, context.media_item_ids)


def _file_sync(automation: Automation, context: EventContext | None) -> None:
    """A scheduled run scans the schedule's selected folders; any other scans everything."""
    scheduled = context is not None and context.event_type is None
    task_queue.enqueue(FILE_SYNC, automation.id, context.scope_paths if scheduled else None)


# The same event also queues auto-assign, whose faces shouldn't be suggested. The wait lets
# that task reach the queue, where suggest_people_task sees it and lets it finish.
_SUGGEST_PEOPLE_DELAY_S = 15


def _suggest_people(automation: Automation, context: EventContext | None) -> None:
    """Always looks at the whole library: a suggestion depends on many photos."""
    task_queue.schedule(SUGGEST_PEOPLE, (automation.id,), delay=_SUGGEST_PEOPLE_DELAY_S)


def _prepare_search(automation: Automation, context: EventContext | None) -> None:
    """Always covers whatever is missing. Only a run that a person started is worth a line in
    the history when nothing is."""
    by_hand = context is None or context.event_type == MANUAL_RUN_EVENT_TYPE
    task_queue.enqueue(PREPARE_SEARCH, automation.id, not by_hand, context.origin_automation_ids if context else [])


HANDLERS: dict[str, AutomationHandler] = {
    AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME: _for_media_items_with_origin(ASSIGN_LOCATION_NAME),
    AUTOMATION_HANDLER_AUTO_ASSIGN_FACES: _for_media_items(AUTO_ASSIGN_FACES),
    AUTOMATION_HANDLER_DUPLICATE_SCAN: _duplicate_scan,
    AUTOMATION_HANDLER_EXPORT_PHOTO_TAG: _for_media_items(EXPORT_PHOTO_TAG),
    AUTOMATION_HANDLER_FILE_SYNC: _file_sync,
    AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS: _for_media_items(GEOTAG_FROM_NEIGHBORS),
    AUTOMATION_HANDLER_PREPARE_SEARCH: _prepare_search,
    AUTOMATION_HANDLER_SUGGEST_PEOPLE: _suggest_people,
}

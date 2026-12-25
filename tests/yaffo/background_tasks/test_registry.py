"""What each built-in automation queues when it fires."""
from types import SimpleNamespace

import pytest

from yaffo.lib import task_refs
from yaffo.lib.automation.events import MANUAL_RUN_EVENT_TYPE, EventContext
from yaffo.lib.automation.registry import HANDLERS
from yaffo.lib.db import models

pytestmark = pytest.mark.unit

AUTOMATION = SimpleNamespace(id=3)
MEDIA_ITEM_HANDLERS = [
    (models.AUTOMATION_HANDLER_AUTO_ASSIGN_FACES, task_refs.AUTO_ASSIGN_FACES),
    (models.AUTOMATION_HANDLER_EXPORT_PHOTO_TAG, task_refs.EXPORT_PHOTO_TAG),
    (models.AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS, task_refs.GEOTAG_FROM_NEIGHBORS),
]
ORIGIN_HANDLERS = [
    (models.AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME, task_refs.ASSIGN_LOCATION_NAME),
]


def test_every_built_in_automation_has_a_handler():
    keys = {value for name, value in vars(models).items() if name.startswith("AUTOMATION_HANDLER_")}
    assert set(HANDLERS) == keys


@pytest.mark.parametrize("key, ref", MEDIA_ITEM_HANDLERS)
def test_media_item_handlers_pass_the_selected_items(queued, key, ref):
    HANDLERS[key](AUTOMATION, EventContext(event_type="media_indexed", media_item_ids=[11, 12]))
    HANDLERS[key](AUTOMATION, EventContext(event_type="media_indexed", media_item_ids=[]))
    HANDLERS[key](AUTOMATION, None)
    assert queued.calls == [(ref.name, 3, [11, 12]), (ref.name, 3, []), (ref.name, 3, [])]


@pytest.mark.parametrize("key, ref", ORIGIN_HANDLERS)
def test_handlers_of_tasks_that_emit_events_also_pass_the_causal_chain(queued, key, ref):
    HANDLERS[key](AUTOMATION, EventContext(event_type="media_indexed", media_item_ids=[11], origin_automation_ids=[9]))
    HANDLERS[key](AUTOMATION, EventContext(event_type="media_indexed", media_item_ids=[]))
    HANDLERS[key](AUTOMATION, None)
    assert queued.calls == [(ref.name, 3, [11], [9]), (ref.name, 3, [], []), (ref.name, 3, [], [])]


def test_duplicate_scan_covers_the_library_unless_items_were_selected(queued):
    handler = HANDLERS[models.AUTOMATION_HANDLER_DUPLICATE_SCAN]
    handler(AUTOMATION, None)
    handler(AUTOMATION, EventContext(event_type=None, media_item_ids=[3, 7]))
    assert queued.calls == [("duplicate_scan_task", 3), ("duplicate_scan_task", 3, [3, 7])]


def test_file_sync_uses_the_folders_of_a_schedule_only(queued):
    handler = HANDLERS[models.AUTOMATION_HANDLER_FILE_SYNC]
    handler(AUTOMATION, EventContext(event_type=None, scope_paths=["/photos/2024"]))
    handler(AUTOMATION, EventContext(event_type="manual_run", scope_paths=["/photos/2024"]))
    handler(AUTOMATION, None)
    assert queued.calls == [("file_sync_task", 3, ["/photos/2024"]), ("file_sync_task", 3, None), ("file_sync_task", 3, None)]
    assert queued.locks == ["file-sync"] * 3


def test_suggest_people_covers_the_library_and_lets_auto_assign_go_first(queued):
    HANDLERS[models.AUTOMATION_HANDLER_SUGGEST_PEOPLE](
        AUTOMATION, EventContext(event_type="media_indexed", media_item_ids=[11]))
    assert queued.calls == [("suggest_people_task", 3)]


def test_prepare_search_is_quiet_unless_a_person_started_it(queued):
    handler = HANDLERS[models.AUTOMATION_HANDLER_PREPARE_SEARCH]
    handler(AUTOMATION, EventContext(event_type="media_indexed", media_item_ids=[11]))
    handler(AUTOMATION, EventContext(event_type=None, origin_automation_ids=[9]))
    handler(AUTOMATION, EventContext(event_type=MANUAL_RUN_EVENT_TYPE))
    assert queued.calls == [
        ("prepare_search_task", 3, True, []), ("prepare_search_task", 3, True, [9]), ("prepare_search_task", 3, False, [])]
    assert queued.locks == ["prepare-search"] * 3

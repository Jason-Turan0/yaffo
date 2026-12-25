"""System automation `prepare_search`: store what the search model sees in each photo and
video, so the library can be searched by description, and give each its labels.

Every run covers whatever is still missing, newest photos first and videos last, and saves
as it goes. A stopped or interrupted run therefore loses almost nothing: the next one
continues from there.
"""
from pathlib import Path

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib import job_codes as codes
from yaffo.lib.automation.automation_runs import RunOutcome, record_run
from yaffo.lib.automation.events import emit_event, event_chain_scope
from yaffo.lib.automation.progress_reporter import ProgressReporter
from yaffo.lib.db.models import EVENT_MEDIA_LABELED, MEDIA_TYPE_VIDEO, Automation
from yaffo.lib.db.repositories import media_embedding_repository, settings_repository
from yaffo.lib.db.repositories.media_embedding_repository import ItemVectors, PendingItem
from yaffo.lib.indexing.index_video import iter_video_frame_arrays
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.ffmpeg import Ffmpeg
from yaffo.lib.media.image import image_from_numpy, small_upright_image
from yaffo.lib.model_errors import ModelUnavailable
from yaffo.lib.search.labels import (
    CONVERTED_THROUGH, has_unmatched_labels, label_items, match_new_labels,
)
from yaffo.lib.search.search_model import SearchModel
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import PREPARE_SEARCH
from yaffo.taskq import TaskContext
from yaffo.taskq.store import STATUS_READY
from yaffo.tasks.services import WorkerServices

logger = get_logger(__name__)

_FLUSH_SIZE = 50
# Far more than the model looks at, and still quick to decode.
_DECODE_SIZE = 896


def _embed(item: PendingItem, model: SearchModel, ffmpeg: Ffmpeg) -> list[np.ndarray]:
    path = Path(item.path)
    if item.media_type == MEDIA_TYPE_VIDEO:
        return [model.embed_image(image_from_numpy(frame))
                for frame in iter_video_frame_arrays(path, item.duration_seconds, ffmpeg)]
    return [model.embed_image(small_upright_image(path, _DECODE_SIZE))]


def find_work(session: Session, ffmpeg: Ffmpeg) -> list[PendingItem]:
    """Leaves out files that aren't there now, on an unplugged drive for example. A later
    run finds them."""
    pending = media_embedding_repository.get_pending(session, include_videos=ffmpeg.is_installed())
    session.rollback()
    return [item for item in pending if Path(item.path).is_file()]


def prepare_media_items(session: Session, model: SearchModel, ffmpeg: Ffmpeg, items: list[PendingItem],
                        progress_reporter: ProgressReporter, changed: set[int]) -> int:
    """Returns how many items can now be found. Adds those whose labels changed to
    `changed` as they are saved, so an interrupted run still knows about them."""
    waiting: list[ItemVectors] = []
    prepared = 0

    def flush() -> None:
        nonlocal prepared
        media_embedding_repository.save(session, waiting)
        labeled = label_items(session, waiting)
        session.commit()
        changed.update(labeled)
        prepared += sum(1 for _, vectors in waiting if vectors)
        waiting.clear()

    unavailable: ModelUnavailable | None = None

    def process(item: PendingItem) -> None:
        nonlocal unavailable
        if unavailable is not None:
            return
        try:
            vectors = _embed(item, model, ffmpeg)
        except ModelUnavailable as e:
            unavailable = e
            return
        except Exception as e:  # noqa: BLE001 - one unreadable file shouldn't stop the rest
            logger.warning("prepare_search: could not read media %s: %s", item.media_item_id, e)
            vectors = []
        if not vectors and not Path(item.path).is_file():
            return  # its drive was unplugged meanwhile
        waiting.append((item.media_item_id, vectors))
        if len(waiting) >= _FLUSH_SIZE:
            flush()

    progress_reporter.run_with_progress(items, process)
    if waiting:
        flush()
    if unavailable is not None:
        raise unavailable
    return prepared


def _finish_conversion(session: Session) -> None:
    if (settings_repository.get(session, CONVERTED_THROUGH)
            and not media_embedding_repository.count_missing(session)):
        settings_repository.save(session, CONVERTED_THROUGH, 0)


@task_queue.implements(PREPARE_SEARCH)
def prepare_search_task(automation_id: int, quiet: bool = False, origin_automation_ids: list[int] | None = None, *,
                        task: TaskContext[WorkerServices]) -> None:
    """`quiet` runs leave no trace in the run history when there is nothing to do."""
    if task_queue.store.status_counts([PREPARE_SEARCH.name]).get(STATUS_READY, 0):
        return  # a later run is waiting for this one, and covers the same items
    model, ffmpeg = task.services.search, task.services.ffmpeg
    if quiet and not model.is_installed():
        return
    with task.session_factory() as session:
        automation = session.get(Automation, automation_id)
        if automation is None or (
                quiet and not has_unmatched_labels(session) and not find_work(session, ffmpeg)):
            return
        prepared = 0
        changed: set[int] = set()

        def work(progress_reporter: ProgressReporter) -> RunOutcome:
            nonlocal prepared
            changed.update(match_new_labels(session, model))
            items = find_work(session, ffmpeg)
            prepared += prepare_media_items(session, model, ffmpeg, items, progress_reporter, changed)
            _finish_conversion(session)
            return RunOutcome(codes.OUTCOME_SEARCH_PREPARED, {"prepared": prepared})

        with event_chain_scope(origin_automation_ids, automation_id):
            # Read first: finishing the conversion ends the silence for later runs only.
            through = settings_repository.get(session, CONVERTED_THROUGH)
            record_run(session, automation, work, job_id=task.id)
            announced = sorted(media_item_id for media_item_id in changed if media_item_id > through)
            if announced:
                emit_event(EVENT_MEDIA_LABELED, {"media_item_ids": announced})

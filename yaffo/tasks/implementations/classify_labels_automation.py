"""System automation `classify_labels`: on a photo_indexed event, label each photo
with the entries from the user's vocabulary it matches, using offline zero-shot
CLIP (labeling.image_classifier). Enqueued per newly-indexed photo by the handler, and
over the whole library by the Settings "re-classify all" backfill. The CLIP cosine
threshold and per-photo label cap are read live from the automation's config.

Mirrors auto_assign_faces_automation: a thin handler that enqueues a task, the task
reads config, does the work inside record_run (Job history), and closes its session.
"""
from pathlib import Path
from typing import Callable

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib.automation.automation_config import AUTOMATION_CONFIG, config_value
from yaffo.lib.automation.automation_runs import RunOutcome, record_run
from yaffo.lib.automation.events import emit_event, event_chain_scope
from yaffo.lib.automation.progress_reporter import ProgressReporter
from yaffo.lib.db.models import (
    Automation,
    AUTOMATION_HANDLER_CLASSIFY_LABELS,
    CLASSIFY_LABELS_DEFAULT_THRESHOLD,
    EVENT_MEDIA_LABELED,
    MEDIA_TYPE_VIDEO,
)
from yaffo.lib.db.repositories import classification_repository, media_repository
from yaffo.lib.db.repositories.classification_repository import MediaLabelAssignment
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.ffmpeg import Ffmpeg
from yaffo.lib.media.image import image_from_path, image_to_numpy
from yaffo.lib.labeling.image_classifier import LabelModel, get_clip_threshold
from yaffo.lib.indexing.index_video import iter_video_frame_arrays
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import CLASSIFY_LABELS
from yaffo.taskq import TaskContext
from yaffo.tasks.services import WorkerServices
from yaffo.lib import job_codes as codes

logger = get_logger(__name__, "background_tasks")

_FIELDS = {field.key: field for field in AUTOMATION_CONFIG[AUTOMATION_HANDLER_CLASSIFY_LABELS]}


# Photos buffered before each bulk write. Inference (the slow part) runs lock-free;
# results are flushed in chunks of this size so the write lock is taken only in short
# bursts, partial progress is durable, and labels appear progressively in the UI.
_FLUSH_SIZE = 200


def classify_media_items(
        session: Session,
        model: LabelModel,
        ffmpeg: Ffmpeg,
        media_item_ids: list[int],
        threshold: float,
        max_labels: int,
        progress_reporter: ProgressReporter | None = None,
        on_committed: Callable[[list[int]], None] | None = None,
) -> list[int]:
    """Label each photo with the vocabulary entries scoring >= threshold (cosine),
    keeping the top `max_labels`. Replaces each photo's prior labels. Returns the ids
    of the photos that received at least one label.

    CLIP inference holds no DB lock: each photo's assignments are computed into an
    in-memory buffer, then flushed to the DB in bulk every `_FLUSH_SIZE` photos (and
    once at the end). Label embeddings are computed once for the whole batch.
    `on_committed` receives labeled IDs from each durable chunk, including when a
    later chunk fails."""
    labels = classification_repository.get_enabled_labels(session)
    if not labels:
        return []
    try:
        label_embeddings = model.embed_texts([label.effective_prompt for label in labels])
    except Exception as e:  # noqa: BLE001 - missing/broken CLIP should make this run a no-op
        logger.warning("classify_labels: CLIP unavailable; skipping classification: %s", e)
        return []
    targets = media_repository.get_label_inputs_by_ids(session, media_item_ids)

    def _video_label_sims(path: str, duration):
        """Per-label scores for a video: the element-wise max over its sampled
        frames, so a concept appearing in any frame counts. None if no frame was
        extractable (e.g. ffmpeg unavailable)."""
        agg = None
        for frame in iter_video_frame_arrays(Path(path), duration, ffmpeg):
            sims = label_embeddings @ model.embed_image(frame)
            agg = sims if agg is None else np.maximum(agg, sims)
        return agg

    labeled: list[int] = []
    pending: list[MediaLabelAssignment] = []

    def flush():
        if pending:
            changed = set(classification_repository.bulk_replace_media_labels(session, pending))
            committed = [item.media_item_id for item in pending
                         if item.assignments and item.media_item_id in changed]
            labeled.extend(committed)
            if on_committed is not None:
                on_committed(committed)
            pending.clear()

    def media_item_processor(media_item_id: int):
        target = targets.get(media_item_id)
        if not target:
            return
        path, media_type, duration = target
        # float32 BLAS matmul can emit spurious divide/overflow RuntimeWarnings on
        # some platforms even though the result is finite (verified in the spike);
        # the inputs are guarded for finiteness upstream, so silence the noise.
        try:
            with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
                if media_type == MEDIA_TYPE_VIDEO:
                    # Label a video from sampled frames (poster + others), aggregated.
                    sims = _video_label_sims(path, duration)
                else:
                    sims = label_embeddings @ model.embed_image(image_to_numpy(image_from_path(Path(path))))
        except Exception as e:
            logger.warning(f"classify_labels: could not load media {media_item_id} ({path}): {e}")
            return
        if sims is None:
            return  # video with no extractable frames (e.g. ffmpeg unavailable)
        order = np.argsort(-sims)[:max_labels]
        assignments = [(labels[i].id, float(sims[i])) for i in order if sims[i] >= threshold]
        pending.append(MediaLabelAssignment(media_item_id, assignments))
        if len(pending) >= _FLUSH_SIZE:
            flush()

    if progress_reporter is None:
        for media_item_id in media_item_ids:
            media_item_processor(media_item_id)
    else:
        progress_reporter.run_with_progress(media_item_ids, media_item_processor)
    flush()  # remaining tail
    return labeled


def _classify_media_items(
        session: Session,
        model: LabelModel,
        ffmpeg: Ffmpeg,
        progress_reporter: ProgressReporter,
        media_item_ids: list[int],
        threshold: float,
        max_labels: int,
) -> list[int]:
    return classify_media_items(
        session,
        model,
        ffmpeg,
        media_item_ids,
        threshold,
        max_labels,
        progress_reporter,
    )


@task_queue.implements(CLASSIFY_LABELS)
def classify_labels_automation_task(
        automation_id: int, media_item_ids: list[int], origin_automation_ids: list[int] | None = None,
        *, task: TaskContext[WorkerServices],
):
    """Label `media_item_ids` against the enabled vocabulary. Enqueued by the handler on a
    photo_indexed event (the new photos) or by the Settings backfill (every indexed
    photo). The run is recorded as a Job. `origin_automation_ids` is the loop guard's
    causal chain threaded from the triggering event."""
    with task.session_factory() as session:
        automation = session.get(Automation, automation_id)
        if automation is None:
            return
        ui_threshold = int(
            config_value(automation, _FIELDS["confidence_threshold"])) or CLASSIFY_LABELS_DEFAULT_THRESHOLD
        threshold = get_clip_threshold(ui_threshold)
        max_labels = int(config_value(automation, _FIELDS["max_labels"]))

        labeled: set[int] = set()

        def work(progress_reporter: ProgressReporter) -> RunOutcome:
            classify_media_items(
                session,
                task.services.labels,
                task.services.ffmpeg,
                media_item_ids,
                threshold,
                max_labels,
                progress_reporter,
                on_committed=labeled.update,
            )
            return RunOutcome(
                codes.OUTCOME_LABELED,
                {"labeled": len(labeled), "total": len(media_item_ids)},
                {"threshold": round(threshold, 2), "max_labels": max_labels},
            )

        # Scope the run so the photo_labeled it emits carries this automation (loop guard).
        with event_chain_scope(origin_automation_ids, automation_id):
            record_run(session, automation, work, media_item_ids=media_item_ids, job_id=task.id)
            if labeled:
                emit_event(EVENT_MEDIA_LABELED, {"media_item_ids": sorted(labeled)})

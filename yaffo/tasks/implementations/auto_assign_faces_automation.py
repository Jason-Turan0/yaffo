"""System automation `auto_assign_faces`: on a photo_indexed event, assign each
detected face to a known person it matches at or above the configured threshold.
By default, a face is left unassigned unless one person is clearly the best match
(lib/faces/match_rule), but the automation can be configured to always pick the
highest-scoring match. It can also ignore the faces that look like nobody known.

Distinct from tasks.implementations.auto_assign_faces, which is the manual
'assign every matching face to ONE chosen person' batch job driven from the faces
UI -- this one matches each face against *all* people and is fired by an event.
"""
from typing import Callable

from sqlalchemy.orm import Session

from yaffo.lib.automation.automation_config import AUTOMATION_CONFIG, config_value
from yaffo.lib.automation.automation_runs import RunOutcome, record_run
from yaffo.lib.automation.progress_reporter import ProgressReporter
from yaffo.lib.db.models import Automation, AUTOMATION_HANDLER_AUTO_ASSIGN_FACES
from yaffo.lib.db.repositories import person_repository, media_repository
from yaffo.lib.faces.match_rule import decide_match, looks_like_nobody_known
from yaffo.lib.faces.similarity import calculate_face_similarity, ui_threshold_to_similarity
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import AUTO_ASSIGN_FACES
from yaffo.taskq import TaskContext
from yaffo.lib import job_codes as codes

# The handler's config fields (see automation_config.AUTOMATION_CONFIG), by key.
_CONFIG_FIELDS = {
    field.key: field
    for field in AUTOMATION_CONFIG[AUTOMATION_HANDLER_AUTO_ASSIGN_FACES]
}
_THRESHOLD_FIELD = _CONFIG_FIELDS["threshold"]
_ASSIGN_MULTIPLE_MATCHES_FIELD = _CONFIG_FIELDS["assign_multiple_matches"]
_IGNORE_UNKNOWN_FIELD = _CONFIG_FIELDS["ignore_unknown"]

# Photos buffered before each bulk write. Similarity matching runs lock-free;
# the results are flushed in chunks so the write lock is taken only in short bursts.
_FLUSH_SIZE = 200


def _assign_faces(
    session: Session,
    progress_reporter: ProgressReporter,
    media_item_ids: list[int],
    threshold: float,
    assign_multiple_matches: bool = False,
    ignore_unknown: bool = False,
    on_committed: Callable[[int, int], None] | None = None,
) -> int:
    """For each face in the given photos, assign it to the person it matches best, if
    that match is at/above `threshold` and clearly ahead of anyone else (see
    decide_match). With `assign_multiple_matches` the best match is used however close
    the next one is. With `ignore_unknown`, a face that looks like nobody known is marked
    ignored by Yaffo. Returns how many links were made. People are loaded once for the
    whole batch, and with none there is nobody to compare with, so nothing changes.

    Similarity matching holds no DB lock: matched (person_id, face_id) links are
    buffered and bulk-written every `_FLUSH_SIZE` photos (and once at the end).
    `on_committed` receives each durable (assigned, ignored) count even if a later
    chunk fails."""
    people = person_repository.get_people_with_embeddings(session)
    if not people:
        return 0
    rejected = person_repository.get_rejected_matches(session)

    assigned = 0
    pending: list[tuple[int, int]] = []
    unknown: list[int] = []
    photos_in_buffer = 0

    def flush():
        nonlocal assigned, photos_in_buffer
        if pending:
            count = person_repository.bulk_link_faces_to_people(session, pending)
            assigned += count
            if on_committed is not None:
                on_committed(count, 0)
            pending.clear()
        if unknown:
            count = person_repository.auto_ignore_faces(session, unknown)
            if on_committed is not None:
                on_committed(0, count)
            unknown.clear()
        photos_in_buffer = 0

    def media_item_processor(media_item_id: int):
        nonlocal photos_in_buffer
        for face in media_repository.get_faces_for_media_item(session, media_item_id):
            scores = calculate_face_similarity(face, people)
            for person_id in rejected.get(face.id, ()):
                scores.pop(person_id, None)
            if not scores:
                continue
            ranked = sorted(scores, key=scores.__getitem__, reverse=True)
            best = scores[ranked[0]]
            runner_up = scores[ranked[1]] if len(ranked) > 1 else float("-inf")
            decision = decide_match(
                best, runner_up, threshold, always_use_best=assign_multiple_matches)
            if decision.assign:
                pending.append((ranked[0], face.id))
            elif (ignore_unknown and not decision.unclear
                  and looks_like_nobody_known(best, face.media_item.media_type)):
                unknown.append(face.id)
        photos_in_buffer += 1
        if photos_in_buffer >= _FLUSH_SIZE:
            flush()

    progress_reporter.run_with_progress(media_item_ids, media_item_processor)
    flush()  # remaining tail
    return assigned


@task_queue.implements(AUTO_ASSIGN_FACES)
def auto_assign_faces_automation_task(automation_id: int, media_item_ids: list[int], *, task: TaskContext):
    """Assign the faces in `media_item_ids` to their unique strong match. Enqueued by the
    auto_assign_faces system handler when a photo_indexed event fires; the threshold
    is read live from the automation's config. The run is recorded as a Job."""
    with task.session_factory() as session:
        automation = session.get(Automation, automation_id)
        if automation is None:
            return
        # The stored threshold is a 0-100 UI value; scale it to a cosine cutoff on the
        # face model's similarity band, exactly as the face screens do.
        ui_threshold = config_value(automation, _THRESHOLD_FIELD)
        threshold = ui_threshold_to_similarity(ui_threshold)
        assign_multiple_matches = bool(config_value(automation, _ASSIGN_MULTIPLE_MATCHES_FIELD))
        ignore_unknown = bool(config_value(automation, _IGNORE_UNKNOWN_FIELD))
        assigned = ignored = 0

        def retain_counts(newly_assigned: int, newly_ignored: int) -> None:
            nonlocal assigned, ignored
            assigned += newly_assigned
            ignored += newly_ignored

        def work(progress_reporter: ProgressReporter) -> RunOutcome:
            _assign_faces(
                session,
                progress_reporter,
                media_item_ids,
                threshold,
                assign_multiple_matches=assign_multiple_matches,
                ignore_unknown=ignore_unknown,
                on_committed=retain_counts,
            )
            return RunOutcome(
                codes.OUTCOME_ASSIGNED,
                {"faces": assigned, "photos": len(media_item_ids), "ignored": ignored},
                {"threshold": ui_threshold, "cosine": round(threshold, 3),
                 "multiple_matches": assign_multiple_matches,
                 "ignore_unknown": ignore_unknown},
            )

        record_run(session, automation, work, media_item_ids=media_item_ids, job_id=task.id)

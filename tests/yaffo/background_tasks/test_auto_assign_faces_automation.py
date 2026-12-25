"""Unit tests for the auto-assign-faces *system* automation: the clear-winner
logic in _assign_faces and the handler's enqueue/no-op behaviour. The face-similarity
math and repositories are stubbed so the test stays fast and DB-free; what's under
test is the threshold + ambiguity policy and the handler wiring.
"""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from yaffo.tasks.implementations import auto_assign_faces_automation as mod
from yaffo.taskq import TaskContext

pytestmark = pytest.mark.unit


def _patch(monkeypatch, *, faces_by_photo, scores_by_face, people=("p",), rejected=None):
    """Stub the repos + similarity so _assign_faces runs against fixture data, and
    record every (person_id, face_id) the code flushes via bulk_link_faces_to_people."""
    linked: list[tuple[int, int]] = []

    monkeypatch.setattr(mod.person_repository, "get_people_with_embeddings", lambda session: list(people))
    monkeypatch.setattr(
        mod.media_repository, "get_faces_for_media_item",
        lambda session, media_item_id: faces_by_photo.get(media_item_id, []),
    )
    monkeypatch.setattr(mod, "calculate_face_similarity", lambda face, people: scores_by_face[face.id])
    monkeypatch.setattr(mod.person_repository, "get_rejected_matches", lambda session: rejected or {})

    def _bulk_link(session, links):
        linked.extend(links)
        return len(links)

    monkeypatch.setattr(mod.person_repository, "bulk_link_faces_to_people", _bulk_link)
    return linked


def test_assigns_unique_strong_match(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    linked = _patch(
        monkeypatch,
        faces_by_photo={1: [face]},
        scores_by_face={10: {7: 0.97, 8: 0.40}},  # only person 7 clears 0.95
    )
    assigned = mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.95)
    assert assigned == 1
    assert linked == [(7, 10)]
    assert progress_reporter.run_with_progress_calls == [[1]]


def test_ambiguous_match_is_skipped(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    linked = _patch(
        monkeypatch,
        faces_by_photo={1: [face]},
        scores_by_face={10: {7: 0.97, 8: 0.96}},  # two people clear the bar -> ambiguous
    )
    assert mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.95) == 0
    assert linked == []
    assert progress_reporter.run_with_progress_calls == [[1]]


def test_ambiguous_match_can_assign_highest_score(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    linked = _patch(
        monkeypatch,
        faces_by_photo={1: [face]},
        scores_by_face={10: {7: 0.96, 8: 0.98}},  # two people clear the bar -> pick best
    )
    assert mod._assign_faces(
        None,
        progress_reporter,
        media_item_ids=[1],
        threshold=0.95,
        assign_multiple_matches=True,
    ) == 1
    assert linked == [(8, 10)]
    assert progress_reporter.run_with_progress_calls == [[1]]


def test_clear_winner_is_assigned_when_someone_else_also_passes(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    linked = _patch(
        monkeypatch, faces_by_photo={1: [face]}, scores_by_face={10: {7: 0.45, 8: 0.70, 9: 0.40}},
    )
    assert mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.38) == 1
    assert linked == [(8, 10)]


def test_near_tie_is_skipped_when_only_one_passes(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    linked = _patch(monkeypatch, faces_by_photo={1: [face]}, scores_by_face={10: {7: 0.51, 8: 0.49}})
    assert mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.50) == 0
    assert linked == []


def test_no_match_above_threshold_is_skipped(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    _patch(monkeypatch, faces_by_photo={1: [face]}, scores_by_face={10: {7: 0.5}})
    assert mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.95) == 0
    assert progress_reporter.run_with_progress_calls == [[1]]


def test_threshold_is_respected(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    linked = _patch(
        monkeypatch,
        faces_by_photo={1: [face]},
        scores_by_face={10: {7: 0.90}},  # below 0.95 but above a relaxed 0.85
    )
    assert mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.85) == 1
    assert linked == [(7, 10)]
    assert progress_reporter.run_with_progress_calls == [[1]]


def test_no_people_is_noop(monkeypatch, progress_reporter):
    face = SimpleNamespace(id=10)
    _patch(monkeypatch, faces_by_photo={1: [face]}, scores_by_face={10: {}}, people=())
    assert mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.95) == 0
    # No people to match against — the function returns before reporting any progress.
    assert progress_reporter.run_with_progress_calls == []


def test_task_scales_ui_threshold_to_cosine_against_the_band(monkeypatch, progress_reporter):
    """The stored config value is a 0-100 UI threshold; the task must scale it to a
    cosine cutoff against the live similarity band before matching -- not pass the
    raw UI number to _assign_faces."""
    captured = {}

    def session_factory():
        return nullcontext(SimpleNamespace(get=lambda model, _id: SimpleNamespace(id=_id)))

    monkeypatch.setattr(
        mod,
        "config_value",
        lambda automation, field: 50 if field.key == "threshold" else True,
    )  # UI midpoint + assign multiple matches enabled
    monkeypatch.setattr(mod, "record_run", lambda session, automation, work, media_item_ids, job_id: work(progress_reporter))

    def _capture(session, reporter, media_item_ids, threshold, assign_multiple_matches=False, ignore_unknown=False,
                 on_committed=None):
        captured["threshold"] = threshold
        captured["reporter"] = reporter
        captured["assign_multiple_matches"] = assign_multiple_matches
        captured["ignore_unknown"] = ignore_unknown
        return 0

    monkeypatch.setattr(mod, "_assign_faces", _capture)

    mod.auto_assign_faces_automation_task(
        automation_id=1, media_item_ids=[1], task=TaskContext("run", session_factory))

    # 50 is the midpoint of the face model's fixed band: (0.10 + 0.80) / 2
    assert captured["threshold"] == pytest.approx(0.45)
    # record_run hands work the ProgressReporter, which is threaded through to _assign_faces.
    assert captured["reporter"] is progress_reporter
    assert captured["assign_multiple_matches"] is True
    assert captured["ignore_unknown"] is True


@pytest.mark.parametrize("media_type,scores,ignored", [
    ("photo", {7: 0.14, 8: 0.05}, True),
    ("photo", {7: 0.16, 8: 0.05}, False),   # not close, but not nobody: left for the user
    ("video", {7: 0.14, 8: 0.05}, False),   # video faces score lower even for family
    ("video", {7: 0.09, 8: 0.05}, True),
])
def test_ignores_faces_that_look_like_nobody_known(monkeypatch, progress_reporter, media_type, scores, ignored):
    face = SimpleNamespace(id=10, media_item=SimpleNamespace(media_type=media_type))
    linked = _patch(monkeypatch, faces_by_photo={1: [face]}, scores_by_face={10: scores})
    marked, counts = [], []
    monkeypatch.setattr(
        mod.person_repository, "auto_ignore_faces", lambda session, ids: marked.extend(ids) or len(ids))

    mod._assign_faces(None, progress_reporter, [1], 0.45)
    assert marked == []  # off by default

    mod._assign_faces(
        None, progress_reporter, [1], 0.45, ignore_unknown=True, on_committed=lambda *new: counts.append(new))
    assert marked == ([10] if ignored else [])
    assert counts == ([(0, 1)] if ignored else [])
    assert linked == []


def test_low_threshold_match_is_assigned_or_left_rather_than_ignored(monkeypatch, progress_reporter):
    """With a very low threshold a face can pass it and still score under the cutoff."""
    media_item = SimpleNamespace(media_type="photo")
    linked = _patch(
        monkeypatch,
        faces_by_photo={1: [SimpleNamespace(id=10, media_item=media_item), SimpleNamespace(id=11, media_item=media_item)]},
        scores_by_face={10: {7: 0.14, 8: 0.01}, 11: {7: 0.14, 8: 0.13}},
    )
    monkeypatch.setattr(mod.person_repository, "auto_ignore_faces", lambda session, ids: pytest.fail("ignored"))
    assert mod._assign_faces(None, progress_reporter, [1], 0.12, ignore_unknown=True) == 1
    assert linked == [(7, 10)]


@pytest.mark.parametrize("scores, linked_to", [({7: 0.97}, []), ({7: 0.97, 8: 0.7}, [(8, 10)])])
def test_a_person_the_user_said_it_is_not_is_never_the_match(monkeypatch, progress_reporter, scores, linked_to):
    linked = _patch(monkeypatch, faces_by_photo={1: [SimpleNamespace(id=10)]}, scores_by_face={10: scores},
                    rejected={10: {7}})
    mod._assign_faces(None, progress_reporter, media_item_ids=[1], threshold=0.6)
    assert linked == linked_to

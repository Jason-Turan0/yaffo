"""Unit tests for the classify-labels *system* automation: the threshold / top-K
selection in _classify_media_items and the handler's enqueue/no-op behaviour. The CLIP
encoders, image loading, and repositories are stubbed so the test stays fast and
DB-free; what's under test is the labeling policy and the handler wiring.
"""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from PIL import Image

from tests.yaffo.fakes import FakeFfmpeg, FakeLabelModel
from yaffo.lib.db.models import CLASSIFY_LABELS_DEFAULT_THRESHOLD
from yaffo.lib.labeling.image_classifier import get_clip_threshold
from yaffo.lib.media.image import EXIF_ORIENTATION_TAG
from yaffo.lib.model_errors import ModelNotInstalled
from yaffo.tasks.implementations import classify_labels_automation as mod

pytestmark = pytest.mark.unit


def _session():
    """Minimal stand-in: _classify_media_items only calls session.commit() (per photo)."""
    return SimpleNamespace(commit=lambda: None)


def _patch(monkeypatch, *, labels, label_vectors, image_vectors):
    """Stub the repo + encoders so _classify_media_items runs against fixture vectors, and
    record every (media_item_id, assignments) the task flushes via bulk_replace_media_labels.
    Returns that record and the model to pass."""
    written: dict[int, list[tuple[int, float]]] = {}

    label_objs = [SimpleNamespace(id=lid, name=name, effective_prompt=name) for lid, name in labels]
    monkeypatch.setattr(mod.classification_repository, "get_enabled_labels", lambda session: label_objs)
    monkeypatch.setattr(
        mod.media_repository, "get_label_inputs_by_ids",
        lambda session, media_item_ids: {pid: (f"/photos/{pid}.jpg", "photo", None) for pid in media_item_ids},
    )
    monkeypatch.setattr(mod, "upright_image_from_path", lambda path: path)
    monkeypatch.setattr(mod, "image_to_numpy", lambda image: image)

    def _bulk_replace(session, results):
        for media_item_id, assignments in results:
            written[media_item_id] = assignments
        return [media_item_id for media_item_id, _ in results]

    monkeypatch.setattr(mod.classification_repository, "bulk_replace_media_labels", _bulk_replace)
    return written, FakeLabelModel(texts=label_vectors, image=lambda image: image_vectors[str(image)])


def test_keeps_only_labels_at_or_above_threshold(monkeypatch, progress_reporter):
    # label 1 ~ photo (cos 1.0), label 2 orthogonal (cos 0.0)
    written, model = _patch(
        monkeypatch,
        labels=[(1, "dog"), (2, "beach")],
        label_vectors=[[1.0, 0.0], [0.0, 1.0]],
        image_vectors={"/photos/5.jpg": [1.0, 0.0]},
    )
    labeled = mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[5], threshold=0.5, max_labels=5)
    assert labeled == [5]
    assert written[5] == [(1, pytest.approx(1.0))]
    assert progress_reporter.run_with_progress_calls == [[5]]


def test_a_photo_is_labeled_the_right_way_up(monkeypatch, progress_reporter, tmp_path):
    # Stored lying on its side, with the tag that tells viewers to turn it.
    photo = tmp_path / "sideways.jpg"
    exif = Image.Exif()
    exif[EXIF_ORIENTATION_TAG] = 6
    Image.new("RGB", (40, 20)).save(photo, exif=exif)
    load, to_numpy = mod.upright_image_from_path, mod.image_to_numpy
    _, model = _patch(monkeypatch, labels=[(1, "dog")], label_vectors=[[1.0, 0.0]], image_vectors={})
    monkeypatch.setattr(mod, "upright_image_from_path", load)
    monkeypatch.setattr(mod, "image_to_numpy", to_numpy)
    monkeypatch.setattr(
        mod.media_repository, "get_label_inputs_by_ids", lambda session, ids: {5: (str(photo), "photo", None)})
    shapes = []
    monkeypatch.setattr(model, "embed_image", lambda image: shapes.append(image.shape) or [1.0, 0.0])

    mod._classify_media_items(
        _session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[5], threshold=0.5, max_labels=5)

    assert shapes == [(40, 20, 3)]  # height, width: now taller than it is wide


def test_video_labels_aggregate_max_across_frames(monkeypatch, progress_reporter):
    # A video is labeled from its sampled frames: frame A matches label 1, frame B
    # matches label 2; the element-wise max means both labels pass.
    written, model = _patch(
        monkeypatch,
        labels=[(1, "cat"), (2, "dog")],
        label_vectors=[[1.0, 0.0], [0.0, 1.0]],
        image_vectors={"frameA": [1.0, 0.0], "frameB": [0.0, 1.0]},
    )
    monkeypatch.setattr(
        mod.media_repository, "get_label_inputs_by_ids",
        lambda session, ids: {10: ("/v/clip.mov", "video", 6.0)},
    )
    monkeypatch.setattr(mod, "iter_video_frame_arrays", lambda path, duration, ffmpeg: iter(["frameA", "frameB"]))

    labeled = mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[10], threshold=0.5, max_labels=5)
    assert labeled == [10]
    assert {lid for lid, _ in written[10]} == {1, 2}


def test_video_with_no_extractable_frames_is_skipped(monkeypatch, progress_reporter):
    written, model = _patch(
        monkeypatch,
        labels=[(1, "cat")],
        label_vectors=[[1.0, 0.0]],
        image_vectors={},
    )
    monkeypatch.setattr(
        mod.media_repository, "get_label_inputs_by_ids",
        lambda session, ids: {10: ("/v/clip.mov", "video", 6.0)},
    )
    monkeypatch.setattr(mod, "iter_video_frame_arrays", lambda path, duration, ffmpeg: iter([]))  # ffmpeg unavailable

    labeled = mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[10], threshold=0.5, max_labels=5)
    assert labeled == []
    assert 10 not in written  # nothing written, not even an empty assignment


def test_caps_at_max_labels_keeping_highest(monkeypatch, progress_reporter):
    # three labels all clear the threshold; max_labels=2 keeps the two strongest
    v = lambda a, b: [a, b]
    written, model = _patch(
        monkeypatch,
        labels=[(1, "a"), (2, "b"), (3, "c")],
        label_vectors=[v(1.0, 0.0), v(0.96, 0.28), v(0.92, 0.39)],
        image_vectors={"/photos/1.jpg": v(1.0, 0.0)},
    )
    mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[1], threshold=0.5, max_labels=2)
    kept = [lid for lid, _ in written[1]]
    assert kept == [1, 2]  # highest two cosines, in order
    assert progress_reporter.run_with_progress_calls == [[1]]


def test_no_match_clears_labels(monkeypatch, progress_reporter):
    written, model = _patch(
        monkeypatch,
        labels=[(1, "dog")],
        label_vectors=[[1.0, 0.0]],
        image_vectors={"/photos/9.jpg": [0.0, 1.0]},  # orthogonal -> cos 0
    )
    labeled = mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[9], threshold=0.23, max_labels=5)
    assert labeled == []
    assert written[9] == []  # still replaced (wipes any stale labels)
    assert progress_reporter.run_with_progress_calls == [[9]]


def test_no_enabled_labels_is_noop(monkeypatch, progress_reporter):
    written, model = _patch(monkeypatch, labels=[], label_vectors=[], image_vectors={})
    assert mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[1], threshold=0.23, max_labels=5) == []
    assert written == {}
    # No enabled vocabulary — the function returns before reporting any progress.
    assert progress_reporter.run_with_progress_calls == []


def test_missing_clip_model_is_noop(monkeypatch, progress_reporter):
    written, model = _patch(
        monkeypatch,
        labels=[(1, "dog")],
        label_vectors=[[1.0, 0.0]],
        image_vectors={"/photos/2.jpg": [1.0, 0.0]},
    )
    model.error = ModelNotInstalled("clip missing")

    assert mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[2], threshold=0.5, max_labels=5) == []
    assert written == {}
    assert progress_reporter.run_with_progress_calls == []


def test_unreadable_image_is_skipped(monkeypatch, progress_reporter):
    written, model = _patch(
        monkeypatch,
        labels=[(1, "dog")],
        label_vectors=[[1.0, 0.0]],
        image_vectors={"/photos/2.jpg": [1.0, 0.0]},
    )

    def _boom(path):
        raise OSError("corrupt")

    monkeypatch.setattr(mod, "upright_image_from_path", _boom)
    assert mod._classify_media_items(_session(), model, FakeFfmpeg(), progress_reporter, media_item_ids=[2], threshold=0.5, max_labels=5) == []
    assert written == {}  # skipped entirely, not replaced
    assert progress_reporter.run_with_progress_calls == [[2]]


@pytest.mark.parametrize("config, ui_threshold", [
    ({"confidence_threshold": 0}, 0),  # the loosest setting, not "unset"
    ({}, CLASSIFY_LABELS_DEFAULT_THRESHOLD),
])
def test_task_uses_the_saved_threshold_even_at_zero(monkeypatch, progress_reporter, config, ui_threshold):
    used = []
    automation = SimpleNamespace(id=1, config=config)
    task = SimpleNamespace(
        id="run",
        services=SimpleNamespace(labels=None, ffmpeg=None),
        session_factory=lambda: nullcontext(SimpleNamespace(get=lambda _model, _id: automation)),
    )
    monkeypatch.setattr(
        mod, "classify_media_items",
        lambda session, labels, ffmpeg, ids, threshold, *args, **kwargs: used.append(threshold))
    monkeypatch.setattr(mod, "record_run", lambda session, automation, work, *args, **kwargs: work(progress_reporter))

    mod.classify_labels_automation_task(1, [1], task=task)

    assert used == [get_clip_threshold(ui_threshold)]

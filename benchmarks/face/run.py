"""Face detection + recognition benchmark over the verified Yaffo test set.

Usage:
    python run.py [--testset DIR] [--backends a,b] [--limit N] [--refresh] [--json OUT.json]
    python run.py --backends insightface-experiments     # app config + quality/speed variants

The test set (built by build_testset/select_sample.py, labeled with labeler/) holds per-face
boxes and identities for ~800 photos and ~120 videos; see facebench/testset.py for the
load rules and facebench/evaluate.py for exactly what each number means.

Each backend's detections/embeddings are cached under results/cache/<backend>.pkl, so
re-scoring (or changing evaluate.py) doesn't re-run the models; --refresh recomputes.
Backends whose library isn't installed are skipped.
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
import time
from dataclasses import asdict
from pathlib import Path

from facebench.backends import Backend, build_backends
from facebench.evaluate import (
    STRATEGIES,
    DetectionResult,
    RecognitionResult,
    collect_probes,
    evaluate_detection,
    evaluate_recognition,
)
from facebench.frames import frame_rgb
from facebench.imageio import load_rgb
from facebench.testset import DEFAULT_TESTSET, TestSet, load_testset

HERE = Path(__file__).resolve().parent
CACHE_DIR = HERE / "results" / "cache"
CONFIG_KEY = "__config__"


def _units(ts: TestSet, limit: int | None):
    """(cache key, loader) for every image a backend must see: each photo, and each
    video frame that has labeled faces."""
    photos = ts.photos[:limit] if limit else ts.photos
    videos = ts.videos[:limit] if limit else ts.videos
    frames_dir = ts.root / "_cache" / "frames_png"
    units = [(p.id, "photo", lambda p=p: load_rgb(p.path)) for p in photos]
    for v in videos:
        for idx in sorted({f.frame_index for f in v.faces if f.frame_index is not None}):
            units.append((f"{v.id}#f{idx}", "frame",
                          lambda v=v, idx=idx: frame_rgb(v.path, v.id, v.duration_seconds, idx, frames_dir)))
    return photos, videos, units


def analyze_backend(backend: Backend, units, refresh: bool) -> dict:
    """{key: {"boxes", "faces", "detect_ms", "analyze_ms"}}; cached per backend."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{backend.name}.pkl"
    stored = {} if refresh or not path.exists() else pickle.loads(path.read_bytes())
    config = json.loads(json.dumps(backend.config))  # normalized (tuples -> lists)
    if stored.get(CONFIG_KEY, {}) != config:
        if stored:
            print(f"  {backend.name}: config changed, recomputing")
        stored = {}
    cache = {k: v for k, v in stored.items() if k != CONFIG_KEY}
    todo = [u for u in units if u[0] not in cache]
    for n, (key, kind, load) in enumerate(todo, 1):
        try:
            rgb = load()
        except Exception as e:  # noqa: BLE001 - one unreadable file shouldn't end the run
            print(f"  skip {key}: {type(e).__name__}: {e}")
            continue
        t = time.perf_counter()
        boxes = backend.detect(rgb) if kind == "photo" else []
        detect_ms = (time.perf_counter() - t) * 1000
        t = time.perf_counter()
        faces = backend.analyze(rgb) if backend.has_embeddings or kind == "photo" else []
        analyze_ms = (time.perf_counter() - t) * 1000
        cache[key] = {"boxes": boxes, "faces": faces, "detect_ms": detect_ms, "analyze_ms": analyze_ms}
        if n % 50 == 0 or n == len(todo):
            print(f"  {backend.name}: {n}/{len(todo)}", flush=True)
            path.write_bytes(pickle.dumps({**cache, CONFIG_KEY: config}))
    keys = {u[0] for u in units}
    return {k: v for k, v in cache.items() if k in keys}


def _p(x: float) -> str:
    return "   -" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:4.0f}%"


def print_detection(rows: list[DetectionResult]) -> None:
    if not rows:
        return
    r0 = rows[0]
    print(f"\n=== DETECTION  ({r0.photos} photos checked for missed faces, {r0.faces} real faces; IoU >= 0.4)")
    print(f"{'backend':<28}{'recall':>7}{'prec':>7}{'FP':>5}{'ms/photo':>10}   recall by size / who")
    for r in rows:
        size = "  ".join(f"{k.split()[0]} {_p(c.recall).strip()}" for k, c in sorted(r.slices.get("size", {}).items()))
        who = "  ".join(f"{k} {_p(c.recall).strip()}" for k, c in sorted(r.slices.get("who", {}).items()))
        print(f"{r.backend:<28}{_p(r.recall):>7}{_p(r.precision):>7}{r.fp:>5}{r.ms_per_photo:>10.0f}   {size} | {who}")


def print_recognition(rows: list[RecognitionResult], verbose: bool) -> None:
    for kind in ("photo", "video"):
        sub = [r for r in rows if r.kind == kind]
        if not sub:
            continue
        r0 = sub[0]
        print(f"\n=== RECOGNITION: {kind.upper()}S  ({r0.family} family + {r0.strangers} stranger faces; "
              f"gallery from the other split)")
        print(f"{'backend / gallery':<42}{'refs':>6}{'detected':>9}{'rank-1':>8}   at threshold: correct / wrong / missed / stranger-accept")
        for r in sub:
            pts = "   ".join(f"{p.name} {p.threshold:.3f}: {_p(p.correct_rate).strip()}/{_p(p.wrong_rate).strip()}/"
                           f"{_p(p.missed / p.family if p.family else float('nan')).strip()}/{_p(p.stranger_accept_rate).strip()}"
                           for p in r.points)
            print(f"{r.backend + ' / ' + r.strategy:<42}{r.references:>6}{_p(r.detected / r.family if r.family else float('nan')):>9}"
                  f"{_p(r.rank1):>8}   {pts}")
        if verbose:
            for r in sub:
                if r.strategy != "stage_medoid":
                    continue
                ref = r.points[0]
                print(f"\n  {r.backend} {kind}s at {ref.name} {ref.threshold:.3f}, by life stage / person "
                      f"(correct / wrong / missed, n):")
                for label, group in (("stage", r.by_stage), ("person", r.by_person)):
                    print("    " + "   ".join(f"{k} {_p(p.correct_rate).strip()}/{_p(p.wrong_rate).strip()}/"
                                              f"{_p(p.missed / p.family).strip()} n={p.family}"
                                              for k, p in group.items()))
                conf = ref.confusions
                if conf:
                    print("    wrong-person (truth -> predicted): " + ", ".join(f"{a}->{b} {n}" for a, b, n in conf))


def print_calibration(rows: list[RecognitionResult]) -> None:
    sub = [r for r in rows if r.strategy == "stage_medoid"]
    if not sub:
        return
    print("\n=== SCORE CALIBRATION (stage-medoid gallery; feeds SIMILARITY_BANDS / thresholds)")
    print(f"{'backend':<28}{'kind':<7}{'gen p5':>8}{'gen p50':>8}{'gen p95':>8}{'imp p50':>8}{'imp p99':>8}{'imp max':>8}")
    for r in sub:
        c = r.calibration
        print(f"{r.backend:<28}{r.kind:<7}{c['genuine_p5']:>8.3f}{c['genuine_p50']:>8.3f}{c['genuine_p95']:>8.3f}"
              f"{c['impostor_p50']:>8.3f}{c['impostor_p99']:>8.3f}{c['impostor_max']:>8.3f}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Face detection/recognition benchmark")
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    ap.add_argument("--backends", type=str, default=None, help="comma-separated backend names")
    ap.add_argument("--limit", type=int, default=None, help="first N photos and N videos (smoke test)")
    ap.add_argument("--refresh", action="store_true", help="ignore cached detections/embeddings")
    ap.add_argument("--quiet", action="store_true", help="skip per-stage/person breakdowns")
    ap.add_argument("--json", type=Path, default=None, help="write results JSON here")
    args = ap.parse_args()

    ts = load_testset(args.testset)
    photos, videos, units = _units(ts, args.limit)
    print(f"test set: {len(photos)} photos, {len(videos)} videos ({len(units)} images incl. video frames), "
          f"{len(ts.excluded)} excluded")

    backends = build_backends(args.backends.split(",") if args.backends else None)
    det_rows, rec_rows = [], []
    for backend in backends:
        cache = analyze_backend(backend, units, args.refresh)
        boxes = {k: v["boxes"] for k, v in cache.items() if "#" not in k}
        ms = {k: v["detect_ms"] for k, v in cache.items() if "#" not in k}
        det_rows.append(evaluate_detection(backend.name, photos, boxes, ms))
        if backend.has_embeddings:
            analyses = {k: v["faces"] for k, v in cache.items()}
            probes = collect_probes(photos + videos, analyses)
            for kind in ("photo", "video"):
                for strategy in STRATEGIES:
                    rec_rows.append(evaluate_recognition(backend, kind, strategy, probes, probes))
            faces = sum(len(v["faces"]) for v in cache.values())
            total = sum(v["analyze_ms"] for v in cache.values())
            print(f"  {backend.name}: analyze {total / max(1, len(cache)):.0f} ms/image, "
                  f"{total / max(1, faces):.0f} ms/face")

    print_detection(det_rows)
    print_recognition(rec_rows, verbose=not args.quiet)
    print_calibration(rec_rows)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(
            {"detection": [asdict(r) for r in det_rows], "recognition": [asdict(r) for r in rec_rows]},
            indent=2, default=str))
        print(f"\nwrote {args.json}")


if __name__ == "__main__":
    main()

"""Honest video thresholds: pick on one split, score on the other, with bootstrap CIs.

video_tracks.py reports recall at a target precision using a threshold chosen on the
very clips it scores, which flatters every config. Here, per config and target precision:

  1. pick the threshold on the DEV clips (highest recall whose precision >= target),
  2. apply it unchanged to the TEST clips, and the reverse (test -> dev),
  3. pool the two held-out halves (every clip is scored once, by a threshold it never saw),
  4. bootstrap clips (resample with replacement) for 95% CIs on precision and recall,
     and a paired CI on each config's recall minus the app's today.

The fixed app threshold (0.485, tuned on an earlier benchmark, not this set) is also
scored with CIs. Clip-level scoring as in video_tracks.py.

Usage:
    ./venv/bin/python video_thresholds.py [--testset DIR] [--boot 2000]
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from facebench.testset import DEFAULT_TESTSET, load_testset
from video_tracks import GROUPINGS, clip_metrics, gallery_for, prepare, track_match

TARGETS = (0.95, 0.99)
APP_THRESHOLD = 0.485
# (label, pack, grouping, cutoff, match)
CONFIGS = [
    ("buffalo_l  app/best (today)", "buffalo_l", "app", 0.5, "best"),
    ("buffalo_l  app/mean", "buffalo_l", "app", 0.5, "mean"),
    ("buffalo_l  app/max", "buffalo_l", "app", 0.5, "max"),
    ("buffalo_l  per-face", "buffalo_l", "none", 0.0, "best"),
    ("antelopev2 app/best", "antelopev2", "app", 0.5, "best"),
    ("antelopev2 app/mean", "antelopev2", "app", 0.5, "mean"),
    ("antelopev2 app/max", "antelopev2", "app", 0.5, "max"),
    ("antelopev2 app@0.4/mean", "antelopev2", "app", 0.4, "mean"),
    ("antelopev2 per-face", "antelopev2", "none", 0.0, "best"),
]
BASELINE = CONFIGS[0][0]


def pick_threshold(results, target: float) -> float:
    """Highest-recall threshold whose precision >= target (ties -> higher threshold)."""
    best_t, best_rec = float("inf"), -1.0
    for t in sorted({s for _, ms in results for _, s in ms}):
        prec, rec, *_ = clip_metrics(results, t)
        if prec >= target and rec >= best_rec:
            best_t, best_rec = t, rec
    return best_t


def per_clip_counts(results, t: float) -> np.ndarray:
    """[n_clips, 3] tp/fp/fn per clip at threshold t."""
    out = []
    for truth, matches in results:
        listed = {p for p, s in matches if s >= t}
        out.append((len(listed & truth), len(listed - truth), len(truth - listed)))
    return np.array(out, dtype=float)


def prec_rec(counts: np.ndarray) -> tuple[float, float]:
    tp, fp, fn = counts.sum(axis=0)
    return (tp / (tp + fp) if tp + fp else 1.0), (tp / (tp + fn) if tp + fn else float("nan"))


def boot(counts: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """[B, 2] precision/recall per bootstrap resample (idx: [B, n_clips])."""
    s = counts[idx].sum(axis=1)  # [B, 3]
    tp, fp, fn = s[:, 0], s[:, 1], s[:, 2]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.stack([np.where(tp + fp > 0, tp / (tp + fp), 1.0), tp / (tp + fn)], axis=1)


def ci(x: np.ndarray) -> str:
    lo, hi = np.nanpercentile(x, [2.5, 97.5])
    return f"[{lo * 100:3.0f},{hi * 100:3.0f}]"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    ap.add_argument("--gallery", default="stage_medoid")
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=20261111)
    args = ap.parse_args()

    ts = load_testset(args.testset)
    prepared = {pack: prepare(ts, pack, args.gallery) for pack in {c[1] for c in CONFIGS}}
    videos = [v for v, *_ in prepared["buffalo_l"][0]]
    is_dev = np.array([v.split == "dev" for v in videos])
    n = len(videos)
    rng = np.random.default_rng(args.seed)
    idx = rng.integers(0, n, size=(args.boot, n))

    # Per config: clip results in a fixed clip order (same order for every pack).
    results = {}
    for label, pack, gname, cutoff, how in CONFIGS:
        clips, galleries = prepared[pack]
        results[label] = [(v.present, [track_match(t, gallery_for(v, galleries), how)
                                       for t in GROUPINGS[gname](dets, cutoff)])
                          for v, dets, _ in clips]

    print(f"\n{n} clips ({is_dev.sum()} dev / {(~is_dev).sum()} test), "
          f"{sum(len(v.present) for v in videos)} person-appearances; "
          f"{args.boot} bootstrap resamples of clips; 95% CIs in brackets\n")

    sections = [("FIXED app threshold 0.485 (not tuned on this set)", None)] + \
               [(f"HONEST target precision {int(t * 100)}%: threshold picked on one split, scored on the other", t)
                for t in TARGETS]
    for title, target in sections:
        print(f"=== {title}")
        print(f"  {'config':<26}{'thresholds dev->test / test->dev':>34}   {'precision':>14}   {'recall':>14}"
              f"   {'wrong':>5} {'missed':>6}   recall vs today")
        counts_by = {}
        for label, *_ in CONFIGS:
            res = results[label]
            if target is None:
                counts = per_clip_counts(res, APP_THRESHOLD)
                thr = f"{APP_THRESHOLD:.3f}"
            else:
                dev_res = [r for r, d in zip(res, is_dev) if d]
                test_res = [r for r, d in zip(res, is_dev) if not d]
                t_dt, t_td = pick_threshold(dev_res, target), pick_threshold(test_res, target)
                counts = np.zeros((n, 3))
                counts[~is_dev] = per_clip_counts(test_res, t_dt)
                counts[is_dev] = per_clip_counts(dev_res, t_td)
                thr = f"{t_dt:.3f} / {t_td:.3f}"
            counts_by[label] = counts
            p, r = prec_rec(counts)
            b = boot(counts, idx)
            tp, fp, fn = counts.sum(axis=0)
            if label == BASELINE:
                diff = "      -"
            else:
                d = b[:, 1] - boot(counts_by[BASELINE], idx)[:, 1]
                lo, hi = np.nanpercentile(d, [2.5, 97.5])
                diff = f"{(r - prec_rec(counts_by[BASELINE])[1]) * 100:+4.0f} [{lo * 100:+3.0f},{hi * 100:+3.0f}]"
            print(f"  {label:<26}{thr:>34}   {p * 100:4.0f}% {ci(b[:, 0])}   {r * 100:4.0f}% {ci(b[:, 1])}"
                  f"   {int(fp):>5} {int(fn):>6}   {diff}")
        print()
    print("recall vs today: recall minus 'buffalo_l app/best (today)', paired over the same resampled clips.")
    print("A CI that excludes 0 means the difference is unlikely to be luck of which clips were sampled.")


if __name__ == "__main__":
    main()

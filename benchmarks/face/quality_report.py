"""Which cheap per-face signals identify very low-confidence faces?

Uses the if-l-quality cache (the app's InsightFace config plus face_quality() signals;
run `./venv/bin/python run.py --backends if-l-quality` first) and the verified labels.
Two questions, answered separately for photos and video frames:

  NOT A FACE   labeled not_a_face (statue, painting, animal, object, ...) vs real faces
  UNRELIABLE   a family face the recognizer can't place: scored against the app-style
               gallery (one medoid per life stage, enrolled from the other split), it's
               unreliable when the best match is someone else or its true person scores
               below the plausible-match threshold (0.35)

Per signal: AUC (0.5 = useless, 1.0 = perfect; the direction is chosen per signal and
shown), and what dropping the lowest-quality 5/10/20% of faces would catch vs cost.
A combined score (logistic regression on all signals, trained on dev, scored on test)
shows how far the signals go together.

Usage:
    ./venv/bin/python quality_report.py [--testset DIR]
"""
from __future__ import annotations

import argparse
import math
import pickle
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from facebench.backends import quality_backend
from facebench.evaluate import Probe, build_gallery, match, score_probes
from facebench.testset import DEFAULT_TESTSET, NOT_A_FACE, STRANGER, load_testset

HERE = Path(__file__).resolve().parent
PLAUSIBLE = 0.35
DROP_FRACTIONS = (0.05, 0.10, 0.20)
# Heavy-tailed signals compared on a log scale in the combined model.
LOG_SIGNALS = {"min_side", "sharpness"}


@dataclass
class Row:
    item_id: str
    kind: str
    split: str
    identity: str
    life_stage: str
    q: dict
    embedding: np.ndarray
    unreliable: bool | None = None   # family faces only


def collect_rows(ts, cache: dict) -> list[Row]:
    rows = []
    for item in ts.photos + ts.videos:
        groups: dict[str, list] = defaultdict(list)
        for f in item.faces:
            groups[item.id if item.kind == "photo" else f"{item.id}#f{f.frame_index}"].append(f)
        for key, labeled in groups.items():
            faces = cache.get(key, {}).get("faces", [])
            m = match([f.box for f in faces], [f.box for f in labeled])
            for gi, lf in enumerate(labeled):
                if gi in m and faces[m[gi]].quality:
                    det = faces[m[gi]]
                    rows.append(Row(item.id, item.kind, item.split, lf.identity, lf.life_stage,
                                    det.quality, det.embedding))
    return rows


def label_unreliable(rows: list[Row]) -> None:
    """Score family faces against an app-style gallery built from the other split."""
    probes = [Probe(r.item_id, r.kind, r.split, r.identity, r.life_stage, r.embedding)
              for r in rows if r.identity != NOT_A_FACE and r.identity != "unsure"]
    by_probe = {id(p): r for p, r in zip(probes, [r for r in rows if r.identity not in (NOT_A_FACE, "unsure")])}
    for probe_split, enroll_split in (("test", "dev"), ("dev", "test")):
        gallery = build_gallery([p for p in probes if p.split == enroll_split], "stage_medoid")
        targets = [p for p in probes if p.split == probe_split and p.identity != STRANGER]
        for s in score_probes(targets, gallery, "cosine"):
            r = by_probe[id(s.probe)]
            r.unreliable = s.best_person != s.probe.identity or (s.truth_score or -1.0) < PLAUSIBLE


def auc(pos: np.ndarray, neg: np.ndarray) -> float:
    """P(score of a random positive > a random negative), ties half (Mann-Whitney)."""
    if not len(pos) or not len(neg):
        return float("nan")
    allv = np.concatenate([pos, neg])
    order = allv.argsort(kind="mergesort")
    ranks = np.empty(len(allv))
    sorted_v = allv[order]
    i = 0
    while i < len(allv):  # average ranks over ties
        j = i
        while j + 1 < len(allv) and sorted_v[j + 1] == sorted_v[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2 + 1
        i = j + 1
    return (ranks[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def oriented(values: np.ndarray, bad: np.ndarray) -> tuple[np.ndarray, str, float]:
    """Return a 'lowness' score where higher means more likely bad, plus direction/AUC."""
    a = auc(values[bad], values[~bad])
    return (values, "high=bad", a) if a >= 0.5 else (-values, "low=bad", 1 - a)


def drop_table(lowness: np.ndarray, bad: np.ndarray, good_mask: np.ndarray) -> str:
    cells = []
    for frac in DROP_FRACTIONS:
        k = max(1, int(round(frac * len(lowness))))
        dropped = np.zeros(len(lowness), dtype=bool)
        dropped[np.argsort(-lowness, kind="mergesort")[:k]] = True
        caught = (dropped & bad).sum() / max(1, bad.sum())
        cost = (dropped & good_mask).sum() / max(1, good_mask.sum())
        cells.append(f"{int(frac * 100):>2}%: {caught * 100:3.0f}%/{cost * 100:2.0f}%")
    return "   ".join(cells)


def features(rows: list[Row], names: list[str]) -> np.ndarray:
    cols = []
    for n in names:
        v = np.array([r.q[n] for r in rows], dtype=np.float64)
        cols.append(np.log1p(np.maximum(v, 0)) if n in LOG_SIGNALS else v)
    return np.stack(cols, axis=1)


def logistic(x: np.ndarray, y: np.ndarray, iters: int = 3000, lr: float = 0.1, l2: float = 1e-3):
    mu, sd = x.mean(axis=0), x.std(axis=0) + 1e-9
    z = (x - mu) / sd
    w, b = np.zeros(z.shape[1]), 0.0
    pos = max(1, y.sum())
    weight = np.where(y == 1, len(y) / (2 * pos), len(y) / (2 * max(1, len(y) - pos)))  # class balance
    for _ in range(iters):
        p = 1 / (1 + np.exp(-(z @ w + b)))
        g = (p - y) * weight
        w -= lr * (z.T @ g / len(y) + l2 * w)
        b -= lr * g.mean()
    return lambda xn: ((xn - mu) / sd) @ w + b, dict(zip(range(len(w)), w))


def report(title: str, rows: list[Row], bad: np.ndarray, good: np.ndarray, names: list[str]) -> None:
    print(f"\n=== {title}  ({bad.sum()} bad vs {good.sum()} good)")
    if bad.sum() < 3:
        print("  too few bad examples to rank signals")
        return
    print(f"  {'signal':<16}{'AUC':>6}  {'direction':<9}  drop lowest X% of faces: catches bad / costs good")
    ranked = []
    for n in names:
        v = np.array([r.q[n] for r in rows], dtype=np.float64)
        low, direction, a = oriented(v, bad)
        ranked.append((a, n, direction, drop_table(low, bad, good)))
    for a, n, direction, table in sorted(ranked, reverse=True):
        print(f"  {n:<16}{a:>6.3f}  {direction:<9}  {table}")

    dev = np.array([r.split == "dev" for r in rows])
    if bad[dev].sum() >= 3 and bad[~dev].sum() >= 3:
        x = features(rows, names)
        score_fn, weights = logistic(x[dev], bad[dev].astype(float))
        test_scores = score_fn(x[~dev])
        a = auc(test_scores[bad[~dev]], test_scores[~bad[~dev]])
        print(f"  {'COMBINED (test)':<16}{a:>6.3f}  {'':<9}  {drop_table(test_scores, bad[~dev], good[~dev])}")
        top = sorted(weights.items(), key=lambda kv: -abs(kv[1]))[:4]
        print("    strongest weights (standardized; + means more likely bad): "
              + ", ".join(f"{names[i]} {w:+.2f}" for i, w in top))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    args = ap.parse_args()
    backend = quality_backend()
    path = HERE / "results" / "cache" / f"{backend.name}.pkl"
    if not path.exists():
        raise SystemExit(f"no {path}; run ./venv/bin/python run.py --backends {backend.name} first")
    cache = pickle.loads(path.read_bytes())
    ts = load_testset(args.testset)
    rows = collect_rows(ts, cache)
    label_unreliable(rows)
    names = sorted(rows[0].q) if rows else []
    print(f"{len(rows)} labeled faces matched to a detection with quality signals")

    for kind in ("photo", "video"):
        sub = [r for r in rows if r.kind == kind and r.identity != "unsure"]
        is_nonface = np.array([r.identity == NOT_A_FACE for r in sub])
        report(f"{kind.upper()}S: NOT A FACE vs real faces", sub, is_nonface, ~is_nonface, names)

        fam = [r for r in sub if r.unreliable is not None]
        unrel = np.array([bool(r.unreliable) for r in fam])
        report(f"{kind.upper()}S: UNRELIABLE family faces vs recognized ones", fam, unrel, ~unrel, names)

    fam = [r for r in rows if r.unreliable is not None]
    print("\n=== typical values (median) for recognized vs unreliable family faces")
    for n in names:
        good = [r.q[n] for r in fam if not r.unreliable]
        bad = [r.q[n] for r in fam if r.unreliable]
        print(f"  {n:<16} recognized {np.median(good):>9.3f}   unreliable {np.median(bad) if bad else math.nan:>9.3f}")


if __name__ == "__main__":
    main()

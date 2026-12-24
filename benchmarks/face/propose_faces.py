"""Write proposals.json: detections a backend made that match no labeled face.

On photos the reviewer checked for missed faces, every detection should match a
labeled box; one that doesn't is either a face the labels are missing or a false
positive. The labeler shows these as proposed faces to accept (pick who) or reject
(x / a), and the photo counts as unreviewed until each is decided.

Runs merge: proposals from several backends accumulate in one file (each box records
which backend proposed it; near-duplicates of an existing proposal are skipped), and
already-decided proposals stay resolved because the labeler hides any proposal that
overlaps a saved face.

Usage:
    ./venv/bin/python propose_faces.py [--backend insightface-scrfd-arcface] [--testset DIR]
"""
from __future__ import annotations

import argparse
import json
import pickle
from pathlib import Path

from facebench.backends import Box
from facebench.evaluate import match
from facebench.testset import DEFAULT_TESTSET, load_testset

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", default="insightface-scrfd-arcface")
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    args = ap.parse_args()

    out = args.testset / "proposals.json"
    existing = json.loads(out.read_text())["items"] if out.exists() else {}
    cache = pickle.loads((HERE / "results" / "cache" / f"{args.backend}.pkl").read_bytes())
    ts = load_testset(args.testset)
    proposals: dict[str, list[dict]] = {k: list(v) for k, v in existing.items()}
    added = 0
    for item in ts.photos:
        if not item.missed_faces_checked or item.id not in cache:
            continue
        preds = cache[item.id]["boxes"]
        matched = set(match(preds, [f.box for f in item.faces]).values())
        known = [Box(b["left"], b["top"], b["right"], b["bottom"]) for b in proposals.get(item.id, [])]
        for i, p in enumerate(preds):
            if i in matched or any(_iou(p, k) >= 0.4 for k in known):
                continue
            proposals.setdefault(item.id, []).append(
                {"top": round(p.y1), "right": round(p.x2), "bottom": round(p.y2), "left": round(p.x1),
                 "backend": args.backend})
            known.append(p)
            added += 1

    out.write_text(json.dumps({"items": proposals}, indent=1))
    print(f"added {added} proposed faces from {args.backend}; "
          f"{sum(map(len, proposals.values()))} total on {len(proposals)} photos -> {out}")


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a.x2, b.x2) - max(a.x1, b.x1))
    iy = max(0.0, min(a.y2, b.y2) - max(a.y1, b.y1))
    inter = ix * iy
    union = a.area + b.area - inter
    return inter / union if union else 0.0


if __name__ == "__main__":
    main()

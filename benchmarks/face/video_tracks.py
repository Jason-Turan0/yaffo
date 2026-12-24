"""Frame-combining experiment: does matching a whole per-clip track beat matching one crop?

For every test video, faces are detected on *all* the frames the app samples (one every
3s, capped at 20), not just the frames production kept. Then, with no labels:

  1. GROUP faces into per-person tracks within the clip
       app           exact copy of yaffo/lib/indexing/index_video.py _dedup_faces: greedy, a face
                     joins the cluster whose current representative it's most similar to
                     (cosine >= 0.5); the representative swaps to the best-quality crop
       app+frame     same, but every member is kept, a face is compared to its closest
                     member, and a track may never hold two faces from the same frame
                     (two faces in one frame are different people)
       none          no grouping: every face is matched on its own
  2. MATCH each track to a person
       best          the app today: only the highest-quality crop's embedding
                     (quality = det_score x min side x sharpness, as the app ranks crops)
       mean          average of the track's embeddings, re-normalized
       weighted      sum of raw embeddings (= each frame weighted by its embedding norm)
       max           the best single-frame match anywhere in the track

Scored at the clip level -- which people does the app list for this video? -- against the
people your face labels put in each clip. The gallery is enrolled from the other split
(as in run.py). Also reports how often a track merged two labeled people.

--dedup sweeps the grouping cutoff (the app uses 0.5); --pack antelopev2 swaps the
recognizer (its scores run on a different scale, so read recall@precision, not the
fixed 0.485/0.35 columns).

Usage:
    ./venv/bin/python video_tracks.py [--testset DIR] [--gallery stage_medoid] [--dedup 0.3,0.4,0.5] [--pack antelopev2]
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from facebench.backends import Face, quality_backend
from facebench.evaluate import build_gallery, collect_probes, match
from facebench.frames import frame_rgb, sample_offsets
from facebench.imageio import load_rgb
from facebench.testset import DEFAULT_TESTSET, load_testset
from run import analyze_backend

MIN_SIDE_PX = 50          # yaffo/lib/indexing/index_video.py _FACE_MIN_SIZE_PX
DEDUP_SIMILARITY = 0.5    # _FACE_DEDUP_SIMILARITY
THRESHOLDS = {"auto-assign": 0.485, "plausible": 0.35}
TARGET_PRECISIONS = (0.95, 0.99)


@dataclass
class Det:
    frame: int
    face: Face

    @property
    def emb(self) -> np.ndarray:
        return self.face.embedding

    @property
    def quality(self) -> float:  # the app's crop-ranking heuristic
        q = self.face.quality
        return q["det_score"] * q["min_side"] * q["sharpness"]


@dataclass
class Track:
    members: list[Det] = field(default_factory=list)
    rep: Det | None = None   # app grouping: the current best-quality representative


# --------------------------------------------------------------------------- #
# Grouping
# --------------------------------------------------------------------------- #
def group_app(dets: list[Det], cutoff: float = DEDUP_SIMILARITY) -> list[Track]:
    tracks: list[Track] = []
    for d in dets:
        sims = [float(np.dot(d.emb, t.rep.emb)) for t in tracks]
        i = int(np.argmax(sims)) if sims else -1
        if i >= 0 and sims[i] >= cutoff:
            tracks[i].members.append(d)
            if d.quality > tracks[i].rep.quality:
                tracks[i].rep = d
        else:
            tracks.append(Track([d], d))
    return tracks


def group_app_frame(dets: list[Det], cutoff: float = DEDUP_SIMILARITY) -> list[Track]:
    tracks: list[Track] = []
    for d in dets:
        best_i, best_sim = -1, -1.0
        for i, t in enumerate(tracks):
            if any(m.frame == d.frame for m in t.members):
                continue  # same frame => different person
            sim = max(float(np.dot(d.emb, m.emb)) for m in t.members)
            if sim > best_sim:
                best_i, best_sim = i, sim
        if best_i >= 0 and best_sim >= cutoff:
            tracks[best_i].members.append(d)
        else:
            tracks.append(Track([d]))
    for t in tracks:
        t.rep = max(t.members, key=lambda m: m.quality)
    return tracks


def group_none(dets: list[Det], cutoff: float = 0.0) -> list[Track]:
    return [Track([d], d) for d in dets]


GROUPINGS = {"app": group_app, "app+frame": group_app_frame, "none": group_none}


# --------------------------------------------------------------------------- #
# Matching a track
# --------------------------------------------------------------------------- #
def person_scores(emb: np.ndarray, gallery: dict[str, np.ndarray]) -> dict[str, float]:
    return {p: float((refs * emb).sum(axis=1).max()) for p, refs in gallery.items()}


def track_match(track: Track, gallery: dict[str, np.ndarray], how: str) -> tuple[str, float]:
    if how == "max":
        best = ("", -1.0)
        for m in track.members:
            p, s = max(person_scores(m.emb, gallery).items(), key=lambda kv: kv[1])
            if s > best[1]:
                best = (p, s)
        return best
    if how == "best":
        emb = track.rep.emb
    else:
        mat = np.stack([m.emb for m in track.members])
        if how == "weighted":
            mat = mat * np.array([m.face.quality["embedding_norm"] for m in track.members])[:, None]
        emb = mat.sum(axis=0)
        emb = emb / (np.linalg.norm(emb) or 1.0)
    return max(person_scores(emb, gallery).items(), key=lambda kv: kv[1])


# --------------------------------------------------------------------------- #
def clip_metrics(results: list[tuple[set[str], list[tuple[str, float]]]], t: float) -> tuple[float, float, int, int, int]:
    """results: per clip (truth people, [(best person, score) per track]) -> precision,
    recall, found, wrongly listed, missed at threshold t."""
    tp = fp = fn = 0
    for truth, matches in results:
        listed = {p for p, s in matches if s >= t}
        tp += len(listed & truth)
        fp += len(listed - truth)
        fn += len(truth - listed)
    return (tp / (tp + fp) if tp + fp else float("nan"), tp / (tp + fn) if tp + fn else float("nan"), tp, fp, fn)


def recall_at_precision(results, target: float) -> tuple[float, float]:
    best = (float("nan"), float("nan"))
    for t in sorted({s for _, ms in results for _, s in ms}):
        prec, rec, *_ = clip_metrics(results, t)
        if prec >= target and (np.isnan(best[1]) or rec > best[1]):
            best = (t, rec)
    return best


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testset", type=Path, default=DEFAULT_TESTSET)
    ap.add_argument("--gallery", default="stage_medoid")
    ap.add_argument("--dedup", default=str(DEDUP_SIMILARITY),
                    help="comma-separated grouping cutoffs to sweep (app: 0.5)")
    ap.add_argument("--pack", default="buffalo_l", choices=("buffalo_l", "antelopev2"))
    ap.add_argument("--matches", default="best,mean,weighted,max")
    args = ap.parse_args()
    cutoffs = [float(c) for c in args.dedup.split(",")]
    hows = tuple(args.matches.split(","))

    ts = load_testset(args.testset)
    clips, galleries = prepare(ts, args.pack, args.gallery)

    print(f"\n=== CLIP LEVEL: which people are listed for each video  (recognizer: {args.pack}, gallery: {args.gallery}, from the other split)")
    print(f"truth: {sum(len(v.present) for v, *_ in clips)} person-appearances in {len(clips)} clips\n")
    header = (f"{'grouping / match':<28}{'tracks':>7}{'merged':>7}   "
              + "   ".join(f"{name} {t:.3f}: prec/recall (wrong, missed)" for name, t in THRESHOLDS.items())
              + "   " + "   ".join(f"recall@{int(p * 100)}%prec" for p in TARGET_PRECISIONS))
    print(header)
    runs = [(gname, c) for gname in GROUPINGS if gname != "none" for c in cutoffs] + [("none", 0.0)]
    for gname, cutoff in runs:
        gfn = GROUPINGS[gname]
        tracks_by_clip = [(v, gfn(dets, cutoff), labeled) for v, dets, labeled in clips]
        n_tracks = sum(len(tr) for _, tr, _ in tracks_by_clip)
        merged = sum(1 for _, tr, labeled in tracks_by_clip for t in tr
                     if len({labeled[id(m)] for m in t.members if id(m) in labeled}) > 1)
        for how in (hows if gname != "none" else ("best",)):
            results = []
            for v, tracks, _ in tracks_by_clip:
                gallery = gallery_for(v, galleries)
                results.append((v.present, [track_match(t, gallery, how) for t in tracks]))
            cells = []
            for name, t in THRESHOLDS.items():
                prec, rec, tp, fp, fn = clip_metrics(results, t)
                cells.append(f"{name} {t:.3f}: {prec * 100:3.0f}%/{rec * 100:3.0f}% ({fp:>2}, {fn:>2})        ")
            for target in TARGET_PRECISIONS:
                thr, rec = recall_at_precision(results, target)
                cells.append(f"{rec * 100:5.0f}% @{thr:.2f}  " if not np.isnan(rec) else "    -          ")
            label = "per-face (no grouping)" if gname == "none" else f"{gname} @{cutoff:.2f} / {how}"
            print(f"{label:<28}{n_tracks:>7}{merged:>7}   " + "".join(cells))
    print("\nmerged = tracks holding faces labeled as two different people (only checkable on labeled frames).")
    print("'app @0.50 / best' is what the app does today.")


def prepare(ts, pack: str, gallery_strategy: str):
    """Analyze every sampled frame (cached) -> per clip (video, detections, {id(det): labeled
    identity}), and per-split galleries enrolled from photos + labeled frames."""
    backend = quality_backend(pack)
    frames_dir = ts.root / "_cache" / "frames_png"
    units = [(f"{v.id}#f{i}", "frame",
              lambda v=v, i=i: frame_rgb(v.path, v.id, v.duration_seconds, i, frames_dir))
             for v in ts.videos for i in range(len(sample_offsets(v.duration_seconds)))]
    print(f"{len(ts.videos)} videos, {len(units)} sampled frames")
    backend.load()
    cache = analyze_backend(backend, units + _photo_units(ts), refresh=False)

    analyses = {k: v["faces"] for k, v in cache.items()}
    probes = collect_probes(ts.photos + ts.videos, analyses)
    galleries = {split: build_gallery([p for p in probes if p.split == split], gallery_strategy)
                 for split in ("dev", "test")}

    # Per clip: all detections (app's min-size filter), and labeled identities where known.
    clips = []
    for v in ts.videos:
        dets, labeled = [], {}
        for i in range(len(sample_offsets(v.duration_seconds))):
            faces = [f for f in cache.get(f"{v.id}#f{i}", {}).get("faces", [])
                     if f.quality and f.quality["min_side"] >= MIN_SIDE_PX]
            frame_dets = [Det(i, f) for f in faces]
            dets += frame_dets
            lab = [lf for lf in v.faces if lf.frame_index == i and lf.is_person]
            for gi, pi in match([d.face.box for d in frame_dets], [lf.box for lf in lab]).items():
                labeled[id(frame_dets[pi])] = lab[gi].identity
        clips.append((v, dets, labeled))
    return clips, galleries


def gallery_for(v, galleries):
    """A clip is matched against the gallery enrolled from the other split."""
    return galleries["dev" if v.split == "test" else "test"]


def _photo_units(ts):
    """Photos are already cached for if-l-quality (run.py); list them so analyze_backend
    returns them, without forcing a recompute."""
    return [(p.id, "photo", lambda p=p: load_rgb(p.path)) for p in ts.photos]


if __name__ == "__main__":
    main()

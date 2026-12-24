"""Score a backend's detections and embeddings against the verified test set.

Detection (photos the reviewer checked for missed faces):
  Predicted boxes are matched one-to-one to labeled boxes by IoU (greedy, highest
  first, >= IOU_MATCH). A real face (person or stranger) left unmatched is a miss; a
  prediction matching a "not a face" box, or nothing at all, is a false positive;
  "unsure" faces are ignored either way. Caveat: labeled boxes started as buffalo_l
  detections, so box geometry favors SCRFD -- hence the loose IoU.

Recognition (photos and video frames, scored separately):
  The app's question -- which of the known people is this face, or nobody? Each
  labeled person/stranger face is a probe; its embedding is the backend's embedding
  of the detection matched to it (no match = the pipeline never saw it = a miss). The
  gallery is built from the *other* split's labeled faces, both directions, so no face
  is ever scored against itself. A probe's prediction is its best-scoring person; it's
  accepted when that score clears the threshold.
    correct  family face, accepted, right person
    wrong    family face, accepted, wrong person (the costly error)
    missed   family face, not accepted (or not detected)
    stranger false accept: stranger face accepted as someone
  Reported at the backend's app thresholds, plus an oracle threshold (the lowest
  allowing <= 1% of probes to be wrong-person or stranger accepts) so differently
  calibrated models compare fairly, plus threshold-free rank-1.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np

from facebench.backends import Backend, Box, Face, score
from facebench.testset import NOT_A_FACE, STRANGER, UNSURE, Box as GtBox, TestItem

IOU_MATCH = 0.4
ORACLE_ERROR = 0.01
SIZE_BUCKETS = [(60, "tiny <60px"), (120, "small 60-120px"), (10**9, "large >=120px")]


# --------------------------------------------------------------------------- #
# Matching
# --------------------------------------------------------------------------- #
def iou(p: Box, g: GtBox) -> float:
    ix = max(0.0, min(p.x2, g.right) - max(p.x1, g.left))
    iy = max(0.0, min(p.y2, g.bottom) - max(p.y1, g.top))
    inter = ix * iy
    union = p.area + (g.right - g.left) * (g.bottom - g.top) - inter
    return inter / union if union > 0 else 0.0


def match(preds: list[Box], gts: list[GtBox]) -> dict[int, int]:
    """gt index -> pred index, one-to-one, greedy by IoU."""
    pairs = sorted(((iou(p, g), pi, gi) for pi, p in enumerate(preds) for gi, g in enumerate(gts)), reverse=True)
    used_p, out = set(), {}
    for v, pi, gi in pairs:
        if v < IOU_MATCH:
            break
        if pi in used_p or gi in out:
            continue
        used_p.add(pi)
        out[gi] = pi
    return out


def size_bucket(b: GtBox) -> str:
    h = b.bottom - b.top
    return next(name for hi, name in SIZE_BUCKETS if h < hi)


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #
@dataclass
class Counts:
    tp: int = 0
    fn: int = 0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else float("nan")


@dataclass
class DetectionResult:
    backend: str
    photos: int
    faces: int
    tp: int
    fn: int
    fp: int
    fp_labeled_nonface: int
    ms_per_photo: float
    slices: dict[str, dict[str, Counts]]

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else float("nan")

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else float("nan")


def evaluate_detection(backend: str, photos: list[TestItem], boxes: dict[str, list[Box]],
                       ms: dict[str, float]) -> DetectionResult:
    tp = fn = fp = fp_nonface = 0
    slices: dict[str, dict[str, Counts]] = defaultdict(lambda: defaultdict(Counts))
    used = [p for p in photos if p.missed_faces_checked and p.id in boxes]
    for item in used:
        preds = boxes[item.id]
        labeled = item.faces
        m = match(preds, [f.box for f in labeled])
        matched_preds = set(m.values())
        for gi, f in enumerate(labeled):
            hit = gi in m
            if f.identity == UNSURE:
                continue
            if f.identity == NOT_A_FACE:
                fp_nonface += hit
                continue
            keys = [("size", size_bucket(f.box)), ("who", "family" if f.is_person else "stranger"),
                    ("stage", f.life_stage or "stranger")] + [("flag", fl) for fl in f.flags]
            if hit:
                tp += 1
            else:
                fn += 1
            for dim, val in keys:
                c = slices[dim][val]
                if hit:
                    c.tp += 1
                else:
                    c.fn += 1
        fp += sum(1 for pi in range(len(preds)) if pi not in matched_preds)
    fp += fp_nonface
    return DetectionResult(
        backend=backend, photos=len(used), faces=tp + fn, tp=tp, fn=fn, fp=fp,
        fp_labeled_nonface=fp_nonface,
        ms_per_photo=sum(ms[i.id] for i in used) / len(used) if used else 0.0,
        slices={k: dict(v) for k, v in slices.items()},
    )


# --------------------------------------------------------------------------- #
# Recognition
# --------------------------------------------------------------------------- #
@dataclass
class Probe:
    item_id: str
    kind: str
    split: str
    identity: str            # person name or STRANGER
    life_stage: str
    embedding: np.ndarray | None


def collect_probes(items: list[TestItem], analyses: dict[str, list[Face]]) -> list[Probe]:
    """One probe per labeled person/stranger face, with the embedding of the backend
    detection matched to it. Video faces are matched within their own frame."""
    probes = []
    for item in items:
        groups: dict[str, list[int]] = defaultdict(list)
        for i, f in enumerate(item.faces):
            groups[item.id if item.kind == "photo" else f"{item.id}#f{f.frame_index}"].append(i)
        for key, idxs in groups.items():
            faces = analyses.get(key, [])
            labeled = [item.faces[i] for i in idxs]
            m = match([f.box for f in faces], [f.box for f in labeled])
            for gi, f in enumerate(labeled):
                if not (f.is_person or f.identity == STRANGER):
                    continue
                emb = faces[m[gi]].embedding if gi in m else None
                probes.append(Probe(item.id, item.kind, item.split, f.identity, f.life_stage, emb))
    return probes


def _medoid(embs: np.ndarray) -> np.ndarray:
    """The real face closest to the normalized centroid (as the app's stage medoid).
    Explicit reduction, not matmul -- see yaffo/lib/faces/similarity.py on Accelerate warnings."""
    centroid = embs.mean(axis=0)
    centroid /= np.linalg.norm(centroid) or 1.0
    return embs[int(np.argmax((embs * centroid).sum(axis=1)))]


# Gallery strategies: how a person's enrolled faces become reference embeddings.
# Multi-reference strategies work per (person, life stage) and size k to the data:
# k = min(K, ceil(n / FACES_PER_REF)); clusters backed by fewer than MIN_SUPPORT faces
# get no reference (a mislabeled or junk face shouldn't become an attractor), unless
# that would leave the stage with none.
FACES_PER_REF = 10
MIN_SUPPORT = 3
GALLERY_SEED = 20261111
STRATEGIES = {
    "stage_medoid": {"kind": "medoid"},                 # the app today: 1 per stage
    "all_faces": {"kind": "all"},                       # every enrolled face (upper bound)
    "random_k8": {"kind": "random", "k": 8},            # baseline for the multi-ref ones
    "kmedoids_k3": {"kind": "kmedoids", "k": 3},
    "kmedoids_k5": {"kind": "kmedoids", "k": 5},
    "kmedoids_k8": {"kind": "kmedoids", "k": 8},
    "cover": {"kind": "cover", "k": 8},                 # greedy set cover at the match threshold
}


def _k_for(n: int, cap: int) -> int:
    return max(1, min(cap, -(-n // FACES_PER_REF)))


def _kmedoids(mat: np.ndarray, k: int, rng: np.random.Generator, iters: int = 20) -> list[np.ndarray]:
    """k-medoids (alternating) on cosine distance, k-medoids++ init; returns the
    medoids of clusters with >= MIN_SUPPORT members (or the largest, if none)."""
    n = len(mat)
    if k >= n:
        return list(mat)
    sim = (mat[:, None, :] * mat[None, :, :]).sum(axis=2)   # explicit reduction (see _medoid)
    dist = 1.0 - sim
    medoids = [int(np.argmax(sim.sum(axis=1)))]
    while len(medoids) < k:
        d = dist[:, medoids].min(axis=1) ** 2
        medoids.append(int(rng.choice(n, p=d / d.sum())) if d.sum() > 0 else int(rng.integers(n)))
    for _ in range(iters):
        assign = np.argmin(dist[:, medoids], axis=1)
        new = []
        for c in range(len(medoids)):
            members = np.flatnonzero(assign == c)
            new.append(int(members[np.argmin(dist[np.ix_(members, members)].sum(axis=1))]) if len(members) else medoids[c])
        if new == medoids:
            break
        medoids = new
    assign = np.argmin(dist[:, medoids], axis=1)
    sizes = np.bincount(assign, minlength=len(medoids))
    keep = [m for m, size in zip(medoids, sizes) if size >= MIN_SUPPORT] or [medoids[int(np.argmax(sizes))]]
    return [mat[m] for m in keep]


def _cover(mat: np.ndarray, cap: int, tau: float) -> list[np.ndarray]:
    """Greedy set cover: repeatedly take the face that brings the most still-uncovered
    faces within `tau` of a reference; stop when the best adds < MIN_SUPPORT or at cap."""
    sim = (mat[:, None, :] * mat[None, :, :]).sum(axis=2)
    close = sim >= tau
    uncovered = np.ones(len(mat), dtype=bool)
    refs = []
    while len(refs) < cap and uncovered.any():
        gains = (close & uncovered[None, :]).sum(axis=1)
        best = int(np.argmax(gains))
        if gains[best] < MIN_SUPPORT and refs:
            break
        refs.append(mat[best])
        uncovered &= ~close[best]
    return refs


def build_gallery(probes: list[Probe], strategy: str, tau: float = 0.45) -> dict[str, np.ndarray]:
    """person -> reference embeddings (rows). Strangers never enroll. `tau` is the
    match threshold the cover strategy covers to."""
    spec = STRATEGIES[strategy]
    rng = np.random.default_rng(GALLERY_SEED)
    by: dict[tuple[str, str], list[np.ndarray]] = defaultdict(list)
    for p in probes:
        if p.identity != STRANGER and p.embedding is not None:
            by[(p.identity, "*" if spec["kind"] == "all" else p.life_stage)].append(p.embedding)
    gallery: dict[str, list[np.ndarray]] = defaultdict(list)
    for (person, _), embs in sorted(by.items()):
        mat = np.stack(embs)
        kind = spec["kind"]
        if kind == "all":
            refs = list(mat)
        elif kind == "medoid":
            refs = [_medoid(mat)]
        elif kind == "random":
            refs = list(mat[rng.choice(len(mat), size=_k_for(len(mat), spec["k"]), replace=False)])
        elif kind == "kmedoids":
            refs = _kmedoids(mat, _k_for(len(mat), spec["k"]), rng)
        else:
            refs = _cover(mat, spec["k"], tau)
        gallery[person].extend(refs)
    return {person: np.stack(refs) for person, refs in gallery.items()}


@dataclass
class Scored:
    probe: Probe
    best_person: str | None
    best_score: float           # -inf when undetected
    truth_score: float | None   # family probes: the true person's score
    impostor_score: float       # best score among people other than the truth


def score_probes(probes: list[Probe], gallery: dict[str, np.ndarray], metric: str) -> list[Scored]:
    out = []
    for p in probes:
        if p.embedding is None or not gallery:
            out.append(Scored(p, None, float("-inf"), None, float("-inf")))
            continue
        per = {person: max(score(metric, ref, p.embedding) for ref in refs) for person, refs in gallery.items()}
        best = max(per, key=per.get)
        others = [s for person, s in per.items() if person != p.identity]
        out.append(Scored(p, best, per[best], per.get(p.identity), max(others) if others else float("-inf")))
    return out


@dataclass
class OperatingPoint:
    name: str
    threshold: float
    family: int
    correct: int
    wrong: int
    missed: int
    strangers: int
    stranger_accepts: int
    confusions: list[tuple[str, str, int]] = field(default_factory=list)

    @property
    def correct_rate(self) -> float:
        return self.correct / self.family if self.family else float("nan")

    @property
    def wrong_rate(self) -> float:
        return self.wrong / self.family if self.family else float("nan")

    @property
    def stranger_accept_rate(self) -> float:
        return self.stranger_accepts / self.strangers if self.strangers else float("nan")


def operating_point(scored: list[Scored], threshold: float, name: str) -> OperatingPoint:
    fam = [s for s in scored if s.probe.identity != STRANGER]
    strangers = [s for s in scored if s.probe.identity == STRANGER]
    conf = Counter()
    correct = wrong = 0
    for s in fam:
        if s.best_score >= threshold:
            if s.best_person == s.probe.identity:
                correct += 1
            else:
                wrong += 1
                conf[(s.probe.identity, s.best_person)] += 1
    return OperatingPoint(
        name=name, threshold=threshold, family=len(fam), correct=correct, wrong=wrong,
        missed=len(fam) - correct - wrong, strangers=len(strangers),
        stranger_accepts=sum(1 for s in strangers if s.best_score >= threshold),
        confusions=[(a, b, n) for (a, b), n in conf.most_common(8)],
    )


def oracle_threshold(scored: list[Scored], max_error: float = ORACLE_ERROR) -> float:
    """Lowest threshold at which wrong-person + stranger accepts <= max_error of probes."""
    pts = sorted(((s.best_score, s.probe.identity == STRANGER or s.best_person != s.probe.identity)
                  for s in scored if np.isfinite(s.best_score)), reverse=True)
    allowed, bad, best = max_error * len(scored), 0, float("inf")
    i = 0
    while i < len(pts):  # walk thresholds high -> low; ties enter together
        t = pts[i][0]
        while i < len(pts) and pts[i][0] == t:
            bad += pts[i][1]
            i += 1
        if bad > allowed:
            break
        best = t
    return best


@dataclass
class RecognitionResult:
    backend: str
    kind: str
    strategy: str
    probes: int
    family: int
    strangers: int
    detected: int
    rank1: float                # of detected family probes, best person == truth
    points: list[OperatingPoint]
    by_stage: dict[str, OperatingPoint]
    by_person: dict[str, OperatingPoint]
    calibration: dict[str, float]
    references: int = 0          # gallery size (both folds, averaged)


def _pct(vals: list[float], q: float) -> float:
    return float(np.percentile(vals, q)) if vals else float("nan")


def evaluate_recognition(backend: Backend, kind: str, strategy: str, probes: list[Probe],
                         enroll_pool: list[Probe]) -> RecognitionResult:
    """Two folds: enroll on dev, probe test; enroll on test, probe dev."""
    scored: list[Scored] = []
    tau = backend.app_thresholds.get("auto-assign", 0.45)
    refs = 0
    for probe_split, enroll_split in (("test", "dev"), ("dev", "test")):
        gallery = build_gallery([p for p in enroll_pool if p.split == enroll_split], strategy, tau)
        refs += sum(len(v) for v in gallery.values())
        scored += score_probes([p for p in probes if p.split == probe_split and p.kind == kind],
                               gallery, backend.metric)
    fam = [s for s in scored if s.probe.identity != STRANGER]
    detected = [s for s in fam if s.best_person is not None]

    oracle = oracle_threshold(scored)
    points = [operating_point(scored, t, name) for name, t in backend.app_thresholds.items()]
    points.append(operating_point(scored, oracle, f"<=1% error"))
    ref = backend.app_thresholds.get("auto-assign", oracle)

    def sliced(key) -> dict[str, OperatingPoint]:
        groups: dict[str, list[Scored]] = defaultdict(list)
        for s in fam:
            groups[key(s)].append(s)
        return {k: operating_point(v, ref, k) for k, v in sorted(groups.items())}

    genuine = [s.truth_score for s in fam if s.truth_score is not None]
    impostor = [s.impostor_score for s in scored if np.isfinite(s.impostor_score)]
    return RecognitionResult(
        backend=backend.name, kind=kind, strategy=strategy, probes=len(scored), family=len(fam),
        references=refs // 2,
        strangers=len(scored) - len(fam), detected=len(detected),
        rank1=sum(1 for s in detected if s.best_person == s.probe.identity) / len(detected) if detected else float("nan"),
        points=points,
        by_stage=sliced(lambda s: s.probe.life_stage),
        by_person=sliced(lambda s: s.probe.identity),
        calibration={
            "genuine_p5": _pct(genuine, 5), "genuine_p50": _pct(genuine, 50), "genuine_p95": _pct(genuine, 95),
            "impostor_p50": _pct(impostor, 50), "impostor_p99": _pct(impostor, 99),
            "impostor_max": max(impostor) if impostor else float("nan"),
        },
    )

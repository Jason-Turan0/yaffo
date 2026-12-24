"""Select a representative, labelable face test set from a Yaffo library.

Reads the production DB strictly read-only (sqlite ``mode=ro``) and copies the chosen
originals into an output folder alongside ``manifest.json``. Production assignments are
NOT ground truth: there's no record of manual vs auto assignment, and some are wrong.
They're only used to choose photos and to pre-fill labels that a human then confirms.

The unit is the whole photo (or clip), so every face in it gets labeled, including
strangers and faces the detector missed.

Photos (default 800) come from three buckets, each recorded on the item:
  A representative  uniform random, proportional by 5-year era, no-face photos included
                    (carries an inclusion weight, so library-wide rates can be estimated)
  B coverage        person x life-stage cells, round-robin up to a cap, plus photos of
                    kids together (siblings at the same age are the hardest case)
  C hard            pre-birth assignments, low-score / near-threshold assignments, big
                    groups, small faces, ignored faces, people-activity photos with no
                    detected face (likely detector misses)

Videos (default 120) are a separate set with the same A/B/C shape. Whole clips are
copied, so frames can be re-extracted at any interval later.

Near-duplicates are suppressed (same device within BURST_SECONDS, or same content
hash). Items are split dev/test by event (calendar day), never by photo.

Usage:
    python select_sample.py [--db PATH] [--out DIR] [--seed N] [--dry-run] [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from orientation import exif_orientation, raw_box_to_upright

DEFAULT_DB = Path.home() / "Library/Application Support/yaffo/yaffo.db"
DEFAULT_OUT = Path("/Volumes/Jason-SDHC/yaffo-testset")
PEOPLE_OVERRIDES = "people.json"  # in the test set folder: personal data, never in the repo

BURST_SECONDS = 10

# Mirrors yaffo/lib/faces/life_stages.py.
LIFE_STAGES = [("baby", 0, 2), ("child", 3, 12), ("teen", 13, 19), ("adult", 20, 59), ("senior", 60, 200)]
KID_STAGES = {"baby", "child", "teen"}

# Thresholds mirror yaffo/lib/faces/similarity.py (buffalo_l).
LOW_SIMILARITY = 0.35          # PLAUSIBLE_MATCH_SIMILARITY
NEAR_THRESHOLD = (0.45, 0.55)  # around auto-assign 55 (= 0.485)
SMALL_FACE_PX = 60
LOW_DET_SCORE = 0.6
LARGE_IGNORED_PX = 150
BIG_GROUP = 5

# CLIP labels implying people are in frame; with zero detected faces -> likely misses.
PEOPLE_LABELS = {
    "swimming", "hiking", "skiing", "running", "cycling", "dancing", "fishing",
    "playing sports", "wedding", "birthday party", "graduation", "children",
    "group of people", "selfie", "portrait", "crowd",
}

PHOTO_QUOTAS = {"A": 400, "B": 250, "C": 150}
B_CELL_CAP = 25
B_KIDS_TOGETHER = 30
C_PHOTO_QUOTAS = [  # (tag, max), filled in order
    ("pre_birth", 30),
    ("low_similarity", 45),
    ("near_threshold", 20),
    ("big_group", 20),
    ("small_face", 15),
    ("ignored_large", 15),
    ("ignored_small", 10),
    ("people_label_no_face", 15),
]

VIDEO_QUOTAS = {"A": 45, "B": 45, "C": 30}
B_VIDEO_PER_PERSON = 6
C_VIDEO_QUOTAS = [
    ("no_faces", 10),
    ("all_ignored", 10),
    ("long_clip", 5),
    ("old_or_sd", 5),
]


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
@dataclass
class FaceRow:
    face_id: int
    top: int
    right: int
    bottom: int
    left: int
    status: str
    person: str | None
    similarity: float | None
    det_score: float | None
    estimated_age: float | None
    crop: str | None

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass
class Item:
    media_id: int
    path: Path
    media_type: str
    date_taken: str | None
    year: int | None
    device: str | None
    width: int | None
    height: int | None
    duration: float | None
    faces: list[FaceRow] = field(default_factory=list)
    labels: set[str] = field(default_factory=set)
    tags: set[str] = field(default_factory=set)
    stages: set[tuple[str, str]] = field(default_factory=set)  # (person, stage)

    @property
    def era(self) -> str:
        return f"{(self.year // 5) * 5}" if self.year else "undated"

    @property
    def timestamp(self) -> float | None:
        if not self.date_taken:
            return None
        try:
            return datetime.fromisoformat(self.date_taken.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None

    @property
    def event_key(self) -> str:
        return self.date_taken[:10] if self.date_taken else f"dir:{self.path.parent}"

    @property
    def persons(self) -> set[str]:
        return {f.person for f in self.faces if f.person and f.status == "ASSIGNED"}


def connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_birth_years(conn: sqlite3.Connection, overrides_path: Path) -> dict[str, dict]:
    """Birth year per person: people.json override > entered birthdate > estimate.
    The estimate comes from InsightFace's age model, which is badly wrong for kids,
    so it's recorded with its source and the override file exists to correct it."""
    overrides = {}
    if overrides_path.exists():
        overrides = json.loads(overrides_path.read_text()).get("birth_years", {})
    people = {}
    for r in conn.execute("select name, birthdate, estimated_birthdate from people"):
        if r["name"] in overrides and overrides[r["name"]]:
            people[r["name"]] = {"birth_year": int(overrides[r["name"]]), "source": "override"}
        elif r["birthdate"]:
            people[r["name"]] = {"birth_year": int(r["birthdate"][:4]), "source": "birthdate"}
        elif r["estimated_birthdate"]:
            people[r["name"]] = {"birth_year": int(r["estimated_birthdate"][:4]), "source": "estimated"}
        else:
            people[r["name"]] = {"birth_year": None, "source": "unknown"}
    return people


def load_items(conn: sqlite3.Connection) -> dict[int, Item]:
    items: dict[int, Item] = {}
    for r in conn.execute(
        "select id, full_file_path, media_type, date_taken, year, device, width, height, "
        "duration_seconds from media_items where index_error is null"
    ):
        items[r["id"]] = Item(
            media_id=r["id"], path=Path(r["full_file_path"]), media_type=r["media_type"],
            date_taken=r["date_taken"], year=r["year"], device=r["device"],
            width=r["width"], height=r["height"], duration=r["duration_seconds"],
        )
    for r in conn.execute(
        "select f.id, f.media_item_id, f.location_top, f.location_right, f.location_bottom, "
        "f.location_left, f.status, f.det_score, f.estimated_age, f.full_file_path crop, "
        "p.name person, pf.similarity from faces f "
        "left join people_face pf on pf.face_id = f.id left join people p on p.id = pf.person_id"
    ):
        item = items.get(r["media_item_id"])
        if item is None:
            continue
        item.faces.append(FaceRow(
            face_id=r["id"], top=r["location_top"], right=r["location_right"],
            bottom=r["location_bottom"], left=r["location_left"], status=r["status"],
            person=r["person"], similarity=r["similarity"], det_score=r["det_score"],
            estimated_age=r["estimated_age"], crop=r["crop"],
        ))
    for r in conn.execute(
        "select ml.media_item_id, c.name from media_labels ml "
        "join classification_labels c on c.id = ml.label_id"
    ):
        item = items.get(r["media_item_id"])
        if item is not None:
            item.labels.add(r["name"])
    return items


def life_stage(birth_year: int | None, year: int | None) -> str:
    if birth_year is None or year is None:
        return "unknown"
    age = year - birth_year
    if age < 0:
        return "pre_birth"
    for name, lo, hi in LIFE_STAGES:
        if lo <= age <= hi:
            return name
    return "unknown"


def tag_items(items: dict[int, Item], people: dict[str, dict]) -> None:
    """Tags are computed for every item, not just the bucket it was drawn for, so
    slice metrics can use the whole test set."""
    for item in items.values():
        faces = item.faces
        assigned = [f for f in faces if f.status == "ASSIGNED" and f.person]
        ignored = [f for f in faces if f.status == "IGNORED"]
        for f in assigned:
            stage = life_stage(people.get(f.person, {}).get("birth_year"), item.year)
            item.stages.add((f.person, stage))
            if stage == "pre_birth":
                item.tags.add("pre_birth")
            if f.similarity is not None and f.similarity < LOW_SIMILARITY:
                item.tags.add("low_similarity")
            if f.similarity is not None and NEAR_THRESHOLD[0] <= f.similarity <= NEAR_THRESHOLD[1]:
                item.tags.add("near_threshold")
        kids = {p for p, s in item.stages if s in KID_STAGES}
        if len(kids) >= 2:
            item.tags.add("kids_together")
        if len(faces) >= BIG_GROUP:
            item.tags.add("big_group")
        if any(f.height < SMALL_FACE_PX or (f.det_score is not None and f.det_score < LOW_DET_SCORE)
               for f in faces):
            item.tags.add("small_face")
        if any(f.height >= LARGE_IGNORED_PX for f in ignored):
            item.tags.add("ignored_large")
        if any(f.height < LARGE_IGNORED_PX for f in ignored):
            item.tags.add("ignored_small")
        if not faces:
            item.tags.add("no_faces")
            if item.labels & PEOPLE_LABELS:
                item.tags.add("people_label_no_face")
        if faces and not assigned:
            item.tags.add("all_ignored")
        if item.media_type == "video":
            if item.duration and item.duration > 60:
                item.tags.add("long_clip")
            if (item.height and item.height <= 480) or (item.year and item.year < 2015):
                item.tags.add("old_or_sd")


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #
class Selector:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.chosen: dict[int, dict] = {}            # media_id -> {bucket, stratum, weight}
        self._times: dict[str, list[float]] = defaultdict(list)

    def _is_burst_dup(self, item: Item) -> bool:
        ts = item.timestamp
        if ts is None:
            return False
        return any(abs(ts - t) <= BURST_SECONDS for t in self._times[item.device or ""])

    def accept(self, item: Item, bucket: str, stratum: str, weight: float | None = None) -> bool:
        if item.media_id in self.chosen or self._is_burst_dup(item) or not item.path.is_file():
            return False
        self.chosen[item.media_id] = {"bucket": bucket, "stratum": stratum, "weight": weight}
        if item.timestamp is not None:
            self._times[item.device or ""].append(item.timestamp)
        return True

    def take(self, pool: list[Item], n: int, bucket: str, stratum: str,
             weight: float | None = None) -> int:
        pool = pool[:]
        self.rng.shuffle(pool)
        got = 0
        for item in pool:
            if got >= n:
                break
            if self.accept(item, bucket, stratum, weight):
                got += 1
        return got


def proportional(counts: dict[str, int], total: int) -> dict[str, int]:
    """Largest-remainder allocation of `total` across strata in proportion to counts."""
    n = sum(counts.values())
    raw = {k: total * c / n for k, c in counts.items()}
    alloc = {k: int(v) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - alloc[k], reverse=True)[: total - sum(alloc.values())]:
        alloc[k] += 1
    return alloc


def select_representative(sel: Selector, pool: list[Item], quota: int, report: list[str]) -> None:
    by_era: dict[str, list[Item]] = defaultdict(list)
    for item in pool:
        by_era[item.era].append(item)
    alloc = proportional({k: len(v) for k, v in by_era.items()}, quota)
    for era, n in sorted(alloc.items()):
        if n == 0:
            continue
        got = sel.take(by_era[era], n, "A", f"era:{era}", weight=len(by_era[era]) / n)
        report.append(f"  A era {era:<8} {got:>4}/{n:<4} of {len(by_era[era])}")


def select_coverage_photos(sel: Selector, pool: list[Item], quota: int, report: list[str]) -> None:
    kids = [i for i in pool if "kids_together" in i.tags]
    got = sel.take(kids, B_KIDS_TOGETHER, "B", "kids_together")
    report.append(f"  B kids_together      {got:>4}/{B_KIDS_TOGETHER:<4} of {len(kids)}")
    remaining = quota - got

    cells: dict[tuple[str, str], list[Item]] = defaultdict(list)
    for item in pool:
        for cell in item.stages:
            if cell[1] not in ("pre_birth", "unknown"):
                cells[cell].append(item)
    for v in cells.values():
        sel.rng.shuffle(v)
    taken = defaultdict(int)
    cursors = defaultdict(int)
    progress = True
    while remaining > 0 and progress:  # round-robin so small cells get their full share
        progress = False
        for cell in sorted(cells):
            if remaining <= 0 or taken[cell] >= B_CELL_CAP:
                continue
            candidates = cells[cell]
            while cursors[cell] < len(candidates):
                item = candidates[cursors[cell]]
                cursors[cell] += 1
                if sel.accept(item, "B", f"cell:{cell[0]}/{cell[1]}"):
                    taken[cell] += 1
                    remaining -= 1
                    progress = True
                    break
    for cell in sorted(cells):
        report.append(f"  B {cell[0] + '/' + cell[1]:<18} {taken[cell]:>4}/{B_CELL_CAP:<4} of {len(cells[cell])}")


def select_by_person(sel: Selector, pool: list[Item], per_person: int, report: list[str]) -> None:
    by_person: dict[str, list[Item]] = defaultdict(list)
    for item in pool:
        for p in item.persons:
            by_person[p].append(item)
    for person in sorted(by_person):
        got = sel.take(by_person[person], per_person, "B", f"person:{person}")
        report.append(f"  B person {person:<12} {got:>4}/{per_person:<4} of {len(by_person[person])}")


def select_hard(sel: Selector, pool: list[Item], quotas: list[tuple[str, int]], total: int,
                report: list[str]) -> None:
    left = total
    for tag, n in quotas:
        candidates = [i for i in pool if tag in i.tags]
        got = sel.take(candidates, min(n, left), "C", tag)
        left -= got
        report.append(f"  C {tag:<20} {got:>4}/{n:<4} of {len(candidates)}")


def split_for(event_key: str) -> str:
    return "dev" if int(hashlib.sha256(event_key.encode()).hexdigest(), 16) % 2 == 0 else "test"


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def file_sha1(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def video_frame_index(crop: str | None, video_path: Path) -> int | None:
    """Mirrors yaffo.lib.indexing.index_video.face_crop_frame_index."""
    if not crop:
        return None
    prefix = f"face_{video_path.stem}_f"
    name = Path(crop).name
    if not name.startswith(prefix):
        return None
    index = name[len(prefix):].split("_", 1)[0]
    return int(index) if index.isdigit() else None


def item_record(item: Item, meta: dict, rel_file: str, sha1: str | None,
                people: dict[str, dict], item_dir: Path) -> dict:
    rec = {
        "id": f"{item.media_type[0]}{item.media_id}",
        "media_id": item.media_id,
        "file": rel_file,
        "source_path": str(item.path),
        "sha1": sha1,
        "date_taken": item.date_taken,
        "year": item.year,
        "device": item.device,
        "width": item.width,
        "height": item.height,
        "split": split_for(item.event_key),
        "event": item.event_key,
        "bucket": meta["bucket"],
        "stratum": meta["stratum"],
        "weight": meta["weight"],
        "tags": sorted(item.tags),
        "labels": sorted(item.labels),
        "prefill_faces": [],
    }
    if item.media_type == "video":
        rec["duration_seconds"] = item.duration
    # Rows from the pre-upright indexer (no stored width) have boxes in raw-buffer
    # pixels; on a rotated photo map them to upright like the current indexer.
    orientation, raw_w, raw_h = 1, 0, 0
    if item.media_type == "photo" and item.width is None and item.faces:
        orientation, raw_w, raw_h = exif_orientation(item_dir / rel_file)
        if orientation != 1:
            rec["orientation_fixed"] = orientation
    for f in item.faces:
        stage = life_stage(people.get(f.person, {}).get("birth_year"), item.year) if f.person else None
        face = {
            "face_id": f.face_id,
            "box": raw_box_to_upright({"top": f.top, "right": f.right, "bottom": f.bottom, "left": f.left},
                                      orientation, raw_w, raw_h),
            "status": f.status,
            "person": f.person,
            "similarity": f.similarity,
            "det_score": f.det_score,
            "estimated_age": f.estimated_age,
            "life_stage": stage,
        }
        if orientation != 1:
            face["box_fixed_from_orientation"] = orientation
        if item.media_type == "video":
            face["frame_index"] = video_frame_index(f.crop, item.path)
        rec["prefill_faces"].append(face)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--seed", type=int, default=20261111)
    ap.add_argument("--dry-run", action="store_true", help="select and report, copy nothing")
    ap.add_argument("--force", action="store_true", help="overwrite an existing manifest")
    args = ap.parse_args()

    manifest_path = args.out / "manifest.json"
    if manifest_path.exists() and not args.force and not args.dry_run:
        raise SystemExit(f"{manifest_path} exists; labels may depend on it. Use --force to replace.")

    conn = connect(args.db)
    people = load_birth_years(conn, args.out / PEOPLE_OVERRIDES)
    items = load_items(conn)
    tag_items(items, people)
    photos = [i for i in items.values() if i.media_type == "photo"]
    videos = [i for i in items.values() if i.media_type == "video"]
    print(f"library: {len(photos)} photos, {len(videos)} videos")
    for name, p in sorted(people.items()):
        print(f"  {name:<10} born {p['birth_year']} ({p['source']})")

    rng = random.Random(args.seed)
    report: list[str] = []

    photo_sel = Selector(rng)
    report.append("PHOTOS")
    select_representative(photo_sel, photos, PHOTO_QUOTAS["A"], report)
    select_coverage_photos(photo_sel, photos, PHOTO_QUOTAS["B"], report)
    select_hard(photo_sel, photos, C_PHOTO_QUOTAS, PHOTO_QUOTAS["C"], report)

    video_sel = Selector(rng)
    report.append("VIDEOS")
    select_representative(video_sel, videos, VIDEO_QUOTAS["A"], report)
    select_by_person(video_sel, videos, B_VIDEO_PER_PERSON, report)
    select_hard(video_sel, videos, C_VIDEO_QUOTAS, VIDEO_QUOTAS["C"], report)

    print("\n".join(report))
    chosen_photos = [items[mid] for mid in photo_sel.chosen]
    chosen_videos = [items[mid] for mid in video_sel.chosen]
    n_faces = sum(len(i.faces) for i in chosen_photos)
    v_bytes = sum(i.path.stat().st_size for i in chosen_videos)
    p_bytes = sum(i.path.stat().st_size for i in chosen_photos)
    splits = defaultdict(int)
    for i in chosen_photos + chosen_videos:
        splits[split_for(i.event_key)] += 1
    print(f"\nselected {len(chosen_photos)} photos ({n_faces} prefilled faces, "
          f"{p_bytes / 1e9:.1f} GB), {len(chosen_videos)} videos "
          f"({sum(len(i.faces) for i in chosen_videos)} prefilled faces, {v_bytes / 1e9:.1f} GB); "
          f"split {dict(splits)}")
    if args.dry_run:
        return

    records = {"photos": [], "videos": []}
    for kind, chosen, sel in (("photos", chosen_photos, photo_sel), ("videos", chosen_videos, video_sel)):
        dest_dir = args.out / kind
        dest_dir.mkdir(parents=True, exist_ok=True)
        for item in chosen:
            rel = f"{kind}/m{item.media_id}{item.path.suffix.lower()}"
            dest = args.out / rel
            if not dest.exists():
                shutil.copy2(item.path, dest)
            records[kind].append(item_record(item, sel.chosen[item.media_id], rel, file_sha1(dest), people, args.out))

    manifest = {
        "version": 2,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seed": args.seed,
        "source_db": str(args.db),
        "note": "prefill_faces are production's assignments, NOT ground truth; labels.json holds verified labels. "
                "Photo boxes are in EXIF-upright pixels; video boxes are in the sampled frame's pixels.",
        "people": people,
        "quotas": {"photos": PHOTO_QUOTAS, "videos": VIDEO_QUOTAS},
        **records,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(f"wrote {manifest_path}")


if __name__ == "__main__":
    main()

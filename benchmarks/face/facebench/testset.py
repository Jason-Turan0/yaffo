"""Load the verified face test set (manifest.json + labels.json) into clean records.

Rules applied at load time, so labels.json stays exactly what the reviewer saved:
  - items marked excluded are dropped
  - a photo whose verified faces put someone there before their birth year has an
    unreliable date (bad EXIF/scan dates, confirmed in review): its year is ignored
    and every face's life stage is "unknown"
  - a video's people are inferred from its face labels (the reviewer's "who appears"
    ticks were pre-filled from production and are not used); strangers_present is
    any face labeled stranger
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_TESTSET = Path("/Volumes/Jason-SDHC/yaffo-testset")

STRANGER, NOT_A_FACE, UNSURE = "stranger", "not_a_face", "unsure"
LIFE_STAGES = [("baby", 0, 2), ("child", 3, 12), ("teen", 13, 19), ("adult", 20, 59), ("senior", 60, 200)]


@dataclass
class Box:
    top: int
    right: int
    bottom: int
    left: int


@dataclass
class Prod:
    """What production had for a detected face (absent for faces added in review)."""
    face_id: int
    status: str
    person: str | None
    similarity: float | None
    det_score: float | None

    @property
    def assigned(self) -> str | None:
        return self.person if self.status == "ASSIGNED" else None


@dataclass
class LabeledFace:
    box: Box
    identity: str                 # a person name, or STRANGER / NOT_A_FACE / UNSURE
    flags: list[str]
    source: str                   # trusted | reviewed | spot_check | manual
    life_stage: str               # of the true identity at photo time; "" for non-people
    frame_index: int | None = None
    prod: Prod | None = None      # None => detector missed it (drawn in review)

    @property
    def is_person(self) -> bool:
        return self.identity not in (STRANGER, NOT_A_FACE, UNSURE)

    @property
    def is_face(self) -> bool:
        return self.identity != NOT_A_FACE


@dataclass
class TestItem:
    id: str
    kind: str                     # photo | video
    path: Path
    split: str
    bucket: str
    stratum: str
    weight: float | None
    tags: list[str]
    year: int | None
    date_unreliable: bool
    missed_faces_checked: bool    # False for trusted-only photos and for videos
    faces: list[LabeledFace]
    duration_seconds: float | None = None
    present: set[str] = field(default_factory=set)   # videos: people in the clip
    strangers_present: bool = False


@dataclass
class TestSet:
    root: Path
    people: dict[str, int | None]   # name -> birth year
    photos: list[TestItem]
    videos: list[TestItem]
    excluded: list[str]


def life_stage(birth_year: int | None, year: int | None) -> str:
    if birth_year is None or year is None:
        return "unknown"
    age = year - birth_year
    for name, lo, hi in LIFE_STAGES:
        if lo <= age <= hi:
            return name
    return "unknown"


def load_testset(root: Path = DEFAULT_TESTSET) -> TestSet:
    manifest = json.loads((root / "manifest.json").read_text())
    labels = json.loads((root / "labels.json").read_text())["items"]
    people = {name: p["birth_year"] for name, p in manifest["people"].items()}
    out: dict[str, list[TestItem]] = {"photos": [], "videos": []}
    excluded: list[str] = []

    for kind in ("photos", "videos"):
        for rec in manifest[kind]:
            label = labels.get(rec["id"])
            if label is None:
                raise ValueError(f"{rec['id']} has no label; finish reviewing it first")
            if label.get("excluded"):
                excluded.append(rec["id"])
                continue
            prefill = {f["face_id"]: f for f in rec["prefill_faces"]}
            year = rec["year"]
            date_unreliable = year is not None and any(
                f["identity"] in people and people[f["identity"]] is not None and people[f["identity"]] > year
                for f in label["faces"]
            )
            stage_year = None if date_unreliable else year
            faces = []
            for f in label["faces"]:
                p = prefill.get(f["face_id"]) if f["face_id"] is not None else None
                identity = f["identity"]
                faces.append(LabeledFace(
                    box=Box(**{k: f["box"][k] for k in ("top", "right", "bottom", "left")}),
                    identity=identity,
                    flags=list(f.get("flags", [])),
                    source=f.get("source", "reviewed"),
                    life_stage=life_stage(people.get(identity), stage_year) if identity in people else "",
                    frame_index=f.get("frame_index"),
                    prod=Prod(p["face_id"], p["status"], p["person"], p["similarity"], p["det_score"]) if p else None,
                ))
            item = TestItem(
                id=rec["id"], kind=kind[:-1], path=root / rec["file"], split=rec["split"],
                bucket=rec["bucket"], stratum=rec["stratum"], weight=rec["weight"], tags=rec["tags"],
                year=year, date_unreliable=date_unreliable,
                missed_faces_checked=bool(label.get("missed_faces_checked")), faces=faces,
                duration_seconds=rec.get("duration_seconds"),
            )
            if kind == "videos":
                item.present = {f.identity for f in faces if f.is_person}
                item.strangers_present = any(f.identity == STRANGER for f in faces)
            out[kind].append(item)

    return TestSet(root=root, people=people, photos=out["photos"], videos=out["videos"], excluded=excluded)


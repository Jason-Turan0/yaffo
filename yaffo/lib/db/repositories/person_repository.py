import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np
from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session, joinedload
import pydash as _
from yaffo.lib.db.models import (
    FACE_STATUS_ASSIGNED,
    FACE_STATUS_AUTO_IGNORED,
    FACE_STATUS_IGNORED,
    FACE_STATUS_PROCESSING,
    FACE_STATUS_UNASSIGNED,
    Face,
    MediaItem,
    Person,
    PersonEmbedding,
    PersonFace,
    RejectedMatch,
    UNDECIDED_FACE_STATUSES,
)
from yaffo.lib.faces.similarity import (
    PLAUSIBLE_MATCH_SIMILARITY,
    load_embedding,
    serialize_embedding,
)
from yaffo.lib.faces.life_stages import STAGE_BEFORE_BIRTH, life_stage, effective_birthdate
from yaffo.lib.logging_config import get_logger

logger = get_logger(__name__)

def _medoid(embeddings: list[np.ndarray]) -> np.ndarray:
    """The most representative real embedding of a group: the one closest (cosine)
    to the group centroid. A real face vector, not a blurry average -- so matching
    against it scores like a nearest-neighbour.

    Embeddings are unit-norm, so argmax over (emb · centroid) picks the same medoid
    whether or not the centroid is normalized -- and we deliberately do NOT
    normalize it: a diverse bucket's mean can be near-zero (e.g. near-orthogonal
    baby vs adult faces), and dividing by that tiny norm overflows float32."""
    # Drop any non-finite vectors (a degenerate face crop can yield NaN/inf), which
    # would otherwise poison the centroid and the argmax.
    finite = [e for e in embeddings if np.all(np.isfinite(e))]
    if len(finite) <= 1:
        return finite[0] if finite else embeddings[0]
    mat = np.vstack(finite)
    centroid = mat.mean(axis=0)
    # Dot to the centroid via an explicit reduction rather than `mat @ centroid`:
    # numpy's BLAS matmul (Apple Accelerate) emits spurious divide/overflow FPU
    # warnings here even though the inputs are unit vectors. Same result.
    sims = (mat * centroid).sum(axis=1)
    return finite[int(np.argmax(sims))]


MAX_REPRESENTATIVE_FACES = 200
# Representative faces a life stage needs before it gets its own medoid. A one- or
# two-face stage is too easily a single wrong assignment, and a medoid of one face IS
# that face. Under-filled stages are dropped only when some stage meets the bar, so a
# person with just a few faces still has a gallery.
MIN_STAGE_FACES = 3

# One representative face per capture-day -- the highest-confidence detection -- so
# a burst of near-identical frames from a single day can't drag the medoid toward
# that day. Faces whose photo has no parseable capture date can't be day-bucketed,
# so COALESCE gives each its own bucket (kept individually). The whole set is then
# capped to the MAX sharpest, bounding how many embedding blobs we deserialize no
# matter how prolific the person. SQLite's date() yields NULL for missing/garbage
# timestamps, and DESC sorts NULL det_scores last -- both matching the prior
# Python (-inf) behaviour.
_REP_FACES_SQL = text("""
    WITH daily AS (
        SELECT
            f.id            AS face_id,
            f.embedding     AS embedding,
            f.estimated_age AS estimated_age,
            p.year          AS year,
            f.det_score     AS det_score,
            ROW_NUMBER() OVER (
                PARTITION BY COALESCE(date(p.date_taken), 'u' || f.id)
                ORDER BY f.det_score DESC, f.id
            ) AS rn
        FROM people_face pf
        JOIN faces f       ON f.id = pf.face_id
        LEFT JOIN media_items p ON p.id = f.media_item_id
        WHERE pf.person_id = :person_id
          AND f.embedding IS NOT NULL  -- nothing to deserialize into a medoid
    )
    SELECT face_id, embedding, estimated_age, year
    FROM daily
    WHERE rn = 1
    ORDER BY det_score DESC, face_id
    LIMIT :k
""")

# Median of (photo year - predicted age) over every face. Single-face age is noisy,
# but the median over many photos is robust. Computed DB-side so estimating the
# birthdate doesn't require loading any face rows. Returns NULL for an empty set;
# AVG of the middle one (odd) or two (even) values reproduces numpy's median.
_MEDIAN_BIRTH_YEAR_SQL = text("""
    WITH births AS (
        SELECT (p.year - f.estimated_age) AS b
        FROM people_face pf
        JOIN faces f  ON f.id = pf.face_id
        JOIN media_items p ON p.id = f.media_item_id
        WHERE pf.person_id = :person_id
          AND f.estimated_age IS NOT NULL
          AND p.year IS NOT NULL
    )
    SELECT AVG(b) FROM (
        SELECT b FROM births ORDER BY b
        LIMIT  2 - (SELECT COUNT(*) FROM births) % 2
        OFFSET (SELECT (COUNT(*) - 1) / 2 FROM births)
    )
""")


def get_person_by_id(session: Session, person_id: int) -> Person | None:
    return session.get(Person, person_id)


def get_person_with_all_faces(session: Session, face_ids: list[int]) -> Person | None:
    """The person all of these faces are assigned to, if it is one person."""
    owners = dict(session.query(PersonFace.face_id, PersonFace.person_id).filter(PersonFace.face_id.in_(face_ids)).all())
    people = set(owners.values())
    return session.get(Person, people.pop()) if len(people) == 1 and len(owners) == len(set(face_ids)) else None


def existing_person_ids(session: Session, person_ids: list[int]) -> set[int]:
    """Which of `person_ids` are real people — one query, so a batch assign can drop
    unknown ids before linking."""
    if not person_ids:
        return set()
    unique = list(set(person_ids))
    found: set[int] = set()
    for start in range(0, len(unique), _LINK_CHUNK):
        chunk = unique[start:start + _LINK_CHUNK]
        found.update(row[0] for row in session.query(Person.id).filter(Person.id.in_(chunk)).all())
    return found


def get_person_by_name(session: Session, name: str) -> Person | None:
    return session.query(Person).filter(Person.name == name).first()


def unassigned_faces(session: Session, limit: int) -> list[Face]:
    """Up to `limit` unassigned faces with their photos, oldest photo first (the
    Faces page's order)."""
    return (session.query(Face).join(Face.media_item).options(joinedload(Face.media_item))
            .filter(Face.status == FACE_STATUS_UNASSIGNED).order_by(MediaItem.date_taken, Face.id)
            .limit(limit).all())


def count_person_faces(session: Session, person_id: int) -> int:
    return session.query(PersonFace).filter(PersonFace.person_id == person_id).count()


def create_person(session: Session, name: str) -> Person:
    """A new person with no faces. The caller checks the name is free."""
    person = Person(name=name)
    session.add(person)
    session.commit()
    return person


def rename_person(session: Session, person_id: int, name: str) -> None:
    """Rename a person. Names are unique among people; a clash raises ValueError."""
    name = (name or "").strip()
    if not name:
        raise ValueError("A person's name can't be empty")
    clash = session.query(Person.id).filter(Person.name == name, Person.id != person_id).first()
    if clash is not None:
        raise ValueError(f"Another person is already named '{name}'")
    person = session.get(Person, person_id)
    if person is None:
        raise ValueError(f"Person {person_id} not found")
    person.name = name
    session.commit()


def set_birthdate(session: Session, person_id: int, birthdate: date | None) -> None:
    """Set or clear a person's birthdate. It decides which stage of life each of
    their faces is compared in, so a change rebuilds their embeddings."""
    person = session.get(Person, person_id)
    if person is None:
        raise ValueError(f"Person {person_id} not found")
    if person.birthdate == birthdate:
        return
    person.birthdate = birthdate
    session.commit()
    update_person_embedding(person_id, session)


def delete_person(session: Session, person_id: int) -> list[int]:
    """Delete a person: their faces go back to UNASSIGNED, their links and
    embeddings go with them. Returns the ids of the photos those faces are on; the
    caller emits the media-modified event if it wants the files rewritten."""
    person = session.get(Person, person_id)
    if person is None:
        return []
    media_item_ids = get_media_item_ids_for_person(session, person_id)
    face_ids = [face_id for (face_id,) in
                session.query(PersonFace.face_id).filter(PersonFace.person_id == person_id).all()]
    for start in range(0, len(face_ids), _LINK_CHUNK):
        session.query(Face).filter(Face.id.in_(face_ids[start:start + _LINK_CHUNK])).update(
            {Face.status: FACE_STATUS_UNASSIGNED}, synchronize_session=False)
    session.query(PersonFace).filter(PersonFace.person_id == person_id).delete(synchronize_session=False)
    # Not left to the foreign key: SQLite gives a deleted person's id to the next new one.
    session.query(RejectedMatch).filter_by(person_id=person_id).delete(synchronize_session=False)
    session.delete(person)  # cascades the stage embeddings
    session.commit()
    return media_item_ids


def merge_people(session: Session, source_person_id: int, target_person_id: int) -> list[int]:
    """Move every face of the source person to the target, delete the source, and
    rebuild the target's embeddings (which rescores all its faces). Returns the ids
    of the photos whose people changed."""
    if source_person_id == target_person_id:
        raise ValueError("Can't merge a person into themselves")
    if session.get(Person, source_person_id) is None or session.get(Person, target_person_id) is None:
        raise ValueError("Both people must exist to merge them")
    media_item_ids = get_media_item_ids_for_person(session, source_person_id)
    session.query(PersonFace).filter(PersonFace.person_id == source_person_id).update(
        {PersonFace.person_id: target_person_id, PersonFace.similarity: None}, synchronize_session=False)
    session.query(RejectedMatch).filter_by(person_id=source_person_id).delete(synchronize_session=False)
    session.delete(session.get(Person, source_person_id))
    session.commit()
    update_person_embedding(target_person_id, session)
    return media_item_ids


def get_media_item_ids_for_person(session: Session, person_id: int) -> list[int]:
    """Distinct ids of photos that have at least one face linked to this person."""
    rows = (
        session.query(Face.media_item_id)
        .join(PersonFace, PersonFace.face_id == Face.id)
        .filter(PersonFace.person_id == person_id, Face.media_item_id.isnot(None))
        .distinct()
        .all()
    )
    return [media_item_id for (media_item_id,) in rows]


def get_people_with_embeddings(session: Session, limit: int | None = None) -> list[Person]:
    """All people that have at least one per-stage embedding, so face-similarity
    calculations have something to compare against (and don't max() over empty)."""
    query = session.query(Person).filter(Person.stage_embeddings.any())
    return (query.limit(limit) if limit is not None else query).all()


_EMBEDDING_BATCH = 5000


def assigned_embedding_batches(session: Session) -> Iterator[Sequence[tuple[int, bytes]]]:
    """(person id, embedding) for every face assigned to a person faces can be matched
    to (see get_people_with_embeddings), in batches so a large library's embeddings are
    never all in memory."""
    rows = session.execute(
        select(PersonFace.person_id, Face.embedding)
        .join(Face, Face.id == PersonFace.face_id)
        .where(PersonFace.person_id.in_(select(PersonEmbedding.person_id)), Face.embedding.isnot(None))
        .execution_options(yield_per=_EMBEDDING_BATCH)
    )
    for batch in rows.partitions():
        yield [(row.person_id, row.embedding) for row in batch]


def link_face_to_person(session: Session, person_id: int, face_id: int) -> bool:
    """Link one face to a person, unless it's already assigned (a face maps to one
    person). Returns whether a new link was made."""
    if session.query(PersonFace).filter_by(face_id=face_id).first() is not None:
        return False
    session.add(PersonFace(person_id=person_id, face_id=face_id))
    session.commit()
    return True


# Face ids per IN-clause — stay under SQLite's ~999 bound-param cap.
_LINK_CHUNK = 500


def reject_matches(session: Session, person_id: int, face_ids: list[int]) -> None:
    """Remember that these faces aren't this person. Commits."""
    if face_ids:
        session.execute(insert(RejectedMatch).prefix_with("OR IGNORE"), [
            {"face_id": face_id, "person_id": person_id} for face_id in face_ids])
        session.commit()


def get_rejected_matches(session: Session) -> dict[int, set[int]]:
    """The people each face was said not to be, by face id."""
    rejected: dict[int, set[int]] = {}
    for face_id, person_id in session.query(RejectedMatch.face_id, RejectedMatch.person_id):
        rejected.setdefault(face_id, set()).add(person_id)
    return rejected


def auto_ignore_faces(session: Session, face_ids: list[int]) -> int:
    """Mark faces ignored by Yaffo, which leaves them open to being matched or suggested
    later. Only UNASSIGNED faces change: anything else was decided since they were
    scored. Returns how many changed; commits once."""
    ignored = 0
    for start in range(0, len(face_ids), _LINK_CHUNK):
        ignored += (
            session.query(Face)
            .filter(Face.id.in_(face_ids[start:start + _LINK_CHUNK]), Face.status == FACE_STATUS_UNASSIGNED)
            .update({Face.status: FACE_STATUS_AUTO_IGNORED}, synchronize_session=False)
        )
    session.commit()
    return ignored


def bulk_link_faces_to_people(
    session: Session, links: list[tuple[int, int]], *, similarities: dict[int, float | None] | None = None,
) -> int:
    """Assign a batch of faces to people in one transaction: link each face and mark
    it ASSIGNED. `links` is [(person_id, face_id), ...]. Returns the number of faces
    assigned; commits once. Lets a batch job compute its matches lock-free and persist
    them in one short write.

    Only UNASSIGNED faces with no existing link are taken (a face maps to one person).
    A face the user ignored, or one a manual assignment is PROCESSING, is never overridden.
    The status is set together with the link: a link alone left the face UNASSIGNED,
    so auto-assigned faces kept showing up on the Unassigned Faces screen."""
    if not links:
        return 0
    face_ids = [face_id for _, face_id in links]
    assignable: set[int] = set()
    for start in range(0, len(face_ids), _LINK_CHUNK):
        chunk = face_ids[start:start + _LINK_CHUNK]
        assignable.update(
            face_id for (face_id,) in (
                session.query(Face.id)
                .outerjoin(PersonFace, PersonFace.face_id == Face.id)
                .filter(
                    Face.id.in_(chunk),
                    Face.status.in_(UNDECIDED_FACE_STATUSES),
                    PersonFace.face_id.is_(None),
                )
            )
        )
    rows = []
    for person_id, face_id in links:
        if face_id in assignable:
            row = {"person_id": person_id, "face_id": face_id}
            if similarities is not None:
                row["similarity"] = similarities.get(face_id)
            rows.append(row)
            assignable.discard(face_id)  # first link wins if a face is listed twice
    if rows:
        session.execute(insert(PersonFace), rows)
        linked_ids = [row["face_id"] for row in rows]
        for start in range(0, len(linked_ids), _LINK_CHUNK):
            session.query(Face).filter(Face.id.in_(linked_ids[start:start + _LINK_CHUNK])).update(
                {Face.status: FACE_STATUS_ASSIGNED}, synchronize_session=False
            )
    session.commit()
    return len(rows)

# Faces scored (and written back) per pass. Keeps peak memory bounded on a person
# with tens of thousands of faces, and keeps each write transaction short -- the
# scoring itself is done lock-free, before any of it is flushed.
_SIMILARITY_CHUNK = 2000

# Every face assigned to a person, with what's needed to score it: the embedding, and
# the year + predicted age that place it in a life stage. A face with no embedding is
# still selected -- it can't be scored, so its score has to be cleared rather than left
# at whatever stale value it happens to hold.
_ASSIGNED_FACES_SQL = text("""
    SELECT
        pf.face_id      AS face_id,
        f.embedding     AS embedding,
        f.estimated_age AS estimated_age,
        m.year          AS year
    FROM people_face pf
    JOIN faces f ON f.id = pf.face_id
    LEFT JOIN media_items m ON m.id = f.media_item_id
    WHERE pf.person_id = :person_id
      AND (:only_missing = 0 OR pf.similarity IS NULL)
    ORDER BY pf.face_id
""")


_OVERALL_MEDOID = "__overall__"


def _score_faces(
    rows, embeddings: dict[int, np.ndarray], person: Person, *, skip_before_birth: bool = False,
) -> list[float | None]:
    """Score faces against `person`'s gallery: each against the medoid of *its own*
    life stage (by the person's birthdate), falling back to their overall medoid for a
    stage they have no faces in. None where there's nothing to compare: no embedding
    on the face, or no gallery at all. Mirrors similarity.reference_embedding_for_face
    -- same rule, off SQL columns rather than ORM objects.

    `rows` carry face_id / year / estimated_age; `embeddings` maps face_id to its loaded
    vector, so a caller scoring the same faces against several people loads them once.
    `skip_before_birth` leaves faces from before the person was born unscored (None):
    they can't be that person, so a score against them would mean nothing.
    """
    stage_medoids = {
        stage.life_stage: load_embedding(stage.avg_embedding)
        for stage in person.stage_embeddings
        if stage.avg_embedding
    }
    overall_medoid = load_embedding(person.avg_embedding) if person.avg_embedding else None
    birthdate = effective_birthdate(person)

    # Group the faces by the medoid they land on, so each group is one matmul rather
    # than a dot product per face.
    scores: list[float | None] = [None] * len(rows)
    indexes_by_reference: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        if row.face_id not in embeddings:
            continue
        stage = life_stage(birthdate, row.year, row.estimated_age)
        if skip_before_birth and stage == STAGE_BEFORE_BIRTH:
            continue
        reference_key = stage if stage in stage_medoids else _OVERALL_MEDOID
        if reference_key == _OVERALL_MEDOID and overall_medoid is None:
            continue
        indexes_by_reference.setdefault(reference_key, []).append(index)

    for reference_key, indexes in indexes_by_reference.items():
        reference = overall_medoid if reference_key == _OVERALL_MEDOID else stage_medoids[reference_key]
        for start in range(0, len(indexes), _SIMILARITY_CHUNK):
            chunk = indexes[start:start + _SIMILARITY_CHUNK]
            matrix = np.stack([embeddings[rows[index].face_id] for index in chunk])
            # Embeddings are L2-normalized, so the dot product IS the cosine.
            #
            # errstate: numpy's Accelerate BLAS backend (macOS) raises spurious
            # divide-by-zero/overflow flags on float32 matmul -- sklearn's own
            # cosine_similarity trips them on this same data, and the results agree to
            # 3e-07 and stay finite. Nothing here can legitimately divide or overflow.
            with np.errstate(all="ignore"):
                chunk_scores = matrix @ reference
            for index, score in zip(chunk, chunk_scores):
                scores[index] = float(score)
    return scores


def recompute_person_similarities(session: Session, person_id: int, only_missing: bool = False) -> int:
    """Rescore a person's assigned faces against their *current* stage gallery.

    PersonFace.similarity is a cache of "how much does this face look like this
    person", and the person it's measured against moves: every assignment rebuilds
    the medoid gallery (update_person_embedding), which silently invalidates every
    score written before it. This recomputes them, so a stored score always means the
    same thing as a freshly computed one.

    Scoring matches faces.similarity.calculate_similarity, and must: the assignment
    screen and the auto-assign automation score with that one, and this cache is what
    the review screen sorts, filters and calibrates its scale from. Each face is scored
    against the medoid of *its own* life stage, falling back to the person's overall
    medoid for a stage they have no faces in. A person with no gallery at all gets NULL
    -- honestly "not known", rather than a number scored against nothing.

    `only_missing` restricts the pass to rows with no score, which is all that's
    needed when the gallery itself didn't move. Returns the number of rows written.
    """
    person = session.get(Person, person_id)
    if person is None:
        return 0

    rows = session.execute(
        _ASSIGNED_FACES_SQL,
        {"person_id": person_id, "only_missing": 1 if only_missing else 0},
    ).all()
    if not rows:
        return 0

    embeddings = {row.face_id: load_embedding(row.embedding) for row in rows if row.embedding}
    scores = _score_faces(rows, embeddings, person)
    updates = [{"face_id": row.face_id, "similarity": score} for row, score in zip(rows, scores)]

    # Compute first, write second: the scoring above holds no write lock, and the
    # flush below takes one only in short chunks (see the SQLite concurrency notes
    # in yaffo/lib/db/__init__.py).
    for start in range(0, len(updates), _SIMILARITY_CHUNK):
        session.execute(
            text("UPDATE people_face SET similarity = :similarity WHERE face_id = :face_id"),
            updates[start:start + _SIMILARITY_CHUNK],
        )
        session.commit()
    return len(updates)

@dataclass(frozen=True)
class FaceMatch:
    """How one of a person's assigned faces scores against them and against the best
    other person (None when nobody else has a gallery, or the photo predates them all)."""
    face_id: int
    similarity: float  # to the person it's assigned to
    other_person_id: int | None
    other_person_name: str | None
    other_similarity: float | None

    @property
    def gap(self) -> float:
        return (self.other_similarity or 0.0) - self.similarity


def _face_matches(session: Session, person_id: int, face_ids: list[int] | None) -> list[FaceMatch]:
    """Score the person's assigned faces against them and against every other person
    with a gallery, the way PersonFace.similarity is scored (_score_faces: own life
    stage), so the comparison is like for like. A photo from before another person was
    born never counts as looking like them. `face_ids` narrows the check to faces
    already matching the screen's other filters. Scores are computed fresh, not read
    from the cache, so a stale stored score can't hide or invent a match. Faces with
    nothing to score against their own person are left out."""
    person = session.get(Person, person_id)
    if person is None:
        return []
    rows = session.execute(_ASSIGNED_FACES_SQL, {"person_id": person_id, "only_missing": 0}).all()
    if face_ids is not None:
        wanted = set(face_ids)
        rows = [row for row in rows if row.face_id in wanted]
    embeddings = {row.face_id: load_embedding(row.embedding) for row in rows if row.embedding}
    if not embeddings:
        return []

    own_scores = _score_faces(rows, embeddings, person)
    best: list[tuple[Person, float] | None] = [None] * len(rows)
    others = (
        session.query(Person)
        .options(joinedload(Person.stage_embeddings))
        .filter(Person.id != person_id, Person.avg_embedding.isnot(None))
        .all()
    )
    for other in others:
        for index, score in enumerate(_score_faces(rows, embeddings, other, skip_before_birth=True)):
            if score is not None and (best[index] is None or score > best[index][1]):
                best[index] = (other, score)

    return [
        FaceMatch(row.face_id, own,
                  match[0].id if match else None, match[0].name if match else None, match[1] if match else None)
        for row, own, match in zip(rows, own_scores, best)
        if own is not None
    ]


def likely_misassigned_faces(
    session: Session, person_id: int, face_ids: list[int] | None = None,
) -> list[FaceMatch]:
    """The person's assigned faces that look more like someone else, biggest gap first
    -- likely wrong assignments (a sibling, say) worth reviewing.

    "More like" means the other person scores higher AND at least a plausible match
    (PLAUSIBLE_MATCH_SIMILARITY). Without that, a face that matches nobody (0.13 to its
    person, 0.14 to a sibling) was flagged on noise; those belong to unmatched_faces."""
    matches = [
        match for match in _face_matches(session, person_id, face_ids)
        if match.other_similarity is not None
        and match.other_similarity > match.similarity
        and match.other_similarity >= PLAUSIBLE_MATCH_SIMILARITY
    ]
    matches.sort(key=lambda match: (-match.gap, match.face_id))
    return matches


def unmatched_faces(
    session: Session, person_id: int, face_ids: list[int] | None = None,
) -> list[FaceMatch]:
    """The person's assigned faces that look like nobody, weakest first: below a
    plausible match (PLAUSIBLE_MATCH_SIMILARITY) for this person AND for everyone else. Often a stranger or another child filed under the wrong person, sometimes
    just a poor detection -- either way not a face this person's gallery should rest on."""
    matches = [
        match for match in _face_matches(session, person_id, face_ids)
        if match.similarity < PLAUSIBLE_MATCH_SIMILARITY
        and (match.other_similarity is None or match.other_similarity < PLAUSIBLE_MATCH_SIMILARITY)
    ]
    matches.sort(key=lambda match: (match.similarity, match.face_id))
    return matches


@dataclass(frozen=True)
class ClearedFaces:
    """What clear_faces changed: the faces reset, the photos they're on, and the
    people who lost them (whose embeddings were rebuilt)."""
    face_ids: list[int]
    media_item_ids: list[int]
    person_ids: list[int]


def clear_faces(session: Session, face_ids: list[int]) -> ClearedFaces:
    """Reset faces to UNASSIGNED: unlink them from their person and clear an
    ignored status. Faces already unassigned are left alone. Rebuilds each
    affected person's embeddings. The caller emits the media-modified event."""
    rows = (
        session.query(Face.id, Face.media_item_id, PersonFace.person_id)
        .outerjoin(PersonFace, PersonFace.face_id == Face.id)
        .filter(Face.id.in_(face_ids))
        .filter((PersonFace.face_id.isnot(None)) | (Face.status != FACE_STATUS_UNASSIGNED))
        .all()
    )
    cleared = [face_id for face_id, _media, _person in rows]
    if not cleared:
        return ClearedFaces([], [], [])
    session.query(PersonFace).filter(PersonFace.face_id.in_(cleared)).delete(synchronize_session=False)
    session.query(Face).filter(Face.id.in_(cleared)).update(
        {Face.status: FACE_STATUS_UNASSIGNED}, synchronize_session=False
    )
    session.commit()
    person_ids = sorted({person for _face, _media, person in rows if person is not None})
    for person_id in person_ids:
        update_person_embedding(person_id, session)
    return ClearedFaces(
        face_ids=cleared,
        media_item_ids=sorted({media for _face, media, _person in rows if media is not None}),
        person_ids=person_ids,
    )


@dataclass(frozen=True)
class FaceStatusProblems:
    """Faces in states no current code path produces (the health check's face
    consistency): linked to a person but not ASSIGNED, stuck PROCESSING, or
    IGNORED but still linked."""
    linked_not_assigned: int
    processing_linked: int
    processing_unlinked: int
    ignored_linked: int

    @property
    def total(self) -> int:
        return self.linked_not_assigned + self.processing_linked + self.processing_unlinked + self.ignored_linked


def _linked_face_ids():
    return select(PersonFace.face_id)


def face_status_problems(session: Session) -> FaceStatusProblems:
    linked = _linked_face_ids()

    def count(*criteria) -> int:
        return session.query(Face.id).filter(*criteria).count()

    return FaceStatusProblems(
        linked_not_assigned=count(Face.status.in_(UNDECIDED_FACE_STATUSES), Face.id.in_(linked)),
        processing_linked=count(Face.status == FACE_STATUS_PROCESSING, Face.id.in_(linked)),
        processing_unlinked=count(Face.status == FACE_STATUS_PROCESSING, Face.id.notin_(linked)),
        ignored_linked=count(Face.status == FACE_STATUS_IGNORED, Face.id.in_(linked)),
    )


def repair_face_statuses(session: Session, *, include_processing: bool) -> tuple[FaceStatusProblems, list[int]]:
    """Migrations 009 and 010 as a function: linked faces become ASSIGNED; a
    PROCESSING face becomes ASSIGNED if linked, else UNASSIGNED; an IGNORED face
    loses its person link (the ignore is the later, deliberate choice).

    PROCESSING is only repaired with `include_processing`: at runtime a queued
    assign task may legitimately hold faces PROCESSING, so the caller passes False
    while such tasks are queued or running. Returns what was repaired and the photos
    whose people changed (the unlinked IGNORED faces'); the people who lost those
    faces get their embeddings rebuilt."""
    problems = face_status_problems(session)
    if not include_processing:
        problems = FaceStatusProblems(problems.linked_not_assigned, 0, 0, problems.ignored_linked)
    linked = _linked_face_ids()
    session.query(Face).filter(Face.status.in_(UNDECIDED_FACE_STATUSES), Face.id.in_(linked)).update(
        {Face.status: FACE_STATUS_ASSIGNED}, synchronize_session=False)
    if include_processing:
        session.query(Face).filter(Face.status == FACE_STATUS_PROCESSING, Face.id.in_(linked)).update(
            {Face.status: FACE_STATUS_ASSIGNED}, synchronize_session=False)
        session.query(Face).filter(Face.status == FACE_STATUS_PROCESSING).update(
            {Face.status: FACE_STATUS_UNASSIGNED}, synchronize_session=False)
    ignored = (
        session.query(PersonFace.face_id, PersonFace.person_id, Face.media_item_id)
        .join(Face, Face.id == PersonFace.face_id)
        .filter(Face.status == FACE_STATUS_IGNORED)
        .all()
    )
    if ignored:
        session.query(PersonFace).filter(PersonFace.face_id.in_([row.face_id for row in ignored])).delete(
            synchronize_session=False)
    session.commit()
    for person_id in sorted({row.person_id for row in ignored}):
        update_person_embedding(person_id, session)
    return problems, sorted({row.media_item_id for row in ignored if row.media_item_id is not None})


def update_person_embedding(person_id: int, session):
    """Recompute a person's estimated birthdate and their per-life-stage medoid
    gallery from their assigned faces. Stage embeddings are derived data, rebuilt
    from scratch each time. Bucketing uses the effective birthdate (actual if set,
    else estimated); with no birthdate every face lands in the 'unknown' stage.

    Birthdate is a DB-side median over every face; the medoids use the daily-
    collapsed, top-N-by-confidence subset (_REP_FACES_SQL) so we deserialize at
    most MAX_REPRESENTATIVE_FACES embeddings instead of eager-loading every face.

    Rebuilding the gallery invalidates the cached PersonFace.similarity of every face
    scored against the old one, so this rescores them afterwards. When the gallery
    comes back unchanged -- the common case, since the medoids are drawn from at most
    MAX_REPRESENTATIVE_FACES and a few new faces rarely move them -- only the faces
    still missing a score are touched, not all of them."""
    try:
        person = session.get(Person, person_id)
        if person is None:
            return

        person.stage_embeddings.clear()  # delete-orphan removes old rows

        median_year = session.execute(
            _MEDIAN_BIRTH_YEAR_SQL, {"person_id": person_id}
        ).scalar()
        person.estimated_birthdate = (
            date(int(round(median_year)), 1, 1) if median_year is not None else None
        )

        rows = session.execute(
            _REP_FACES_SQL, {"person_id": person_id, "k": MAX_REPRESENTATIVE_FACES}
        ).all()
        if not rows:
            person.avg_embedding = None
            session.commit()
            # No faces left to build a gallery from, so nothing can be scored against
            # it: any surviving scores are meaningless and go back to NULL.
            recompute_person_similarities(session, person_id)
            return

        birthdate = effective_birthdate(person)  # actual wins, else the estimate above
        reps = [
            (r.face_id,
             load_embedding(r.embedding),
             life_stage(birthdate, r.year, r.estimated_age))
            for r in rows
        ]
        # Faces from before the birth year can't be this person; keep them out of the
        # gallery. If that would empty it, the birthdate itself is the likelier error,
        # so bucket every face as if there were none rather than leave the person
        # unmatchable.
        reps = [rep for rep in reps if rep[2] != STAGE_BEFORE_BIRTH] or [
            (r.face_id, emb, life_stage(None, r.year, r.estimated_age))
            for r, (_id, emb, _stage) in zip(rows, reps)
        ]

        person.avg_embedding = serialize_embedding(_medoid([emb for _id, emb, _stage in reps]))

        stages = _.group_by(reps, lambda t: t[2])
        if any(len(group) >= MIN_STAGE_FACES for group in stages.values()):
            stages = {stage: group for stage, group in stages.items() if len(group) >= MIN_STAGE_FACES}

        session.flush()  # apply the clear() before inserting fresh rows (same PK)
        for stage, group in stages.items():
            person.stage_embeddings.append(PersonEmbedding(
                life_stage=stage,
                avg_embedding=serialize_embedding(_medoid([emb for _id, emb, _stage in group])),
                included_face_ids=json.dumps([face_id for face_id, _emb, _stage in group]),
            ))

        session.commit()

        written = recompute_person_similarities(session, person_id, only_missing=False)
        logger.debug(
            f"rescored {written} face(s) for person {person_id} "
        )
    except Exception as e:
        logger.error(f"Failed to update person embedding for {person_id}", e)

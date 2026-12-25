from flask_babel import lazy_gettext
from sqlalchemy import PrimaryKeyConstraint
from yaffo.lib.db import db
from yaffo.lib.clock import utcnow
# Re-exported from common (the leaf that owns them) so existing
# `from yaffo.lib.db.models import MEDIA_TYPE_*` imports keep working.
from yaffo.lib.common import MEDIA_TYPE_PHOTO, MEDIA_TYPE_VIDEO as MEDIA_TYPE_VIDEO

MEDIA_STATUS_IMPORTED = "IMPORTED"
MEDIA_STATUS_INDEXED = "INDEXED"
# Indexing failed in a way retrying won't fix (indexing/index_errors.py). File sync
# leaves it alone until the file changes on disk or the user asks to retry.
MEDIA_STATUS_FAILED = "FAILED"

class MediaItem(db.Model):
    __tablename__ = "media_items"
    id = db.Column(db.Integer, primary_key=True)
    full_file_path = db.Column(db.String, unique=True)
    # Discriminates a photo row from a video row. Every shared column below
    # (date_taken, location, faces, tags, labels, favorite, status) applies to
    # both; the video-only columns that follow are NULL for photos.
    media_type = db.Column(db.String, nullable=False, default=MEDIA_TYPE_PHOTO)
    # Video-only metadata (see docs/development/video.md). NULL on photo rows.
    poster_path = db.Column(db.String, nullable=True)
    duration_seconds = db.Column(db.Float, nullable=True)
    width = db.Column(db.Integer, nullable=True)
    height = db.Column(db.Integer, nullable=True)
    video_codec = db.Column(db.String, nullable=True)
    # The camera's *local wall-clock* capture time (EXIF DateTimeOriginal), stored
    # naive ISO-8601 — never UTC. EXIF carries no timezone, so there is no UTC
    # instant to recover; converting only some photos (e.g. phones that record an
    # offset) would mix clocks and break time comparisons like geotag_from_neighbors.
    # Parse it back through media.photo_dates.parse_date_taken (asserts naive).
    date_taken = db.Column(db.String, nullable=True)
    year = db.Column(db.Integer, nullable=True)
    month = db.Column(db.Integer, nullable=True)
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    location_name = db.Column(db.String)
    # Capture device, derived from EXIF Make/Model at index time (e.g. "FUJIFILM
    # X-T200", "Apple iPhone 6"). The rest of the EXIF metadata is intentionally
    # not persisted; see indexing.index_photos.device_from_exif.
    device = db.Column(db.String, nullable=True)
    # EXIF orientation tag (1-8) as found on the file; 1 (or NULL, on rows indexed
    # before this column existed) means upright. Recorded for search/filtering only:
    # indexing transposes the image before detection, so face boxes and thumbnails
    # are already in upright, as-displayed pixel space and need no rotation.
    orientation = db.Column(db.Integer, nullable=True)
    # Tri-state favorite: NULL = never set (the default; exports/treat as nothing),
    # True = favorited. Toggled from the photo view; exported as a keyword only when set.
    favorite = db.Column(db.Boolean, nullable=True)
    status = db.Column(db.String, default=MEDIA_STATUS_IMPORTED)
    # Set when status is FAILED (cleared when indexing succeeds): the reason code the
    # UI translates, the English detail, when it failed, and the file's size:mtime
    # then -- file sync retries the item only once that signature changes.
    index_error = db.Column(db.String, nullable=True)
    index_error_detail = db.Column(db.Text, nullable=True)
    index_failed_at = db.Column(db.DateTime, nullable=True)
    index_failed_signature = db.Column(db.String, nullable=True)
    # Hex SHA-1 of the file's bytes, computed at index time. Sync imports match it to
    # skip files already in the library (docs/development/automation-sync-adapters.md).
    sha1 = db.Column(db.String(40), nullable=True, index=True)
    faces = db.relationship(
        "Face",
        back_populates="media_item"
    )
    tags = db.relationship(
        "Tag",
        back_populates="media_item",
        cascade="all, delete-orphan"
    )
    labels = db.relationship(
        "MediaLabel",
        back_populates="media_item",
        cascade="all, delete-orphan",
        order_by="MediaLabel.confidence.desc()",
    )

class Tag(db.Model):
    __tablename__ = "tags"
    id = db.Column(db.Integer, primary_key=True)
    media_item_id = db.Column(db.Integer, db.ForeignKey("media_items.id", ondelete="CASCADE"), nullable=False)
    tag_name = db.Column(db.String, nullable=False)
    tag_value = db.Column(db.String)
    media_item = db.relationship("MediaItem", back_populates="tags")


class ClassificationLabel(db.Model):
    """A saved search: photos that score at least `threshold` against `phrase` get the
    label. `vector` is the phrase as the search model sees it (float32); NULL until a
    worker has matched the label with the library (search/labels.py)."""
    __tablename__ = "classification_labels"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String, unique=True, nullable=False)
    phrase = db.Column(db.String, nullable=False)
    threshold = db.Column(db.Float, nullable=False)
    vector = db.Column(db.LargeBinary)
    created_at = db.Column(db.DateTime, default=utcnow)


class MediaLabel(db.Model):
    """A photo or video that a label fits, and its score against the label's phrase.
    Distinct from Tag (manual, freeform k/v): these follow from the label's cutoff."""
    __tablename__ = "media_labels"
    media_item_id = db.Column(db.Integer, db.ForeignKey("media_items.id", ondelete="CASCADE"), nullable=False)
    label_id = db.Column(db.Integer, db.ForeignKey("classification_labels.id", ondelete="CASCADE"), nullable=False)
    confidence = db.Column(db.Float)
    __table_args__ = (PrimaryKeyConstraint("media_item_id", "label_id"),)
    media_item = db.relationship("MediaItem", back_populates="labels")
    label = db.relationship("ClassificationLabel")

class MediaEmbedding(db.Model):
    """What the search model computed for a photo, or for one sampled frame of a video: a
    float16 vector (search/search_model.py). NULL when the file couldn't be read. Ids are
    never reused, so the highest one shows whether anything was added."""
    __tablename__ = "media_embeddings"
    __table_args__ = (db.UniqueConstraint("media_item_id", "frame"), {"sqlite_autoincrement": True})
    id = db.Column(db.Integer, primary_key=True)
    media_item_id = db.Column(db.Integer, db.ForeignKey("media_items.id", ondelete="CASCADE"), nullable=False)
    frame = db.Column(db.Integer, nullable=False, default=0)
    vector = db.Column(db.LargeBinary)


FACE_STATUS_UNASSIGNED = "UNASSIGNED"
FACE_STATUS_PROCESSING = "PROCESSING"
FACE_STATUS_ASSIGNED = "ASSIGNED"
FACE_STATUS_IGNORED = "IGNORED"            # by the user: Yaffo never changes it
FACE_STATUS_AUTO_IGNORED = "AUTO_IGNORED"  # by Yaffo: still open to being matched or suggested
# Faces nobody has decided about, which Yaffo may assign or suggest.
UNDECIDED_FACE_STATUSES = (FACE_STATUS_UNASSIGNED, FACE_STATUS_AUTO_IGNORED)
IGNORED_FACE_STATUSES = (FACE_STATUS_IGNORED, FACE_STATUS_AUTO_IGNORED)

class Face(db.Model):
    __tablename__ = "faces"
    id = db.Column(db.Integer, primary_key=True)
    embedding = db.Column(db.LargeBinary)
    full_file_path = db.Column(db.String, unique=True)
    media_item_id = db.Column(db.Integer, db.ForeignKey("media_items.id"))
    status = db.Column(db.String)
    # Predicted age at the time the photo was taken (InsightFace genderage); used,
    # aggregated over a person's faces, to estimate their birthdate.
    estimated_age = db.Column(db.Float)
    # InsightFace genderage prediction: 0 = female, 1 = male.
    gender = db.Column(db.Integer)
    # SCRFD detection confidence (0-1); low values flag blurry/occluded/false faces.
    det_score = db.Column(db.Float)
    # Face bounding box coordinates (top/right/bottom/left, from face detection)
    location_top = db.Column(db.Integer)
    location_right = db.Column(db.Integer)
    location_bottom = db.Column(db.Integer)
    location_left = db.Column(db.Integer)

    @property
    def region(self) -> dict[str, int] | None:
        """The detection box in source-image pixels, for components/face_preview.js."""
        box = {"top": self.location_top, "right": self.location_right,
               "bottom": self.location_bottom, "left": self.location_left}
        return None if None in box.values() else box

    # Relationships
    # One-to-one with PersonFace
    person_face = db.relationship(
        "PersonFace",
        back_populates="face",
        uselist=False,
        cascade="all, delete-orphan"
    )
    media_item = db.relationship("MediaItem", back_populates="faces")
    people = db.relationship(
        "Person",
        secondary="people_face",
        back_populates="faces",
        overlaps="person_face,person,face,person_faces",
    )

class Person(db.Model):
    __tablename__ = "people"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String)
    # User-specified gender: 0 = female, 1 = male. When NULL, filters fall back
    # to the InsightFace estimate stored on each associated Face.
    gender = db.Column(db.Integer, nullable=True)
    avg_embedding = db.Column(db.LargeBinary)
    # User-entered actual birthdate (wins for life-stage bucketing) and the
    # birthdate estimated from the person's faces' predicted ages.
    birthdate = db.Column(db.Date)
    estimated_birthdate = db.Column(db.Date)
    # The face on the person's card (person_cover_repository): the user's choice, or the
    # one the pick_covers task found best. cover_signature is the faces it chose from, so
    # it looks again when they change.
    cover_face_id = db.Column(db.Integer)
    cover_is_chosen = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    cover_signature = db.Column(db.String)
    # Relationship to faces through bridge table
    faces = db.relationship(
        "Face",
        secondary="people_face",
        back_populates="people",
        overlaps="person_face,person,face,person_faces",
    )
    # One representative (medoid) embedding per life stage (baby/child/teen/...).
    stage_embeddings = db.relationship(
        "PersonEmbedding",
        back_populates="person",
        cascade="all, delete-orphan"
    )
    person_faces = db.relationship(
        "PersonFace", back_populates="person", cascade="all, delete-orphan", overlaps="faces,people"
    )


class PersonEmbedding(db.Model):
    __tablename__ = "people_embeddings"
    person_id = db.Column(db.Integer, db.ForeignKey("people.id"), primary_key=True)
    life_stage = db.Column(db.String, primary_key=True)
    included_face_ids = db.Column(db.Text)
    avg_embedding = db.Column(db.LargeBinary)
    person = db.relationship(
        "Person",
        back_populates="stage_embeddings"
    )
    __table_args__ = (
        PrimaryKeyConstraint("person_id", "life_stage"),
    )

class PersonFace(db.Model):
    __tablename__ = "people_face"

    person_id = db.Column(db.Integer, db.ForeignKey("people.id"), nullable=False)
    face_id = db.Column(db.Integer, db.ForeignKey("faces.id"),  primary_key=True, unique=True, nullable=False)

    similarity = db.Column(db.Float)

    face = db.relationship("Face", back_populates="person_face", uselist=False, overlaps="faces,people")
    person = db.relationship("Person", back_populates="person_faces", overlaps="faces,people")


SUGGESTION_OPEN = "OPEN"
SUGGESTION_DISMISSED = "DISMISSED"


class RejectedMatch(db.Model):
    """The user said this face isn't this person, so auto-assign must not decide it is."""
    __tablename__ = "rejected_matches"
    face_id = db.Column(db.Integer, db.ForeignKey("faces.id", ondelete="CASCADE"), primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey("people.id", ondelete="CASCADE"), primary_key=True)


class SuggestedPerson(db.Model):
    """Someone unknown who keeps turning up, for the user to name (faces/suggested_people).

    Every run replaces the OPEN ones. A DISMISSED one stays, without its faces: its
    embedding is how later faces of that person are recognized and not suggested again.
    An id only ever means one person, so a page showing an old suggestion can't act on
    someone else: a run keeps it for the same person, and never reuses it."""
    __tablename__ = "suggested_people"
    __table_args__ = {"sqlite_autoincrement": True}
    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String, nullable=False, default=SUGGESTION_OPEN)
    embedding = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class SuggestedPersonFace(db.Model):
    __tablename__ = "suggested_people_faces"
    face_id = db.Column(db.Integer, db.ForeignKey("faces.id", ondelete="CASCADE"), primary_key=True)
    suggestion_id = db.Column(db.Integer, db.ForeignKey("suggested_people.id", ondelete="CASCADE"),
                              nullable=False, index=True)


JOB_STATUS_PENDING = "PENDING"
JOB_STATUS_RUNNING = "RUNNING"
JOB_STATUS_COMPLETED = "COMPLETED"
JOB_STATUS_CANCELLED = "CANCELLED"
JOB_STATUS_FAILED = "FAILED"


class Job(db.Model):
    __tablename__ = "jobs"

    id = db.Column(db.String, primary_key=True)
    name = db.Column(db.String, nullable=False)
    status = db.Column(db.String, nullable=False, default=JOB_STATUS_PENDING)

    # Set when this job is a run of an automation; NULL for user-initiated jobs.
    # Reuses the job machinery as the automation's run state/history.
    automation_id = db.Column(
        db.Integer, db.ForeignKey("automations.id", ondelete="SET NULL"), nullable=True
    )

    task_count = db.Column(db.Integer, default=0)
    completed_count = db.Column(db.Integer, default=0)
    cancelled_count = db.Column(db.Integer, default=0)
    error_count = db.Column(db.Integer, default=0)

    started_at = db.Column(db.DateTime)
    completed_at = db.Column(db.DateTime)
    # Projected finish, recomputed on every progress tick from the rate since
    # started_at (db/repositories/job_repository.py). NULL until there's a rate.
    estimated_completed_at = db.Column(db.DateTime)

    error = db.Column(db.Text)
    message = db.Column(db.Text)
    job_data = db.Column(db.Text)
    results = db.relationship("JobResult", back_populates="job", cascade="all, delete-orphan")
    automation = db.relationship("Automation", back_populates="jobs")

    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    def to_dict(self):
        progress = 0
        if self.task_count > 0:
            progress = int((self.completed_count / self.task_count) * 100)

        return {
            'id': self.id,
            'name': self.name,
            'status': self.status,
            'task_count': self.task_count,
            'completed_count': self.completed_count,
            'cancelled_count': self.cancelled_count,
            'error_count': self.error_count,
            'progress': progress,
            'started_at': self.started_at.isoformat() if self.started_at else None,
            'completed_at': self.completed_at.isoformat() if self.completed_at else None,
            'estimated_completed_at': (
                self.estimated_completed_at.isoformat() if self.estimated_completed_at else None),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'error': self.error,
            'message': self.message,
        }

    def to_dict_with_view_props(self, has_results: bool = False, results_route: str | None = None):
        """Convert job to dict with view-specific properties"""
        job_dict = self.to_dict()
        # For the job card's translated text (kind, action, problem, Details); kept out
        # of to_dict, which is served as JSON.
        job_dict['job_data'] = self.job_data
        job_dict['has_results'] = has_results
        job_dict['results_route'] = results_route
        return job_dict

class JobResult(db.Model):
    __tablename__ = "job_results"

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.String, db.ForeignKey("jobs.id"), nullable=False)
    task_id = db.Column(db.String, nullable=False, unique=True)
    result_data = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow)

    job = db.relationship("Job", back_populates="results")

class ApplicationSettings(db.Model):
    __tablename__ = "application_settings"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String, unique=True, nullable=False)
    type = db.Column(db.String, nullable=False)
    value = db.Column(db.String)


# Automations: a named unit of functionality that runs on a schedule or in
# response to events. Two tiers (mirrors the theme registry): **system** ones
# ship with the app, are code-backed (a `handler` key into
# automation.registry.HANDLERS) and route-locked against edit/delete;
# **custom** ones are AI-generated at runtime, carry their logic in `code`, and
# move through a generation status like themes/page_versions. A *run* of an
# automation reuses the Job table (jobs.automation_id), so the existing job UI /
# progress machinery is the run history.

# Generation status for custom automations (system rows are READY/ACCEPTED).
AUTOMATION_STATUS_IN_PROGRESS = "IN_PROGRESS"
AUTOMATION_STATUS_READY = "READY"
AUTOMATION_STATUS_FAILED = "FAILED"
AUTOMATION_STATUS_ACCEPTED = "ACCEPTED"

# How a trigger fires its automation.
TRIGGER_TYPE_SCHEDULE = "schedule"   # cron + next_run_at, driven by the dispatcher
TRIGGER_TYPE_EVENT = "event"         # an emitted domain event (see EVENTS)

# The fixed catalog of events an automation can subscribe to. Emission/dispatch
# for these is a later step; the constants pin the contract triggers reference.
EVENT_MEDIA_IMPORTED = "media_imported"
EVENT_MEDIA_INDEXED = "media_indexed"
EVENT_DUPLICATES_FOUND = "duplicates_found"
EVENT_MEDIA_MODIFIED = "media_modified"
EVENT_MEDIA_LABELED = "media_labeled"
EVENT_ALBUM_CHANGED = "album_changed"
EVENT_MEDIA_DELETED = "media_deleted"
EVENT_DEVICE_ONLINE = "device_online"
EVENTS = {
    EVENT_MEDIA_IMPORTED: "Media imported",
    EVENT_MEDIA_INDEXED: "Media indexed",
    EVENT_DUPLICATES_FOUND: "Duplicates found",
    EVENT_MEDIA_MODIFIED: "Media modified",
    EVENT_MEDIA_LABELED: "Media labeled",
    EVENT_ALBUM_CHANGED: "Album changed",
    EVENT_MEDIA_DELETED: "Media deleted",
    EVENT_DEVICE_ONLINE: "Paired device came online",
}

# album_changed payload `change` values.
ALBUM_CHANGE_ADDED = "added"
ALBUM_CHANGE_REMOVED = "removed"
ALBUM_CHANGE_RENAMED = "renamed"
ALBUM_CHANGE_DELETED = "deleted"

# Handler keys for system automations (registry in automation.registry).
AUTOMATION_HANDLER_FILE_SYNC = "file_sync"
AUTOMATION_HANDLER_AUTO_ASSIGN_FACES = "auto_assign_faces"
AUTOMATION_HANDLER_DUPLICATE_SCAN = "duplicate_scan"
AUTOMATION_HANDLER_EXPORT_PHOTO_TAG = "export_photo_tag"
AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME = "assign_location_name"
AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS = "geotag_from_neighbors"
AUTOMATION_HANDLER_SUGGEST_PEOPLE = "suggest_people"
AUTOMATION_HANDLER_PREPARE_SEARCH = "prepare_search"

# Default match threshold for the auto-assign-faces automation, on the SAME 0-100
# UI similarity scale as the face screens (0 = least similar, 100 = most similar;
# overridable via Automation.config["threshold"]). The task scales it to a cosine
# cutoff on the face model's fixed similarity band (similarity.SIMILARITY_BANDS):
# 40 = cosine 0.38 for buffalo_l. Look-alikes can score that high, but rarely while
# also being clearly ahead of everyone else (faces/match_rule.py).
AUTO_ASSIGN_FACES_DEFAULT_THRESHOLD = 40

# Default window (minutes) within which the geotag-from-neighbors automation borrows
# a GPS-tagged photo's coordinates (overridable via config["max_minutes"]).
GEOTAG_FROM_NEIGHBORS_DEFAULT_MINUTES = 30


# Localized display name + description for each built-in (system) automation, keyed by
# slug. The DB still stores the English name/description the migration seeded (the
# stable English source), but the UI shows these lazy_gettext strings so a system
# automation's name/description localizes per request. The source strings mirror the
# seeded English exactly, so the `en` locale renders identically. Custom (AI-authored)
# automations are not in here — their names are user data and are shown verbatim.
# Outside an app context a lazy string resolves to its English source.
SYSTEM_AUTOMATION_TEXT: dict[str, tuple] = {
    AUTOMATION_HANDLER_FILE_SYNC: (
        lazy_gettext("File sync"),
        lazy_gettext("Reconcile the photo index with the files on disk."),
    ),
    AUTOMATION_HANDLER_AUTO_ASSIGN_FACES: (
        lazy_gettext("Auto-assign faces"),
        lazy_gettext(
            "When a photo is indexed, assign each detected face to the one person it "
            "matches above the threshold."
        ),
    ),
    AUTOMATION_HANDLER_EXPORT_PHOTO_TAG: (
        lazy_gettext("Export photo tag"),
        lazy_gettext(
            "When a photo is modified, write its people and/or location tags back into "
            "the photo file."
        ),
    ),
    AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME: (
        lazy_gettext("Assign location name"),
        lazy_gettext(
            "When a photo is indexed, name its location from GPS — reuse a nearby named "
            "photo's name, then fall back to an OpenStreetMap lookup."
        ),
    ),
    AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS: (
        lazy_gettext("Geotag from neighbors"),
        lazy_gettext(
            "When a photo is indexed, give a GPS-less photo the coordinates of the "
            "closest-in-time photo that has GPS (e.g. a camera shot taken alongside "
            "phone shots)."
        ),
    ),
    AUTOMATION_HANDLER_DUPLICATE_SCAN: (
        lazy_gettext("Duplicate scan"),
        lazy_gettext(
            "Scan your indexed photos for duplicates on a schedule — results appear in "
            "the Remove Duplicates tool."
        ),
    ),
    AUTOMATION_HANDLER_SUGGEST_PEOPLE: (
        lazy_gettext("Suggest people"),
        lazy_gettext(
            "After photos are indexed, find unknown faces that keep turning up and "
            "suggest them on the People page for you to name."
        ),
    ),
    AUTOMATION_HANDLER_PREPARE_SEARCH: (
        lazy_gettext("Prepare photo search"),
        lazy_gettext(
            "Look at each photo and video once, so you can find it by describing what it "
            "shows, and give it the labels that fit."
        ),
    ),
}


class Automation(db.Model):
    """A schedulable / event-driven unit of functionality (the definition).

    System automations (`is_system`) are code-backed via `handler` and locked in
    the UI; custom automations carry AI-generated Starlark. `published_code` is the
    live code the dispatchers run; `working_code` is the in-progress draft the
    builder edits before publishing (like a page's published vs working version).
    `enabled` is the master switch; per-trigger toggles live on the triggers. Runs
    are Job rows pointing back via jobs.automation_id; the build chat is the
    Conversation rows pointing back via conversations.automation_id."""

    __tablename__ = "automations"

    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String, unique=True, nullable=False)
    name = db.Column(db.String, nullable=False)
    description = db.Column(db.String)
    is_system = db.Column(db.Boolean, nullable=False, default=False)
    enabled = db.Column(db.Boolean, nullable=False, default=False)
    handler = db.Column(db.String)          # system: key into HANDLERS; custom: NULL
    published_code = db.Column(db.Text)     # custom: the live Starlark; system: NULL
    working_code = db.Column(db.Text)       # custom: the in-progress draft; system: NULL
    config = db.Column(db.JSON)             # system: runtime-tunable settings (e.g. a threshold); custom: NULL
    # Sync automations only: {"config": SyncConfig, "runtime": SyncRuntime} (yaffo/lib/sync/schemas.py).
    # A non-NULL value routes the automation to the sync engine.
    sync = db.Column(db.JSON)
    status = db.Column(db.String, nullable=False, default=AUTOMATION_STATUS_READY)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    triggers = db.relationship(
        "AutomationTrigger", back_populates="automation", cascade="all, delete-orphan"
    )
    jobs = db.relationship("Job", back_populates="automation")
    messages = db.relationship(
        "Conversation",
        back_populates="automation",
        cascade="all, delete-orphan",
        order_by="Conversation.id",
    )

    @property
    def display_name(self) -> str:
        """The name to show in the UI: the localized text for a built-in automation,
        else the stored (user/AI-authored) name verbatim."""
        text = SYSTEM_AUTOMATION_TEXT.get(self.slug) if self.is_system else None
        return str(text[0]) if text else self.name

    @property
    def display_description(self) -> str | None:
        """The description to show in the UI: the localized text for a built-in
        automation, else the stored description verbatim."""
        text = SYSTEM_AUTOMATION_TEXT.get(self.slug) if self.is_system else None
        return str(text[1]) if text else self.description

    @property
    def is_sync(self) -> bool:
        return self.sync is not None

    def to_dict(self):
        return {
            'id': self.id,
            'slug': self.slug,
            'name': self.name,
            'description': self.description,
            'is_system': self.is_system,
            'enabled': self.enabled,
            'handler': self.handler,
            'config': self.config,
            'status': self.status,
            'triggers': [t.to_dict() for t in self.triggers],
        }


class AutomationTrigger(db.Model):
    """When an automation runs. A schedule trigger carries `cron` and the
    dispatcher bookkeeping (`next_run_at`/`last_run_at`); an event trigger carries
    `event_type`. `config` holds per-trigger JSON (event filters / handler args).
    Firing keys off `next_run_at <= now`, not exact cron-matching, so a due
    schedule still runs on the first dispatcher tick after its slot."""

    __tablename__ = "automation_triggers"

    id = db.Column(db.Integer, primary_key=True)
    automation_id = db.Column(
        db.Integer, db.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False
    )
    trigger_type = db.Column(db.String, nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    cron = db.Column(db.String)
    next_run_at = db.Column(db.DateTime)
    last_run_at = db.Column(db.DateTime)
    event_type = db.Column(db.String)
    config = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    automation = db.relationship("Automation", back_populates="triggers")

    def to_dict(self):
        return {
            'id': self.id,
            'automation_id': self.automation_id,
            'trigger_type': self.trigger_type,
            'enabled': self.enabled,
            'cron': self.cron,
            'event_type': self.event_type,
            'config': self.config,
            'next_run_at': self.next_run_at.isoformat() if self.next_run_at else None,
            'last_run_at': self.last_run_at.isoformat() if self.last_run_at else None,
        }


# Sync adapter roles and statuses (docs/development/automation-sync-adapters.md).
SYNC_ROLE_SOURCE = "source"
SYNC_ROLE_TARGET = "target"
SYNC_ADAPTER_STATUS_DRAFT = "draft"
SYNC_ADAPTER_STATUS_READY = "ready"
SYNC_ADAPTER_STATUS_INVALID = "invalid"

# Built-in adapters: Python handlers instead of Starlark code, no account.
SYNC_HANDLER_FOLDER_SOURCE = "folder_source"
SYNC_HANDLER_FOLDER_TARGET = "folder_target"
SYNC_HANDLER_PEER_SOURCE = "peer_source"
SYNC_PROVIDER_LOCAL = "local"
SYNC_PROVIDER_PEER = "peer"

# sync_items.status. Stored as codes; the UI translates them.
SYNC_ITEM_IMPORTED = "imported"
SYNC_ITEM_LINKED_EXISTING = "linked_existing"
SYNC_ITEM_SKIPPED = "skipped"
SYNC_ITEM_DELETED_AT_SOURCE = "deleted_at_source"
SYNC_ITEM_PENDING = "pending"
SYNC_ITEM_SENT = "sent"
SYNC_ITEM_FAILED = "failed"
SYNC_ITEM_REMOVING = "removing"
SYNC_ITEM_REMOVED = "removed"
SYNC_ITEM_REMOVED_REMOTELY = "removed_remotely"
SYNC_ITEM_CANT_REMOVE = "cant_remove"


class SyncAdapter(db.Model):
    """One adapter: the code (or, for a built-in, the Python `handler`) for one
    direction against one provider. Built-ins and presets are seeded and read-only;
    custom adapters (Phase 4) are written in the builder. Syncs reference a row by id
    from their `automations.sync` JSON."""

    __tablename__ = "sync_adapters"

    id = db.Column(db.Integer, primary_key=True)
    slug = db.Column(db.String, unique=True, nullable=False)
    name = db.Column(db.String, nullable=False)
    role = db.Column(db.String, nullable=False)
    provider = db.Column(db.String, nullable=False)
    is_preset = db.Column(db.Boolean, nullable=False, default=False)
    preset_version = db.Column(db.String, nullable=True)
    handler = db.Column(db.String, nullable=True)
    working_code = db.Column(db.Text, nullable=True)
    published_code = db.Column(db.Text, nullable=True)
    working = db.Column(db.JSON, nullable=True)
    published = db.Column(db.JSON, nullable=True)
    grants = db.Column(db.JSON, nullable=False, default=list)
    doc_domains = db.Column(db.JSON, nullable=False, default=list)
    app_secret_ref = db.Column(db.String, nullable=True)
    test_connection_key = db.Column(db.String, nullable=True)
    status = db.Column(db.String, nullable=False, default=SYNC_ADAPTER_STATUS_READY)
    # A custom adapter's builder run (AUTOMATION_STATUS_*: IN_PROGRESS / READY /
    # FAILED); NULL for built-ins and presets.
    builder_status = db.Column(db.String, nullable=True)
    # The test account the user let the builder read through live (its connection
    # key); NULL until they allow it. See the service builder's permissions.
    live_reads_key = db.Column(db.String, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    # The builder chat. SQLite doesn't enforce conversations' ON DELETE CASCADE here,
    # and a deleted adapter's id is reused, so without this a new service would open
    # with the deleted one's chat and permission answers.
    messages = db.relationship("Conversation", cascade="all, delete-orphan", order_by="Conversation.id")


class SyncItem(db.Model):
    """One item a sync has seen (source) or sent (target); the per-item ledger.
    Unique on (automation, item_key), which makes re-listing and re-pushing
    idempotent. For targets the row is also the intent log: written `pending` before
    the push, resolved after; a run that dies leaves it `pending` for the next run to
    reconcile.

    item_key: sources -> the record's source_id; targets with one destination ->
    f"{media_item_id}"; targets routing to many -> f"{media_item_id}:{target}".
    media_item_id is NULLed when the photo is deleted (explicitly: SQLite foreign keys
    are off), after a target row was set to `removing` in the same transaction. Hook
    items and results identify a row by its id (`key`)."""

    __tablename__ = "sync_items"

    id = db.Column(db.Integer, primary_key=True)
    automation_id = db.Column(
        db.Integer, db.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False
    )
    item_key = db.Column(db.String, nullable=False)
    media_item_id = db.Column(
        db.Integer, db.ForeignKey("media_items.id", ondelete="SET NULL"), nullable=True
    )
    remote_id = db.Column(db.String, nullable=True)
    target = db.Column(db.String, nullable=True)
    fingerprint = db.Column(db.String, nullable=True)
    status = db.Column(db.String, nullable=False)
    error_code = db.Column(db.String, nullable=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    run_id = db.Column(db.String, db.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    details = db.Column(db.JSON, nullable=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("automation_id", "item_key", name="uq_sync_items_automation_key"),
        db.Index("ix_sync_items_status", "automation_id", "status"),
        db.Index("ix_sync_items_media_item", "media_item_id"),
        db.Index("ix_sync_items_updated", "automation_id", "updated_at"),
    )


# PageVersion generation state machine (see docs/development/ai-page-builder.md).
# A version is either "working" (IN_PROGRESS/READY/FAILED) or a committed snapshot
# (ACCEPTED); CANCELLED is transient — cancelled versions are deleted.
PAGE_VERSION_STATUS_IN_PROGRESS = "IN_PROGRESS"
PAGE_VERSION_STATUS_READY = "READY"
PAGE_VERSION_STATUS_FAILED = "FAILED"
PAGE_VERSION_STATUS_ACCEPTED = "ACCEPTED"
PAGE_VERSION_STATUS_CANCELLED = "CANCELLED"

# Conversation entry kinds. `user`/`assistant` are real chat turns (the only kinds
# fed back to the model); `status` is a tool-progress line ("Creating widget…") and
# `error` a failure line — both UI-only annotations persisted so the polled feed can
# replay the full back-and-forth, not just a live stream.
CONVERSATION_TYPE_USER = "user"
CONVERSATION_TYPE_ASSISTANT = "assistant"
CONVERSATION_TYPE_STATUS = "status"
CONVERSATION_TYPE_ERROR = "error"
# The service builder: a Test the user ran (with live reads). Shown in the chat, and the
# latest one goes to the model with the next request; not replayed as a turn.
CONVERSATION_TYPE_TEST = "test"
# The service builder asking the user for a permission (reading docs from new
# domains, live reads); the content is JSON with its state. Shown as a card.
CONVERSATION_TYPE_PERMISSION = "permission"

# Kinds that are real conversational turns (rebuilt as model context on a follow-up
# / copied on fork); the rest are display-only annotations.
CONVERSATION_MODEL_TYPES = (CONVERSATION_TYPE_USER, CONVERSATION_TYPE_ASSISTANT)


class CustomPage(db.Model):
    __tablename__ = "custom_pages"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String, nullable=False, default="Untitled Page")
    subtitle = db.Column(db.String, nullable=False, default="")
    show_title = db.Column(db.Boolean, nullable=False, default=True)
    # Position in the nav's Pages strip; lower sorts first (see list_pages).
    tab_order = db.Column(db.Integer, nullable=False, default=0)
    # The live version shown in presentation, and the in-flight version a chat run
    # is generating into (or NULL — its presence is the UI-lock predicate). Plain
    # pointers into page_versions; the page <-> version relationship is circular, so
    # these use post_update to let the flush order them after the version exists.
    # use_alter marks this as a known cycle (page -> version -> page) so metadata DDL
    # can sort the DROP without warning; the real schema is init_db.py's raw SQL.
    published_version_id = db.Column(
        db.Integer, db.ForeignKey("page_versions.id", use_alter=True, name="fk_custom_pages_published_version"), nullable=True
    )
    working_version_id = db.Column(
        db.Integer, db.ForeignKey("page_versions.id", use_alter=True, name="fk_custom_pages_working_version"), nullable=True
    )
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    versions = db.relationship(
        "PageVersion",
        back_populates="page",
        cascade="all, delete-orphan",
        foreign_keys="PageVersion.page_id",
    )
    published_version = db.relationship(
        "PageVersion", foreign_keys=[published_version_id], post_update=True
    )
    working_version = db.relationship(
        "PageVersion", foreign_keys=[working_version_id], post_update=True
    )

    # Widgets and the conversation are version-scoped now; presentation/design read
    # through the published version so callers keep using page.widgets/page.messages.
    @property
    def widgets(self):
        return self.published_version.widgets if self.published_version else []

    @property
    def messages(self):
        return self.published_version.messages if self.published_version else []


class PageVersion(db.Model):
    __tablename__ = "page_versions"

    id = db.Column(db.Integer, primary_key=True)
    page_id = db.Column(db.Integer, db.ForeignKey("custom_pages.id", ondelete="CASCADE"), nullable=False)
    status = db.Column(db.String, nullable=False, default=PAGE_VERSION_STATUS_READY)
    # The version this was forked from — lineage for a possible future revert.
    parent_version_id = db.Column(db.Integer, db.ForeignKey("page_versions.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    started_at = db.Column(db.DateTime, nullable=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    error = db.Column(db.Text, nullable=True)

    page = db.relationship("CustomPage", back_populates="versions", foreign_keys=[page_id])
    widgets = db.relationship(
        "Widget",
        back_populates="version",
        cascade="all, delete-orphan",
        # No list order of its own — widgets are placed on a 2D grid; iterate in
        # reading order (top-to-bottom, left-to-right) for deterministic rendering.
        order_by="(Widget.grid_y, Widget.grid_x)",
    )
    messages = db.relationship(
        "Conversation",
        back_populates="version",
        cascade="all, delete-orphan",
        order_by="Conversation.id",
    )


class Widget(db.Model):
    __tablename__ = "widgets"

    # GUID minted server-side by the tool or client-side for manual adds, so a
    # draft's id is stable from creation through Save. Identity is per-version: a
    # fork copies a widget into a new version keeping its GUID, so the same GUID
    # recurs across versions (the same widget evolving) -- hence the composite PK.
    id = db.Column(db.String, primary_key=True)
    version_id = db.Column(
        db.Integer, db.ForeignKey("page_versions.id", ondelete="CASCADE"),
        primary_key=True, nullable=False,
    )
    title = db.Column(db.String, default="Untitled widget")
    data_query = db.Column(db.JSON, default=dict)  # named queries (author / AI-defined)
    state = db.Column(db.JSON, default=dict)  # widget-owned persisted UI state
    html = db.Column(db.Text, default="")
    css = db.Column(db.Text, default="")
    js = db.Column(db.Text, default="")
    grid_x = db.Column(db.Integer, default=0)
    grid_y = db.Column(db.Integer, default=0)
    grid_w = db.Column(db.Integer, default=4)
    grid_h = db.Column(db.Integer, default=3)

    version = db.relationship("PageVersion", back_populates="widgets")


# P2P device sharing (docs/development/p2p-sharing.md). Trust state of a paired
# peer: every incoming request re-checks it, so flipping to revoked is the
# enforcement (soft revocation — files already pulled stay pulled).
TRUST_STATE_TRUSTED = "trusted"
TRUST_STATE_REVOKED = "revoked"

# What a share grant scopes: a whole media dir, a folder subtree within one, or
# a curated album (migration 007).
GRANT_SCOPE_MEDIA_DIR = "media_dir"
GRANT_SCOPE_FOLDER = "folder"
GRANT_SCOPE_ALBUM = "album"


class KnownDevice(db.Model):
    """A paired peer device — one row per pairing (TOFU trust anchor).

    `device_id` is the self-authenticating hash of `pubkey` (see yaffo.p2p.identity);
    signatures and certificate pins verify against the stored pubkey, never against
    anything a request carries. Presence is never persisted — the hub's open
    WebSockets are the source of truth; only `last_seen_at` is recorded."""

    __tablename__ = "known_devices"

    device_id = db.Column(db.String, primary_key=True)
    pubkey = db.Column(db.String, nullable=False)  # urlsafe-b64 uncompressed-point P-256
    display_name = db.Column(db.String)  # peer-supplied at pairing, locally editable
    trust_state = db.Column(db.String, nullable=False, default=TRUST_STATE_TRUSTED)
    paired_at = db.Column(db.DateTime, default=utcnow)
    last_seen_at = db.Column(db.DateTime, nullable=True)
    revoked_at = db.Column(db.DateTime, nullable=True)  # audit trail for the revoked flip

    grants = db.relationship("ShareGrant", back_populates="peer", cascade="all, delete-orphan")


class ShareGrant(db.Model):
    """One (peer, scope) authorization. Pairing grants access to nothing; a grant
    is what lets one trusted peer pull one scope. Enforced at request time by the
    serving device, so revocation (an update, not a delete — the UI can show
    history) takes effect on the peer's next pull. Shape rule (enforced by the
    repository): media_dir ⇒ media_dir_id set; folder ⇒ media_dir_id +
    relative_path set; album ⇒ album_id set; other scope columns NULL."""

    __tablename__ = "share_grants"

    id = db.Column(db.Integer, primary_key=True)
    peer_device_id = db.Column(
        db.String, db.ForeignKey("known_devices.device_id", ondelete="CASCADE"), nullable=False
    )
    scope_type = db.Column(db.String, nullable=False)
    # Media-dir GUID. No DB-level FK possible — the registry lives in the
    # application_settings `media_dirs` JSON — so the repository validates it and
    # grants on since-removed dirs are inert.
    media_dir_id = db.Column(db.String, nullable=True)
    relative_path = db.Column(db.String, nullable=True)  # folder scope: POSIX-style subtree prefix
    album_id = db.Column(db.Integer, db.ForeignKey("albums.id"), nullable=True)  # album scope
    created_at = db.Column(db.DateTime, default=utcnow)
    revoked_at = db.Column(db.DateTime, nullable=True)  # active grant ⇔ revoked_at IS NULL

    peer = db.relationship("KnownDevice", back_populates="grants")
    album = db.relationship("Album")


class Album(db.Model):
    """A curated collection of media items. Membership is explicit (album_items),
    never derived from a filter — an album is what the user put in it. The cover
    is optional; the UI falls back to the first member, so an album always has a
    cover conceptually without one being stored."""

    __tablename__ = "albums"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String, nullable=False, unique=True)
    description = db.Column(db.String, nullable=True)
    cover_media_item_id = db.Column(
        db.Integer, db.ForeignKey("media_items.id", ondelete="SET NULL"), nullable=True
    )
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    items = db.relationship(
        "AlbumItem", back_populates="album", cascade="all, delete-orphan", order_by="AlbumItem.position"
    )
    cover = db.relationship("MediaItem", foreign_keys=[cover_media_item_id])


class AlbumItem(db.Model):
    """One photo's membership in one album. The composite PK makes a duplicate
    membership impossible at the storage layer, so bulk add is an INSERT OR
    IGNORE rather than a read-then-write."""

    __tablename__ = "album_items"

    album_id = db.Column(db.Integer, db.ForeignKey("albums.id", ondelete="CASCADE"), nullable=False)
    media_item_id = db.Column(
        db.Integer, db.ForeignKey("media_items.id", ondelete="CASCADE"), nullable=False
    )
    position = db.Column(db.Integer, nullable=False, default=0)  # manual ordering within the album
    added_at = db.Column(db.DateTime, default=utcnow)

    __table_args__ = (PrimaryKeyConstraint("album_id", "media_item_id"),)

    album = db.relationship("Album", back_populates="items")
    media_item = db.relationship("MediaItem")


class Conversation(db.Model):
    __tablename__ = "conversations"

    id = db.Column(db.Integer, primary_key=True)
    # A conversation message belongs to exactly one owner: a page version (the page
    # builder), an automation (the automation builder) or a custom sync adapter (the
    # service builder). Every FK is nullable;
    # the owning feature sets one.
    version_id = db.Column(db.Integer, db.ForeignKey("page_versions.id", ondelete="CASCADE"), nullable=True)
    automation_id = db.Column(db.Integer, db.ForeignKey("automations.id", ondelete="CASCADE"), nullable=True)
    sync_adapter_id = db.Column(db.Integer, db.ForeignKey("sync_adapters.id", ondelete="CASCADE"), nullable=True)
    # CONVERSATION_TYPE_*: user | assistant | status | error. `status`/`error` are
    # display-only; only user/assistant are replayed to the model.
    type = db.Column(db.String, nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    version = db.relationship("PageVersion", back_populates="messages")
    automation = db.relationship("Automation", back_populates="messages")


# The in-app assistant (docs/development/ai-assistant.md). A conversation is IDLE
# between turns, RUNNING while a queued run works on its latest message, and FAILED
# when that run errored; the next message starts a new run either way.
ASSISTANT_STATUS_IDLE = "IDLE"
ASSISTANT_STATUS_RUNNING = "RUNNING"
ASSISTANT_STATUS_FAILED = "FAILED"

# Transcript entry kinds. `user`/`assistant` are the turns replayed to the model on
# the next run; `tool` records a tool call (name, input, a display summary, and the
# doc sources it returned) and `error` a failure line — both display-only.
ASSISTANT_EVENT_USER = "user"
ASSISTANT_EVENT_ASSISTANT = "assistant"
ASSISTANT_EVENT_TOOL = "tool"
ASSISTANT_EVENT_WEB_PERMISSION = "web_permission"
ASSISTANT_EVENT_ERROR = "error"
# A change plan was decided or finished (approved, declined, undone, expired): the
# chat's card follows the plan row, and the model sees the outcome on its next run.
ASSISTANT_EVENT_PLAN = "plan"
ASSISTANT_MODEL_EVENTS = (ASSISTANT_EVENT_USER, ASSISTANT_EVENT_ASSISTANT)


class AssistantConversation(db.Model):
    __tablename__ = "assistant_conversations"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String, nullable=False)
    status = db.Column(db.String, nullable=False, default=ASSISTANT_STATUS_IDLE)
    # The model the latest run used, for the conversation's footer and call logs.
    model_id = db.Column(db.String, nullable=True)
    # When the current run started, so a resumed dialog's elapsed timer is right.
    run_started_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    events = db.relationship(
        "AssistantEvent", back_populates="conversation",
        cascade="all, delete-orphan", passive_deletes=True,
        order_by="AssistantEvent.seq",
    )


class AssistantEvent(db.Model):
    __tablename__ = "assistant_events"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(
        db.Integer, db.ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False)
    # Position in the conversation (0, 1, 2…), unique per conversation.
    seq = db.Column(db.Integer, nullable=False)
    kind = db.Column(db.String, nullable=False)
    content = db.Column(db.Text, nullable=False, default="")
    # JSON for structured kinds (a tool call's name/input/summary/sources).
    payload = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)

    conversation = db.relationship("AssistantConversation", back_populates="events")

    __table_args__ = (
        db.UniqueConstraint("conversation_id", "seq", name="uq_assistant_events_conversation_seq"),
    )


# A change plan's life: PENDING until the user decides; APPROVED while its steps
# replay; then EXECUTED, PARTIAL (a step failed after earlier ones ran) or FAILED
# (nothing ran). DECLINED and EXPIRED never ran; UNDONE ran and was reversed.
PLAN_STATUS_PENDING = "PENDING"
PLAN_STATUS_APPROVED = "APPROVED"
PLAN_STATUS_EXECUTED = "EXECUTED"
PLAN_STATUS_PARTIAL = "PARTIAL"
PLAN_STATUS_FAILED = "FAILED"
PLAN_STATUS_DECLINED = "DECLINED"
PLAN_STATUS_EXPIRED = "EXPIRED"
PLAN_STATUS_UNDONE = "UNDONE"


class AssistantChangePlan(db.Model):
    """The mutating host calls one assistant script recorded in preview, frozen
    for the user to approve. Approving replays exactly these calls; it never
    re-runs the script (docs/development/ai-assistant.md → Change plans)."""
    __tablename__ = "assistant_change_plans"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(
        db.Integer, db.ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False)
    # The recording script, shown on the card ("Show script").
    script = db.Column(db.Text, nullable=False, default="")
    # JSON list of steps: {seq, name, args, summary, count, risk, reversible}, plus
    # {state, result, undo, error} once replayed.
    steps_json = db.Column(db.Text, nullable=False)
    risk = db.Column(db.String, nullable=False)
    status = db.Column(db.String, nullable=False, default=PLAN_STATUS_PENDING)
    error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    decided_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.Index("idx_assistant_change_plans_conversation", "conversation_id"),
    )

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import and_, or_
from flask import Flask, Response, current_app, jsonify, render_template, request, stream_with_context
from flask_babel import gettext

from yaffo.web.services import web_services
from yaffo.lib.db import db
from yaffo.lib.db.models import Job, MEDIA_STATUS_FAILED, MediaItem
from yaffo.web.routes.utilities.common import get_media_dirs, get_thumbnail_dir, automations_sidebar_context
from yaffo.web.routes.utilities.index_failures import failed_media
from yaffo.web.routes.utilities.run_history import RUN_FINISHED_STATUSES, run_view
from yaffo.lib.indexing.file_sync import FILE_SYNC_JOB, MediaScan, iter_media_scan, perform_sync
from yaffo.lib.indexing.index_jobs import (
    LIBRARY_JOB_NAMES, active_library_jobs, enqueue_index_jobs, reindex_media_items,
)
from yaffo.lib.indexing.thumbnail_marker import ensure_thumbnail_dir
from yaffo.lib.indexing.thumbnail_repair import MissingThumbnails, find_missing_thumbnails, start_thumbnail_repair


# NDJSON records the scan stream emits (one JSON object per line). Named so the page
# and this route agree on one shape; `type` discriminates the two.
@dataclass
class ScanProgress:
    scanned: int
    type: str = "progress"


@dataclass
class ScanComplete:
    total_filesystem: int
    total_imported: int
    total_indexed: int
    unindexed: list[dict]
    orphaned: list[dict]
    # Media folders that exist but hold no media files (a drive that didn't mount).
    empty_roots: list[str]
    # Face crops and posters whose files are gone; None when the thumbnail folder
    # can't be checked (not configured, or its drive isn't connected).
    missing_thumbnails: int | None
    type: str = "done"

    @classmethod
    def from_scan(cls, scan: MediaScan, missing: MissingThumbnails) -> "ScanComplete":
        return cls(
            total_filesystem=scan.total_filesystem,
            total_imported=scan.total_imported,
            total_indexed=scan.total_indexed,
            unindexed=scan.unindexed,
            orphaned=scan.orphaned,
            empty_roots=scan.empty_roots,
            missing_thumbnails=missing.total if missing.available else None,
        )


@dataclass
class ScanError:
    message: str
    code: str
    type: str = "error"


@dataclass
class SyncStarted:
    job_id: str


@dataclass
class ReindexStarted:
    job_id: str
    media_item_count: int


@dataclass
class ThumbnailRepairStarted:
    job_id: str
    thumbnail_count: int


# The run history also lists file-sync runs that need attention (skipped, failed, or
# left items alone); its "Already in sync" runs stay on the automation's own page.
# Runs listed in the run history.
RUN_HISTORY_LIMIT = 10


def _finished_runs() -> list[Job]:
    """The run history: finished library jobs, newest first. Jobs still pending or
    running are job cards instead (active_library_jobs)."""
    return (
        db.session.query(Job)
        .filter(
            or_(Job.name.in_(LIBRARY_JOB_NAMES), and_(Job.name == FILE_SYNC_JOB, Job.error.isnot(None))),
            Job.status.in_(RUN_FINISHED_STATUSES),
        )
        .order_by(Job.created_at.desc())
        .limit(RUN_HISTORY_LIMIT)
        .all()
    )


def _library_busy_response() -> tuple[Response, int] | None:
    """A 409 when library jobs are already pending or running, None when the page's
    fixes may start. Starting another would queue it behind them and redo their work,
    so the page refuses and shows the jobs in progress instead."""
    if not active_library_jobs(db.session):
        return None
    return jsonify({
        "error": gettext(
            "Indexing is already in progress. Wait for it to finish, or cancel it, then try again."
        ),
        "code": "library_jobs_active",
    }), 409


def init_index_photos_routes(app: Flask):
    @app.route("/library/health", methods=["GET"])
    def utilities_index_photos():
        """Render the page shell immediately. The filesystem scan (slow on large
        libraries) runs in the streaming `scan` endpoint and fills the counters and
        tables live, so the page no longer blocks on it."""
        warnings = []

        media_dirs = get_media_dirs()
        thumbnail_dir = get_thumbnail_dir()

        if not media_dirs or len(media_dirs) == 0:
            warnings.append({
                'type': 'error',
                'message': gettext(
                    "No media directories configured. Please configure media directories in Settings before syncing."
                ),
            })
        else:
            missing_media_dirs = [str(d) for d in media_dirs if not d.exists()]
            if missing_media_dirs:
                warnings.append({
                    'type': 'warning',
                    'message': gettext(
                        "The following media directories do not exist: %(directories)s",
                        directories=", ".join(missing_media_dirs),
                    ),
                })

        if thumbnail_dir is None:
            warnings.append({
                'type': 'error',
                'message': gettext(
                    "No thumbnail directory configured. Please configure thumbnail directory in Settings before syncing."
                ),
            })
        elif not thumbnail_dir.exists():
            warnings.append({
                'type': 'warning',
                'message': gettext(
                    "Thumbnail directory does not exist: %(directory)s. It will be created automatically during indexing.",
                    directory=thumbnail_dir,
                ),
            })

        can_sync = len(media_dirs) > 0 and all(d.exists() for d in media_dirs) and thumbnail_dir is not None
        can_scan = any(d.exists() for d in media_dirs)

        in_progress_jobs = active_library_jobs(db.session)
        failed_rows, failed_total = failed_media(db.session)

        return render_template(
            "utilities/index_photos.html",
            **automations_sidebar_context(),
            media_dirs=[str(d) for d in media_dirs],
            in_progress_jobs=[job.to_dict_with_view_props() for job in in_progress_jobs],
            run_history=[run_view(job) for job in _finished_runs()],
            failed_media=failed_rows,
            failed_count=failed_total,
            warnings=warnings,
            can_sync=can_sync,
            can_scan=can_scan,
            has_active_jobs=bool(in_progress_jobs),
        )

    @app.route("/library/health/scan", methods=["GET"])
    def utilities_index_photos_scan():
        """Stream the media-dir scan as NDJSON: `progress` records with the running
        count while it walks, then one `done` record with the totals + the unindexed/
        orphaned lists (which the client holds for the Sync request)."""
        media_dirs = get_media_dirs()
        thumbnail_dir = get_thumbnail_dir()

        def generate():
            try:
                limits = (
                    {
                        "max_walked": current_app.config["DEMO_SCAN_MAX_FILES"],
                        "max_seconds": current_app.config["DEMO_SCAN_MAX_SECONDS"],
                    }
                    if web_services().run_mode.demo
                    else {}
                )
                for event in iter_media_scan(db.session, media_dirs, thumbnail_dir, **limits):
                    if isinstance(event, MediaScan):
                        missing = find_missing_thumbnails(db.session, thumbnail_dir)
                        yield json.dumps(asdict(ScanComplete.from_scan(event, missing))) + "\n"
                    else:
                        yield json.dumps(asdict(ScanProgress(scanned=event))) + "\n"
            except Exception:
                yield json.dumps(asdict(ScanError(
                    message=gettext("Could not scan the filesystem"),
                    code="filesystem_scan_failed",
                ))) + "\n"

        # no-store: the scan is live data, so the browser must re-run it every load
        # rather than serving a stale cached result.
        return Response(
            stream_with_context(generate()),
            mimetype="application/x-ndjson",
            headers={"Cache-Control": "no-store"},
        )

    @app.route("/library/health/sync", methods=["POST"])
    def utilities_sync_photos():
        data = request.get_json(silent=True) or {}
        files_to_index = data.get('files_to_index', [])
        files_to_delete = data.get('files_to_delete', [])

        media_dirs = get_media_dirs()
        thumbnail_dir = get_thumbnail_dir()

        if not media_dirs or len(media_dirs) == 0:
            return jsonify({
                "error": gettext("No media directories configured"),
                "code": "media_directories_not_configured",
            }), 400

        missing_dirs = [str(d) for d in media_dirs if not d.exists()]
        if missing_dirs:
            return jsonify({
                "error": gettext(
                    "Media directories do not exist: %(directories)s",
                    directories=", ".join(missing_dirs),
                ),
                "code": "media_directories_missing",
            }), 400

        if thumbnail_dir is None:
            return jsonify({
                "error": gettext("No thumbnail directory configured"),
                "code": "thumbnail_directory_not_configured",
            }), 400

        if (busy := _library_busy_response()) is not None:
            return busy
        ensure_thumbnail_dir(thumbnail_dir)

        jobs = perform_sync(db.session, files_to_index, files_to_delete, thumbnail_dir)
        return jsonify(asdict(SyncStarted(job_id=jobs.import_job_id))), 202

    @app.route("/library/health/retry-failed", methods=["POST"])
    def utilities_retry_failed():
        """Index again every file that failed permanently (status FAILED) -- the "ask"
        that file sync otherwise waits for. Failed files have no faces, so nothing is
        lost and no confirmation is needed. Files that have since vanished are
        skipped; Sync reconciles those."""
        if (busy := _library_busy_response()) is not None:
            return busy
        thumbnail_dir = get_thumbnail_dir()
        if thumbnail_dir is None:
            return jsonify({
                "error": gettext("No thumbnail directory configured"),
                "code": "thumbnail_directory_not_configured",
            }), 400
        ensure_thumbnail_dir(thumbnail_dir)
        paths = [
            path for (path,) in db.session.query(MediaItem.full_file_path)
            .filter(MediaItem.status == MEDIA_STATUS_FAILED)
            if path and Path(path).exists()
        ]
        if not paths:
            return jsonify({"error": gettext("There are no failed files to retry"), "code": "nothing_failed"}), 400
        jobs = enqueue_index_jobs(db.session, paths)
        return jsonify(asdict(ReindexStarted(job_id=jobs.index_job_id, media_item_count=len(paths)))), 202

    @app.route("/library/health/reindex", methods=["POST"])
    def utilities_reindex_library():
        """Re-index every media item already in the library — a full rebuild of the
        derived data (faces, sizes, metadata) from the files on disk.

        Unlike Sync, which only picks up what's new, this re-runs indexing on files
        that are already INDEXED: every item goes back to IMPORTED and its faces are
        deleted up front, so every person assignment is dropped. The button behind this
        confirms that first.
        """
        if (busy := _library_busy_response()) is not None:
            return busy
        thumbnail_dir = get_thumbnail_dir()
        if thumbnail_dir is None:
            return jsonify({
                "error": gettext("No thumbnail directory configured"),
                "code": "thumbnail_directory_not_configured",
            }), 400
        ensure_thumbnail_dir(thumbnail_dir)

        # Sourced from the index, not a filesystem walk: "reindex the library" means
        # the items in it. Files that have since vanished are skipped — indexing them
        # would only error; Sync is what reconciles those.
        media_items = [
            item for item in db.session.query(MediaItem).all()
            if item.full_file_path and Path(item.full_file_path).exists()
        ]
        if not media_items:
            return jsonify({
                "error": gettext("There is nothing indexed to reindex"),
                "code": "library_empty",
            }), 400

        jobs = reindex_media_items(db.session, media_items)
        return jsonify(asdict(
            ReindexStarted(job_id=jobs.index_job_id, media_item_count=len(media_items))
        )), 202


    @app.route("/library/health/regenerate-thumbnails", methods=["POST"])
    def utilities_regenerate_thumbnails():
        """Rebuild the face crops and posters whose files are gone, at the paths the
        index records. Faces keep their people and ignored status (unlike Reindex),
        so no confirmation is needed."""
        if (busy := _library_busy_response()) is not None:
            return busy
        missing = find_missing_thumbnails(db.session, get_thumbnail_dir())
        if not missing.available:
            return jsonify({
                "error": gettext("The thumbnail folder isn't available. Check its drive is connected."),
                "code": "thumbnail_directory_unavailable",
            }), 400
        if not missing.media_item_ids:
            return jsonify({"error": gettext("No thumbnails are missing"), "code": "nothing_missing"}), 400
        job_id = start_thumbnail_repair(db.session, missing)
        return jsonify(asdict(ThumbnailRepairStarted(job_id=job_id, thumbnail_count=missing.total))), 202

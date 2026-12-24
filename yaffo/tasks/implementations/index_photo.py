from pathlib import Path

from yaffo.lib.common import MEDIA_TYPE_VIDEO, media_type_for_path
from yaffo.lib.db.models import Job, MediaItem, Face, JOB_STATUS_CANCELLED, FACE_STATUS_UNASSIGNED, \
    JOB_STATUS_RUNNING, JOB_STATUS_PENDING, MEDIA_STATUS_FAILED, MEDIA_STATUS_IMPORTED, MEDIA_STATUS_INDEXED
from yaffo.lib.indexing.index_photos import (
    clear_faces_for_media_items, index_photo, unlink_face_thumbnails,
)
from yaffo.lib.indexing.index_errors import IndexFailure, file_signature
from yaffo.lib.sync.files import file_sha1
from yaffo.lib.indexing.index_video import index_video
from yaffo.lib.media.photo_dates import parse_date_taken
from yaffo.lib.faces.similarity import serialize_embedding
from yaffo.lib.logging_config import get_logger
from yaffo.tasks.services import WorkerServices
from yaffo.tasks.task_reads import (
    get_current_detection_settings, get_current_thumbnail_dir, get_job_status,
)
from yaffo.lib.db.repositories.job_repository import earliest_started_at, refresh_estimated_completion
from yaffo.lib.clock import utcnow
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import INDEX_PHOTO
from yaffo.taskq import TaskContext

logger = get_logger(__name__, 'background_tasks')


@task_queue.implements(INDEX_PHOTO)
def index_photo_task(job_id: str, file_path_batch: list[str], *, task: TaskContext[WorkerServices]) -> None:
    """Background task to index photos - detect faces, extract tags, etc."""
    logger.debug(f"Starting index_photo_task for job {job_id} with {len(file_path_batch)} files")
    processed_results = []
    failures: list[tuple[str, IndexFailure]] = []
    error_count = 0
    cancel_count = 0
    check_cancel_frequency = 5
    batch_started_at = utcnow()
    job_status = get_job_status(task.session_factory, job_id)
    if job_status == JOB_STATUS_CANCELLED:
        return
    thumbnail_dir = get_current_thumbnail_dir(task.session_factory)
    detection = get_current_detection_settings(task.session_factory)
    faces, ffmpeg = task.services.faces, task.services.ffmpeg
    exif_by_path = task.services.exiftool.read_batch([Path(file_path) for file_path in file_path_batch])

    for index, file_path in enumerate(file_path_batch):
        if index > 0 and index % check_cancel_frequency == 0:
            job_status = get_job_status(task.session_factory, job_id)
            if job_status == JOB_STATUS_CANCELLED:
                logger.info(f"Job {job_id} cancelled at photo {index}/{len(file_path_batch)}")
                cancel_count = len(file_path_batch) - index
                break

        logger.debug(f"Processing media {file_path}")
        path = Path(file_path)
        if media_type_for_path(path) == MEDIA_TYPE_VIDEO:
            index_results = index_video(path, thumbnail_dir, faces, detection, exif_by_path[path], ffmpeg)
        else:
            index_results = index_photo(path, thumbnail_dir, faces, detection, exif_by_path[path])
        if isinstance(index_results, IndexFailure):
            logger.warning(f"Could not index {file_path} ({index_results.code}, "
                           f"{'permanent' if index_results.permanent else 'will retry'})")
            failures.append((file_path, index_results))
            error_count += 1
            continue

        try:
            index_results["sha1"] = file_sha1(path)
        except OSError:
            index_results["sha1"] = None
        processed_results.append({
            'full_file_path': file_path,
            'index_results': index_results,
        })

    with task.session_factory() as session:
        try:
            job = session.query(Job).filter_by(id=job_id).first()
            if not job:
                logger.error(f"Job {job_id} not found")
                return

            photos_in_batch = session.query(MediaItem).filter(MediaItem.full_file_path.in_(file_path_batch)).all()
            photos_by_path = {media_item.full_file_path: media_item for media_item in photos_in_batch}
            processed_count = 0

            # Replace, never accumulate: a re-run of this task (e.g. requeued after a host
            # crash) must not double up a photo's faces. Face thumbnail paths carry a uuid,
            # so the unique constraint won't catch a re-insert -- clear the old faces first
            # and unlink their thumbnails once the new rows are committed.
            reindex_photo_ids = [
                photos_by_path[result["full_file_path"]].id
                for result in processed_results
                if result["full_file_path"] in photos_by_path
            ]
            stale_thumbnails = clear_faces_for_media_items(session, reindex_photo_ids)

            for result in processed_results:
                full_file_path = result["full_file_path"]
                index_results = result["index_results"]
                faces_data = index_results["faces_data"]
                latitude = index_results["latitude"]
                longitude = index_results["longitude"]
                location_name = index_results["location_name"]
                media_item = photos_by_path.get(full_file_path)
                if media_item is None:
                    logger.error(f"Failed to find photo in db for {full_file_path}")
                    error_count += 1
                    continue
                # A sync import's first index keeps the provider's date and place hints
                # when the file has none of its own (file metadata always wins).
                first_index = media_item.status == MEDIA_STATUS_IMPORTED and media_item.year is None
                hinted_date = parse_date_taken(media_item.date_taken) if first_index else None
                if first_index and latitude is None and media_item.latitude is not None:
                    latitude, longitude = media_item.latitude, media_item.longitude
                media_item.latitude = latitude
                media_item.longitude = longitude
                media_item.location_name = location_name
                if index_results["date_taken"] is None and hinted_date is not None:
                    media_item.year, media_item.month = hinted_date.year, hinted_date.month
                else:
                    media_item.date_taken = index_results["date_taken"]
                    media_item.year = index_results["year"]
                    media_item.month = index_results["month"]
                media_item.device = index_results["device"]
                media_item.orientation = index_results.get("orientation")
                media_item.sha1 = index_results.get("sha1")
                # Both media types carry dimensions now (photos report theirs upright, so
                # the shape filter sees what the browser draws); the rest is video-only.
                media_item.width = index_results.get("width")
                media_item.height = index_results.get("height")
                if index_results.get("media_type") == MEDIA_TYPE_VIDEO:
                    media_item.duration_seconds = index_results.get("duration_seconds")
                    media_item.video_codec = index_results.get("video_codec")
                    media_item.poster_path = index_results.get("poster_path")
                media_item.status = MEDIA_STATUS_INDEXED
                media_item.index_error = media_item.index_error_detail = None
                media_item.index_failed_at = media_item.index_failed_signature = None

                for face_data in faces_data:
                    face = Face(
                        embedding=serialize_embedding(face_data['embedding']),
                        full_file_path=face_data['full_file_path'],
                        status=FACE_STATUS_UNASSIGNED,
                        media_item_id=media_item.id,
                        location_top=face_data['location_top'],
                        location_right=face_data['location_right'],
                        location_bottom=face_data['location_bottom'],
                        location_left=face_data['location_left'],
                        estimated_age=face_data.get('estimated_age'),
                        gender=face_data.get('gender'),
                        det_score=face_data.get('det_score'),
                    )
                    session.add(face)
                processed_count += 1

            # A permanent failure marks the item FAILED, so file sync stops retrying it
            # until the file changes or the user asks; a file that couldn't be reached
            # stays IMPORTED for the next sync.
            failed_at = utcnow()
            for file_path, failure in failures:
                media_item = photos_by_path.get(file_path)
                if media_item is None or not failure.permanent:
                    continue
                media_item.status = MEDIA_STATUS_FAILED
                media_item.index_error, media_item.index_error_detail = failure.code, failure.detail
                media_item.index_failed_at = failed_at
                media_item.index_failed_signature = file_signature(Path(file_path))

            update_job_params = {
                'cancelled_count': Job.cancelled_count + cancel_count,
                'completed_count': Job.completed_count + processed_count,
                'error_count': Job.error_count + error_count,
                'started_at': earliest_started_at(batch_started_at),
            }
            if job_status == JOB_STATUS_PENDING:
                update_job_params['status'] = JOB_STATUS_RUNNING
            session.query(Job).filter_by(id=job_id).update(update_job_params)
            refresh_estimated_completion(session, job_id)
            session.commit()
            unlink_face_thumbnails(stale_thumbnails)
            logger.debug(
                f"Completed job {job_id} batch: processed={processed_count}, errors={error_count}, cancelled={cancel_count}")

        except Exception as e:
            logger.error(f"Error in index_photo_task for job {job_id}: {e}", exc_info=True)
            session.rollback()
            session.query(Job).filter_by(id=job_id).update({
                'error_count': Job.error_count + len(file_path_batch)
            })
            session.commit()

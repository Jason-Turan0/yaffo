import io
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_file, send_from_directory
from flask_babel import gettext
from sqlalchemy.orm import selectinload

from yaffo.web.services import web_services
from yaffo.lib import themes
from yaffo.lib.automation.events import emit_event
from yaffo.lib.common import MEDIA_TYPE_PHOTO, is_browser_playable_video
from yaffo.lib.db.models import EVENT_MEDIA_MODIFIED, Face, MediaItem, Person, Tag, db
from yaffo.lib.db.repositories.media_dir_repository import get_media_dirs
from yaffo.lib.themes import get_theme
from yaffo.lib.faces.face_cover import cover_etag, cover_jpeg
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.image import upright_image_from_path
from yaffo.lib.media.preview_cache import photo_preview
from yaffo.lib.indexing.index_jobs import reindex_media_items
from yaffo.lib.safe_paths import PathOutsideAllowedRoots, resolve_path_in_roots
from yaffo.lib.app_settings import get_thumbnail_dir

logger = get_logger(__name__)


def _heic_as_jpeg(file_path: Path):
    """A .heic file re-encoded as JPEG for the browser. Loads through
    upright_image_from_path, which survives files whose extension lies about
    their format (e.g. a JPEG named .heic) and bakes in the EXIF rotation the
    re-encode would otherwise drop."""
    img = upright_image_from_path(file_path)
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/jpeg")


def _demo_contained_media_path(file_path: str | Path) -> tuple[Path, Path | None]:
    path = Path(file_path)
    if not web_services().run_mode.demo:
        return path, None
    roots = list(get_media_dirs(db.session))
    thumbnail_dir = get_thumbnail_dir(db.session)
    if thumbnail_dir is not None:
        roots.append(thumbnail_dir)
    try:
        return resolve_path_in_roots(path, roots)
    except PathOutsideAllowedRoots:
        abort(404)


def init_media_routes(app: Flask):
    @app.route("/media/<int:media_item_id>")
    def media(media_item_id: int):
        media_item = db.session.get(MediaItem, media_item_id)
        if not media_item:
            return gettext("Photo not found"), 404

        file_path, _root = _demo_contained_media_path(media_item.full_file_path)
        if not file_path.exists():
            return gettext("File not found"), 404

        if file_path.suffix.lower() == ".heic":
            return _heic_as_jpeg(file_path)
        # send_file emits Accept-Ranges and honours the Range header (conditional=True
        # by default), so <video> seeking works against the original file directly.
        return send_file(file_path, conditional=True)

    @app.route("/media/<int:media_item_id>/preview")
    def media_preview(media_item_id: int):
        """A small JPEG of a photo, for grids of many."""
        media_item = db.session.get(MediaItem, media_item_id)
        if not media_item:
            return gettext("Photo not found"), 404
        file_path, _root = _demo_contained_media_path(media_item.full_file_path)
        if not file_path.exists():
            return gettext("File not found"), 404
        thumbnail_dir = get_thumbnail_dir(db.session)
        db.session.rollback()  # making a preview is slow; don't hold a read transaction
        try:
            preview = photo_preview(thumbnail_dir, media_item_id, file_path)
        except Exception as error:  # noqa: BLE001 - a browser may still draw what Pillow can't
            logger.warning("No preview for %s: %s", file_path, error)
            return send_file(file_path, conditional=True)
        if isinstance(preview, bytes):
            return send_file(io.BytesIO(preview), mimetype="image/jpeg")
        return send_file(preview, mimetype="image/jpeg", conditional=True)

    @app.route("/media/<int:media_item_id>/poster")
    def media_poster(media_item_id: int):
        media_item = db.session.get(MediaItem, media_item_id)
        if not media_item or not media_item.poster_path:
            return gettext("Poster not found"), 404
        poster_path, _root = _demo_contained_media_path(media_item.poster_path)
        if not poster_path.exists():
            return gettext("Poster not found"), 404
        return send_file(poster_path)

    @app.route("/placeholder")
    def placeholder():
        theme = get_theme(db.session)
        if not themes.is_builtin(theme):
            custom = themes.get_custom_theme(theme, db.session)
            if custom and custom.published_theme.placeholder_svg:
                response = Response(custom.published_theme.placeholder_svg, mimetype="image/svg+xml")
                response.headers["Cache-Control"] = "no-store"
                return response
            theme = themes.DEFAULT_THEME
        return send_from_directory(f'static/themes/{theme}', 'placeholder.svg')

    @app.route("/media-by-path")
    def media_by_path():
        file_path = Path(request.args.get("mediaPath", type=str))
        if not file_path.exists():
            return gettext("File not found"), 404

        if file_path.suffix.lower() == ".heic":
            return _heic_as_jpeg(file_path)
        return send_file(file_path)

    @app.route("/faces/<int:face_id>")
    def face_thumbnail(face_id: int):
        face = db.session.get(Face, face_id)
        if not face:
            return gettext("Face not found"), 404

        file_path, _root = _demo_contained_media_path(face.full_file_path)
        if not file_path.exists():
            return gettext("File not found"), 404

        return send_file(file_path)

    @app.route("/faces/<int:face_id>/cover")
    def face_cover(face_id: int):
        """A person's card picture: the face with some room around it, cut from the photo
        on request. The face's thumbnail when there's no photo to cut it from."""
        face = db.session.get(Face, face_id)
        if not face:
            return gettext("Face not found"), 404
        media_item, region = face.media_item, face.region
        if media_item is None or region is None or media_item.media_type != MEDIA_TYPE_PHOTO:
            return face_thumbnail(face_id)
        file_path, _root = _demo_contained_media_path(media_item.full_file_path)
        upright_region = media_item.orientation is not None
        try:
            etag = cover_etag(file_path, region, upright_region)
            if request.if_none_match.contains(etag):
                response = Response(status=304)
            else:
                db.session.rollback()  # decoding is slow; don't hold a read transaction
                response = Response(cover_jpeg(file_path, region, upright_region), mimetype="image/jpeg")
        except Exception as error:  # noqa: BLE001 - disconnected drive or unreadable photo
            logger.warning("No cover for face %s from %s: %s", face_id, file_path, error)
            return face_thumbnail(face_id)
        response.set_etag(etag)
        response.headers["Cache-Control"] = "private, no-cache"  # keep it, but check it's current
        return response

    @app.route("/media/view/<int:media_item_id>")
    def media_view(media_item_id: int):

        # Query the photo from the database
        media_item = (MediaItem.query
                 .filter(MediaItem.id == media_item_id)
                 .options(
                     selectinload(MediaItem.faces).selectinload(Face.people),
                     selectinload(MediaItem.tags)
                 )
                 .first())

        if not media_item:
            abort(404)

        # Get unique people assigned to this photo
        people_set = set()
        for face in media_item.faces:
            for person in face.people:
                people_set.add(person)

        people = sorted(people_set, key=lambda p: p.name)

        # Extract folder and filename from absolute path
        file_path, media_root = _demo_contained_media_path(media_item.full_file_path)
        folder = (
            str(file_path.parent.relative_to(media_root))
            if media_root is not None
            else str(file_path.parent)
        )
        file_name = file_path.name

        # Use absolute paths directly
        absolute_file_path = "" if media_root is not None else str(file_path)
        absolute_folder_path = "" if media_root is not None else folder

        # Prepare face data with locations for JavaScript
        faces_with_locations = []
        for face in media_item.faces:
            if face.location_top is not None:
                faces_with_locations.append({
                    'id': face.id,
                    'thumbnail': face.id,
                    'location': {
                        'top': face.location_top,
                        'right': face.location_right,
                        'bottom': face.location_bottom,
                        'left': face.location_left
                    },
                    'people': [{'id': p.id, 'name': p.name} for p in face.people]
                })

        tags_data = [
            {
                'id': tag.id,
                'tag_name': tag.tag_name,
                'tag_value': tag.tag_value
            }
            for tag in media_item.tags
        ]

        all_people = Person.query.order_by(Person.name).all()
        all_people_data = [
            {
                'id': person.id,
                'name': person.name
            }
            for person in all_people
        ]

        return render_template(
            "media/view.html",
            media_item=media_item,
            people=people,
            folder=folder,
            file_name=file_name,
            file_exists=file_path.exists(),
            playable=is_browser_playable_video(file_path),
            absolute_file_path=absolute_file_path,
            absolute_folder_path=absolute_folder_path,
            faces_with_locations=faces_with_locations,
            tags_data=tags_data,
            all_people=all_people_data
        )

    @app.route("/media/<int:media_item_id>/reindex", methods=["POST"])
    def media_reindex(media_item_id: int):
        """Re-run indexing for one photo — the fix when its metadata or its faces are
        wrong (a stale face box, a missing size). The photo goes back to IMPORTED and
        its faces are deleted immediately, so any person assignments on them are
        dropped; the caller confirms that first."""
        media_item = db.session.get(MediaItem, media_item_id)
        if not media_item:
            return jsonify({
                "error": gettext("Photo not found"),
                "code": "media_item_not_found",
            }), 404

        if not Path(media_item.full_file_path).exists():
            return jsonify({
                "error": gettext("File not found"),
                "code": "file_not_found",
            }), 404

        jobs = reindex_media_items(db.session, [media_item])
        return jsonify({"job_id": jobs.index_job_id}), 202

    @app.route("/media/<int:media_item_id>/tags", methods=["PUT"])
    def media_tags_update(media_item_id: int):
        """Replace a photo's full tag set in one request, then emit photo_modified so
        downstream automations (e.g. export_photo_tag) react once per save."""
        media_item = db.session.get(MediaItem, media_item_id)
        if not media_item:
            return jsonify({
                "error": gettext("Photo not found"),
                "code": "photo_not_found",
            }), 404

        data = request.get_json(silent=True) or {}
        incoming = data.get("tags", [])
        if not isinstance(incoming, list):
            return jsonify({
                "error": gettext("Tags must be a list"),
                "code": "tags_must_be_list",
            }), 400

        normalized = []
        for item in incoming:
            if not isinstance(item, dict):
                return jsonify({
                    "error": gettext("Each tag must be an object"),
                    "code": "tag_must_be_object",
                }), 400
            tag_name = (item.get("tag_name") or "").strip()
            tag_value = (item.get("tag_value") or "").strip()
            if not tag_name:
                return jsonify({
                    "error": gettext("Tag name is required"),
                    "code": "tag_name_required",
                }), 400
            normalized.append((tag_name, tag_value or None))

        # Replace the collection; delete-orphan cascade removes the old rows on flush.
        media_item.tags = [Tag(tag_name=name, tag_value=value) for name, value in normalized]
        db.session.commit()

        emit_event(EVENT_MEDIA_MODIFIED, {"media_item_ids": [media_item_id]})

        return jsonify({
            "success": True,
            "tags": [
                {"id": tag.id, "tag_name": tag.tag_name, "tag_value": tag.tag_value}
                for tag in media_item.tags
            ],
        })

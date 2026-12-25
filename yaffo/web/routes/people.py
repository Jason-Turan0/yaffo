from collections import Counter
from datetime import date

from flask import Flask, render_template, request, redirect, url_for, flash
from flask_babel import gettext, ngettext
from sqlalchemy import func
from sqlalchemy.orm import joinedload, aliased

from yaffo.lib.db import db
from yaffo.lib.db.models import (
    AUTOMATION_HANDLER_AUTO_ASSIGN_FACES,
    AUTOMATION_HANDLER_SUGGEST_PEOPLE,
    EVENT_MEDIA_MODIFIED,
    Face,
    MediaItem,
    Person,
    PersonFace,
)
from yaffo.lib.db.repositories import automation_repository, suggested_person_repository
from yaffo.lib.db.repositories.person_repository import (
    clear_faces,
    delete_person,
    get_media_item_ids_for_person,
    get_person_with_all_faces,
    likely_misassigned_faces,
    reject_matches,
    unmatched_faces,
    update_person_embedding,
)
from yaffo.lib.db.repositories.person_cover_repository import (
    choose_cover, forget_cover, get_cover_face_ids, get_people_to_pick_for,
)
from yaffo.lib.db.repositories.media_repository import get_distinct_months, get_distinct_years
from yaffo.lib.faces.assignment import assign_faces_to_person_now
from yaffo.lib.faces.similarity import ui_threshold_to_similarity, similarity_to_ui_fraction
from yaffo.lib.automation.automation_dispatch import invoke_automation
from yaffo.lib.automation.events import EventContext, MANUAL_RUN_EVENT_TYPE, emit_event
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import PICK_COVERS
from yaffo.web.helpers.context import context
from yaffo.web.services import web_services

DEFAULT_THRESHOLD = 0.95  # configurable similarity threshold
FACE_LOAD_LIMIT = 250
SUGGESTIONS_LOADED = 50  # the page shows a few at a time (static/people/list.js)

# The person faces page's "Show" choice: every face, or one of the two review lists.
SHOW_ALL = "all"
SHOW_MISASSIGNED = "misassigned"
SHOW_UNMATCHED = "nobody"
SHOW_FINDERS = {SHOW_MISASSIGNED: likely_misassigned_faces, SHOW_UNMATCHED: unmatched_faces}


def _parse_optional_gender(raw_gender: str | None) -> int | None:
    value = (raw_gender or "").strip()
    if not value:
        return None
    if value not in {"0", "1"}:
        raise ValueError(gettext("Gender must be male, female, or not specified"))
    return int(value)


def _look_for_more_faces() -> None:
    """After a suggestion is named: match the remaining unassigned faces against people
    again, now that there's one more, then look for suggestions among what's left. Each
    step only runs if its automation is on."""
    auto_assign = automation_repository.get_by_slug(db.session, AUTOMATION_HANDLER_AUTO_ASSIGN_FACES)
    if auto_assign is not None and auto_assign.enabled:
        media_item_ids = suggested_person_repository.get_undecided_media_item_ids(db.session)
        if media_item_ids:
            invoke_automation(auto_assign, EventContext(
                event_type=MANUAL_RUN_EVENT_TYPE, media_item_ids=media_item_ids))
    suggest_people = automation_repository.get_by_slug(db.session, AUTOMATION_HANDLER_SUGGEST_PEOPLE)
    if suggest_people is not None and suggest_people.enabled:
        invoke_automation(suggest_people, None)


def _pick_covers_if_faces_changed() -> None:
    services = web_services()
    if (not services.run_mode.demo and services.faces.is_installed() and services.search.is_installed()
            and get_people_to_pick_for(db.session)):
        task_queue.enqueue(PICK_COVERS)


@context("yaffo-face_assignment")
def init_people_routes(app: Flask):
    @app.route("/people", methods=["GET"])
    def people_list():
        """Everyone, with their photo count, and people Yaffo suggests naming"""
        # Query people with aggregated counts
        people = (
            db.session.query(
                Person,
                func.count(func.distinct(Face.media_item_id)).label('num_photos')
            )
            .outerjoin(PersonFace, Person.id == PersonFace.person_id)
            .outerjoin(Face, PersonFace.face_id == Face.id)
            .group_by(Person.id)
            .order_by(Person.name)
            .all()
        )

        # Convert to list of objects with counts
        cover_face_ids = get_cover_face_ids(db.session)
        _pick_covers_if_faces_changed()
        people_list = []
        for person, num_photos in people:
            person.cover_face_id = cover_face_ids.get(person.id)
            person.num_photos = num_photos or 0
            people_list.append(person)

        automation = automation_repository.get_by_slug(db.session, AUTOMATION_HANDLER_SUGGEST_PEOPLE)
        suggestions, suggestion_count = (
            suggested_person_repository.get_open_suggestions(db.session, SUGGESTIONS_LOADED)
            if automation is not None and automation.enabled else ([], 0)
        )
        return render_template(
            "people/list.html", people=people_list, suggestions=suggestions, suggestion_count=suggestion_count)

    @app.route("/people/suggestions/<int:suggestion_id>/faces", methods=["GET"])
    def people_suggestion_faces(suggestion_id: int):
        """Every face of a suggestion, for the dialog that checks them before naming."""
        faces = suggested_person_repository.get_open_faces(db.session, suggestion_id)
        if not faces:
            return gettext("That suggestion is no longer available"), 404
        return render_template("people/_suggestion_faces.html", faces=faces)

    @app.route("/people/suggestions/<int:suggestion_id>/name", methods=["POST"])
    def people_suggestion_name(suggestion_id: int):
        """Give a suggestion's faces to the person with this name, adding them if new. The
        dialog sends the faces to use as `chosen`, so none are assigned that it didn't
        show, and those that aren't this person as `left_out`."""
        name = request.form.get("name", "").strip()
        if not name:
            flash(gettext("Name is required"), "error")
            return redirect(url_for("people_list"))
        face_ids = suggested_person_repository.get_open_face_ids(db.session, suggestion_id)
        if not face_ids:
            # Naming someone else has the remaining faces matched again, which may have
            # assigned these since the page was opened.
            owner = get_person_with_all_faces(db.session, request.form.getlist("faces", type=int))
            if owner is not None:
                flash(gettext("Yaffo already assigned these faces to %(person)s", person=owner.name), "success")
            else:
                flash(gettext("That suggestion is no longer available"), "error")
            return redirect(url_for("people_list"))
        left_out: list[int] = []
        if "chosen" in request.form or "left_out" in request.form:
            chosen = set(request.form.getlist("chosen", type=int))
            left_out = sorted(set(face_ids) & set(request.form.getlist("left_out", type=int)) - chosen)
            face_ids = [face_id for face_id in face_ids if face_id in chosen]
            if not face_ids:
                flash(gettext("No faces selected"), "error")
                return redirect(url_for("people_list"))

        person = (Person.query.filter(Person.name == name).first()
                  or Person.query.filter(func.lower(Person.name) == name.lower()).first())
        if person is None:
            person = Person(name=name)
            db.session.add(person)
            db.session.commit()
        assign_faces_to_person_now(db.session, person.id, face_ids)
        reject_matches(db.session, person.id, left_out)
        suggested_person_repository.delete_suggestion(db.session, suggestion_id)
        _look_for_more_faces()
        flash(ngettext(
            "Assigned %(count)s face to %(person)s",
            "Assigned %(count)s faces to %(person)s",
            len(face_ids), count=len(face_ids), person=person.name,
        ), "success")
        return redirect(url_for("people_list"))

    @app.route("/people/suggestions/<int:suggestion_id>/dismiss", methods=["POST"])
    def people_suggestion_dismiss(suggestion_id: int):
        """Ignore a suggestion's faces and don't suggest that person again."""
        ignored = suggested_person_repository.dismiss_suggestion(db.session, suggestion_id)
        if ignored:
            flash(ngettext(
                "Ignored %(count)s face. Yaffo won't suggest this person again.",
                "Ignored %(count)s faces. Yaffo won't suggest this person again.",
                ignored, count=ignored,
            ), "success")
        else:
            flash(gettext("That suggestion is no longer available"), "error")
        return redirect(url_for("people_list"))

    @app.route("/people/create", methods=["POST"])
    def people_create():
        """Create a new person"""
        name = request.form.get("name", "").strip()
        if not name:
            flash(gettext("Name is required"), "error")
            return redirect(url_for("people_list"))

        # Check if person already exists
        existing = Person.query.filter(Person.name == name).first()
        if existing:
            flash(gettext("Person '%(name)s' already exists", name=name), "error")
            return redirect(url_for("people_list"))

        try:
            gender = _parse_optional_gender(request.form.get("gender"))
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("people_list"))

        person = Person(name=name, gender=gender)
        db.session.add(person)
        db.session.commit()

        flash(gettext("Added %(name)s", name=name), "success")
        return redirect(url_for("people_list"))

    @app.route("/people/<int:person_id>/update", methods=["POST"])
    def people_update(person_id):
        """Update a person's name"""
        person = db.session.get(Person, person_id)
        if not person:
            flash(gettext("Person not found"), "error")
            return redirect(url_for("people_list"))

        name = request.form.get("name", "").strip()
        if not name:
            flash(gettext("Name is required"), "error")
            return redirect(url_for("people_list"))

        # Check if new name conflicts with another person
        existing = Person.query.filter(
            Person.name == name,
            Person.id != person_id
        ).first()
        if existing:
            flash(gettext("Person '%(name)s' already exists", name=name), "error")
            return redirect(url_for("people_list"))

        try:
            gender = _parse_optional_gender(request.form.get("gender"))
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("people_list"))

        old_name = person.name
        person.name = name
        person.gender = gender

        # Birthdate drives life-stage bucketing; a change re-buckets the gallery.
        raw_birthdate = (request.form.get("birthdate") or "").strip()
        old_birthdate = person.birthdate
        if raw_birthdate:
            try:
                person.birthdate = date.fromisoformat(raw_birthdate)
            except ValueError:
                flash(gettext("Birthdate must be YYYY-MM-DD"), "error")
                return redirect(url_for("people_list"))
        else:
            person.birthdate = None

        media_item_ids = get_media_item_ids_for_person(db.session, person_id)
        db.session.commit()

        if person.birthdate != old_birthdate:
            update_person_embedding(person_id, db.session)
        if media_item_ids:
            emit_event(EVENT_MEDIA_MODIFIED, {"media_item_ids": media_item_ids})
        flash(
            gettext("Updated '%(name)s'", name=name)
            if name == old_name
            else gettext("Renamed '%(old_name)s' to '%(name)s'", old_name=old_name, name=name),
            "success",
        )
        return redirect(url_for("people_list"))

    @app.route("/people/<int:person_id>/delete", methods=["POST"])
    def people_delete(person_id):
        """Delete a person and unassign all their faces"""
        person = db.session.get(Person, person_id)
        if not person:
            flash(gettext("Person not found"), "error")
            return redirect(url_for("people_list"))

        name = person.name
        # Faces go back to unassigned; shared with the assistant's delete_person.
        delete_person(db.session, person_id)

        flash(gettext("Deleted %(name)s", name=name), "success")
        return redirect(url_for("people_list"))

    @app.route("/people/<int:person_id>/faces", methods=["GET"])
    def person_faces(person_id):
        """View all faces for a specific person"""
        person = db.session.get(Person, person_id)
        year = request.args.get("year", type=int)
        month = request.args.get("month", type=int)
        min_similarity = request.args.get("min_similarity", type=int)
        max_similarity = request.args.get("max_similarity", type=int)
        page = request.args.get("page", default=1, type=int)
        page_size = request.args.get("page-size", type=int)
        filter_face_page_size = page_size if page_size else FACE_LOAD_LIMIT
        # "Show": every face, only those that look more like someone else, or only
        # those that look like nobody (the two can't overlap, hence one choice).
        show = request.args.get("show")
        show = show if show in SHOW_FINDERS else SHOW_ALL

        if not person:
            flash(gettext("Person not found"), "error")
            return redirect(url_for("people_list"))

        photo_alias = aliased(MediaItem)

        # Build base query for this person
        query = (
            db.session.query(Face)
            .join(PersonFace)
            .join(photo_alias, Face.media_item)
            .filter(PersonFace.person_id == person_id)
            .options(
                joinedload(Face.media_item),  # eager load photo
                joinedload(Face.person_face)  # eager load person_face
            )
        )

        if year:
            query = query.filter(photo_alias.year == year)
        if month:
            query = query.filter(photo_alias.month == month)
        # Sliders are 0-100 UI values; PersonFace.similarity is stored cosine, mapped
        # through the face model's fixed band (similarity.SIMILARITY_BANDS).
        if min_similarity and min_similarity > 0:
            query = query.filter(PersonFace.similarity > ui_threshold_to_similarity(min_similarity))
        if max_similarity and max_similarity > 0:
            query = query.filter(PersonFace.similarity < ui_threshold_to_similarity(max_similarity))

        offset = (page - 1) * filter_face_page_size
        matches_by_face_id = {}
        if show in SHOW_FINDERS:
            # The check scores every matching face, so it runs over the filtered ids
            # and the page is cut from its ordered result.
            matches = SHOW_FINDERS[show](
                db.session, person_id, [face_id for (face_id,) in query.with_entities(Face.id).all()])
            total_faces = len(matches)
            page_matches = matches[offset:offset + filter_face_page_size]
            matches_by_face_id = {match.face_id: match for match in page_matches}
            faces_by_id = {face.id: face for face in query.filter(Face.id.in_(list(matches_by_face_id))).all()}
            faces = [faces_by_id[match.face_id] for match in page_matches if match.face_id in faces_by_id]
            # Offer the person most of these look like as the move target.
            suggested_person_id = (
                Counter(match.other_person_id for match in matches).most_common(1)[0][0]
                if matches and show == SHOW_MISASSIGNED else None)
        else:
            total_faces = query.count()
            faces = (
                query
                .order_by(PersonFace.similarity)
                .limit(filter_face_page_size)
                .offset(offset)
                .all()
            )
            suggested_person_id = None

        filters = {
            "years": get_distinct_years(db.session),
            "selected_year": year,
            "months": get_distinct_months(),
            "selected_month": month,
            "page_sizes": [50, 100, 250, 500, 1000],
            "page_size": filter_face_page_size,
            "min_similarity": min_similarity,
            "max_similarity": max_similarity,
            "show": show,
        }

        def face_entry(face: Face) -> dict:
            match = matches_by_face_id.get(face.id)
            # In a filtered view the score is the freshly computed one the check
            # used, so the numbers on the card agree with why it's listed.
            similarity = match.similarity if match else face.person_face.similarity
            # Percent on the slider's 0-100 scale, unrounded: the card shows one decimal.
            def ui_percent(score: float) -> float:
                return similarity_to_ui_fraction(score) * 100

            return {
                "face": face,
                "similarity": similarity,
                "similarity_pct": ui_percent(similarity) if similarity is not None else None,
                "closer_to": {
                    "person_id": match.other_person_id,
                    "name": match.other_person_name,
                    "similarity_pct": ui_percent(match.other_similarity),
                } if match and show == SHOW_MISASSIGNED else None,
            }

        face_data = [face_entry(face) for face in faces]
        # Everyone but this person, as targets for "Move Selected to".
        other_people = (
            db.session.query(Person).filter(Person.id != person_id).order_by(Person.name).all()
        )

        pagination = {
            "current_page": page,
            "total_items": total_faces,
            "page_size": filter_face_page_size,
            "page_sizes": [50, 100, 250, 500, 1000],
        }

        return render_template("people/faces.html", person=person, faces=face_data, filters=filters,
                               pagination=pagination, other_people=other_people,
                               suggested_person_id=suggested_person_id)

    @app.route("/people/<int:person_id>/faces/remove", methods=["POST"])
    def person_faces_remove(person_id):
        person = db.session.get(Person, person_id)
        if not person:
            flash(gettext("Person not found"), "error")
            return redirect(request.referrer or url_for("faces_index"))
        selected_face_ids = request.form.getlist("faces")
        if not selected_face_ids or len(selected_face_ids) == 0:
            flash(gettext("No faces selected"), "error")
            return redirect(request.referrer or url_for("faces_index"))

        cleared = clear_faces(db.session, [int(fid) for fid in selected_face_ids])
        if cleared.media_item_ids:
            emit_event(EVENT_MEDIA_MODIFIED, {"media_item_ids": cleared.media_item_ids})
        flash(gettext("Person updated"), "success")
        return redirect(request.referrer or url_for("faces_index"))

    @app.route("/people/<int:person_id>/cover", methods=["POST"])
    def person_cover(person_id: int):
        """Use the chosen face on the person's card, or go back to Yaffo's pick when no
        face is sent."""
        person = db.session.get(Person, person_id)
        if not person:
            flash(gettext("Person not found"), "error")
            return redirect(url_for("people_list"))
        name = person.name
        if "faces" not in request.form:
            forget_cover(db.session, person_id)
            flash(gettext("Yaffo will pick the cover for %(person)s", person=name), "success")
        elif choose_cover(db.session, person_id, request.form.get("faces", type=int) or 0):
            flash(gettext("Changed the cover for %(person)s", person=name), "success")
        else:
            flash(gettext("That face is no longer assigned to %(person)s", person=name), "error")
        return redirect(request.referrer or url_for("person_faces", person_id=person_id))

    @app.route("/people/<int:person_id>/faces/move", methods=["POST"])
    def person_faces_move(person_id):
        """Reassign selected faces from this person to another, e.g. faces the
        "likely misassigned" filter shows look more like a sibling. Both people's
        galleries are rebuilt: the target's by the assignment, this person's here."""
        back = request.referrer or url_for("person_faces", person_id=person_id)
        person = db.session.get(Person, person_id)
        if not person:
            flash(gettext("Person not found"), "error")
            return redirect(url_for("people_list"))
        target = db.session.get(Person, request.form.get("target_person", type=int) or 0)
        if target is None or target.id == person_id:
            flash(gettext("Choose another person to move the faces to"), "error")
            return redirect(back)
        try:
            requested = {int(face_id) for face_id in request.form.getlist("faces")}
        except ValueError:
            requested = set()
        # Only faces that really are this person's move; anything else is ignored.
        face_ids = sorted(
            face_id for (face_id,) in db.session.query(PersonFace.face_id)
            .filter(PersonFace.person_id == person_id, PersonFace.face_id.in_(requested))
        ) if requested else []
        if not face_ids:
            flash(gettext("No faces selected"), "error")
            return redirect(back)

        assign_faces_to_person_now(db.session, target.id, face_ids)
        update_person_embedding(person_id, db.session)
        flash(ngettext(
            "Moved %(count)s face to %(person)s",
            "Moved %(count)s faces to %(person)s",
            len(face_ids), count=len(face_ids), person=target.name,
        ), "success")
        return redirect(back)

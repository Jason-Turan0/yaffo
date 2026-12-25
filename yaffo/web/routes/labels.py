"""The page for a label: its name, the phrase it looks for, and where matches stop."""
from __future__ import annotations

import math
from typing import NamedTuple
from urllib.parse import parse_qsl, urlencode, urlsplit

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_babel import format_decimal, gettext, ngettext
from sqlalchemy import func, select

from yaffo.lib.automation.events import emit_event
from yaffo.lib.db import db
from yaffo.lib.db.models import EVENT_MEDIA_LABELED, MEDIA_TYPE_VIDEO, ClassificationLabel, MediaItem
from yaffo.lib.db.repositories import classification_repository, media_embedding_repository
from yaffo.lib.logging_config import get_logger
from yaffo.lib.model_errors import ModelUnavailable
from yaffo.lib.search.labels import save_label
from yaffo.lib.search.search_model import MATCH_THRESHOLD
from yaffo.lib.search.tokenizer import clean_phrase
from yaffo.web.helpers.context import context
from yaffo.web.helpers.media_display import display_ratio
from yaffo.web.services import web_services

logger = get_logger(__name__)

MAX_NAME = 64
MAX_PHRASE = 200
# How far down the page goes: past the cutoff, there is always as much again to look at.
_MIN_LISTED, _MAX_LISTED = 300, 20_000


class LabelForm(NamedTuple):
    name: str
    phrase: str
    threshold: float | None  # None until a cutoff is suggested


def _back_url() -> str:
    """Where Save and Cancel go: the gallery as it was, or its first page. Only the query is
    taken from the request, so it can't lead anywhere else."""
    query = urlsplit(request.values.get("back", "")).query
    return f"{url_for('index')}?{query}" if query else url_for("index")


def _without_label(url: str, label_id: int) -> str:
    parts = urlsplit(url)
    left = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if (key, value) != ("labels", str(label_id))]
    return f"{parts.path}?{urlencode(left)}" if left else parts.path


def _number(name: str) -> float | None:
    value = request.values.get(name, type=float)
    return value if value is not None and math.isfinite(value) else None


def _not_available() -> str:
    return gettext("Labels can't be matched yet. Yaffo may still be downloading what it needs.")


def _problem(form: LabelForm, label: ClassificationLabel | None) -> str | None:
    if not form.name:
        return gettext("Give the label a name.")
    if not clean_phrase(form.phrase):
        return gettext("Describe the photos that should get this label.")
    if len(form.name) > MAX_NAME or len(form.phrase) > MAX_PHRASE:
        return gettext("That is too long. Try fewer words.")
    if form.threshold is None:
        return gettext("Choose where the matches stop.")
    same = classification_repository.get_label_by_name(db.session, form.name)
    if same is not None and same is not label:
        return gettext("You already have a label called “%(name)s”. Pick another name.", name=same.name)
    return None


@context("yaffo-gallery")
def init_labels_routes(app: Flask):
    def _page(form: LabelForm, label: ClassificationLabel | None, status: int = 200):
        return render_template(
            "labels/edit.html", form=form, label=label, back_url=_back_url(), max_name=MAX_NAME, max_phrase=MAX_PHRASE,
            can_match=web_services().search.is_installed(),
            not_available=_not_available(),
            missing_from_search=media_embedding_repository.count_missing(db.session),
        ), status

    def _save(label: ClassificationLabel | None):
        form = LabelForm(request.form.get("name", "").strip(), request.form.get("phrase", "").strip(),
                         _number("threshold"))
        problem = _problem(form, label)
        if problem is None:
            try:
                saved, changed = save_label(
                    db.session, web_services().search, label, form.name, form.phrase, form.threshold)
            except ModelUnavailable:
                logger.warning("could not match a label", exc_info=True)
                problem = _not_available()
        if problem is not None:
            flash(problem, "error")
            return _page(form, label, 400)
        if changed:
            emit_event(EVENT_MEDIA_LABELED, {"media_item_ids": sorted(changed)})
        count = classification_repository.label_use_count(db.session, saved.id)
        flash(ngettext("Saved. %(total)s photo has the label “%(name)s”.",
                       "Saved. %(total)s photos have the label “%(name)s”.",
                       count, total=format_decimal(count), name=saved.name), "success")
        return redirect(_back_url())

    @app.route("/labels/new", methods=["GET"])
    def labels_new():
        phrase = request.args.get("phrase", "").strip()
        return _page(LabelForm(phrase[:MAX_NAME], phrase[:MAX_PHRASE], None), None)

    @app.route("/labels/new", methods=["POST"])
    def labels_create():
        return _save(None)

    @app.route("/labels/<int:label_id>", methods=["GET"])
    def labels_edit(label_id: int):
        label = db.session.get(ClassificationLabel, label_id) or abort(404)
        return _page(LabelForm(label.name, label.phrase, label.threshold), label)

    @app.route("/labels/<int:label_id>", methods=["POST"])
    def labels_update(label_id: int):
        return _save(db.session.get(ClassificationLabel, label_id) or abort(404))

    @app.route("/labels/<int:label_id>/delete", methods=["POST"])
    def labels_delete(label_id: int):
        label = db.session.get(ClassificationLabel, label_id) or abort(404)
        name = label.name
        classification_repository.delete_label(db.session, label_id)
        flash(gettext("Deleted the label “%(name)s”.", name=name), "success")
        return redirect(_without_label(_back_url(), label_id))

    @app.route("/labels/matches", methods=["GET"])
    def labels_matches():
        """What a phrase finds in the whole library, best match first: [id, score, width /
        height, is a video], and the cutoff to start at, which is the search's."""
        cutoff = _number("threshold")
        try:
            scores = web_services().search.scores(db.session, request.args.get("phrase", ""), -1)
        except ModelUnavailable:
            logger.warning("could not match a phrase", exc_info=True)
            return jsonify({"error": _not_available()}), 503
        lowest = MATCH_THRESHOLD if cutoff is None else min(cutoff, MATCH_THRESHOLD)
        fits = sum(1 for _, score in scores if score >= lowest)
        scores = scores[:min(max(2 * fits, _MIN_LISTED), _MAX_LISTED)]
        # One JSON parameter: there can be more ids than SQLite allows variables.
        ids = func.json_each(func.json(_json_ids(scores))).table_valued("value", name="listed")
        sizes = {row[0]: row for row in db.session.execute(
            select(MediaItem.id, MediaItem.width, MediaItem.height, MediaItem.media_type)
            .where(MediaItem.id.in_(select(ids.c.value))))}
        return jsonify({
            "suggested": MATCH_THRESHOLD,
            "photos": [
                [media_item_id, round(score, 6), display_ratio(width, height), media_type == MEDIA_TYPE_VIDEO]
                for media_item_id, score in scores if media_item_id in sizes
                for _, width, height, media_type in [sizes[media_item_id]]
            ],
        })


def _json_ids(scores: list[tuple[int, float]]) -> str:
    return f"[{','.join(str(media_item_id) for media_item_id, _ in scores)}]"

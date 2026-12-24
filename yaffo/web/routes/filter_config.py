"""Web side of the sidebar filter layout (filters/layout.py): the route the
configurator posts to, and the template global behind the Filters button's count."""
from __future__ import annotations

from flask import Flask, request
from flask_babel import gettext

from yaffo.lib.db import db
from yaffo.lib.db.repositories import settings_repository
from yaffo.lib.filters.layout import FILTER_LAYOUT, applied_count, clean_layout


def init_filter_config_routes(app: Flask):
    app.add_template_global(applied_count, "applied_gallery_filter_count")

    @app.route("/settings/filters", methods=["POST"])
    def save_filter_layout():
        """Persist the shared filter layout (order + visibility);
        body is {"items": [{key, visible}, ...]}."""
        payload = request.get_json(silent=True) or {}
        items = payload.get("items")
        if not isinstance(items, list):
            return {
                "error": gettext("Items must be a list"),
                "code": "items_must_be_list",
            }, 400
        settings_repository.save(db.session, FILTER_LAYOUT, clean_layout(items))
        return "", 204

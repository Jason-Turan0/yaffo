"""Theme management page.

Backed by the registry in yaffo.lib.themes: built-in (system) themes ship with the
app and cannot be deleted; custom themes live in ApplicationSettings and will
eventually be designed through a conversation with an AI agent (the chat dialog
on each panel is the prepared UI for that). One theme is the default — the
active theme stamped on <html data-theme>.
"""
import re
from dataclasses import asdict, dataclass
from datetime import datetime

from flask import Flask, abort, jsonify, make_response, redirect, render_template, request, url_for
from flask_babel import gettext

from yaffo.lib import themes
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    CONVERSATION_TYPE_USER,
    PAGE_VERSION_STATUS_ACCEPTED,
    PAGE_VERSION_STATUS_CANCELLED,
    PAGE_VERSION_STATUS_IN_PROGRESS,
    PAGE_VERSION_STATUS_READY,
)
from yaffo.lib.site_agents import llm_config
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import GENERATE_THEME
from yaffo.lib.themes import CustomTheme, ThemeAssets
from yaffo.web.services import web_services

# save_custom_theme caps slugs at 41 chars; leave room for a "-N" uniqueness
# suffix when two labels slugify identically.
_MAX_BASE_SLUG_LENGTH = 30


@dataclass(frozen=True)
class RouteError:
    error: str
    code: str


@dataclass(frozen=True)
class ThemeMessagePayload:
    type: str
    content: str


@dataclass(frozen=True)
class ThemeStatusPayload:
    slug: str
    status: str
    started_at: datetime | None
    messages: list[ThemeMessagePayload]


@dataclass(frozen=True)
class ThemeChatStarted:
    slug: str


def _slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    if not re.match(r"^[a-z]", slug):
        slug = f"custom-{slug}" if slug else "custom"
    return slug[:_MAX_BASE_SLUG_LENGTH].rstrip("-")


def _unique_slug(label: str, exclude: str | None = None) -> str:
    base = _slugify(label)
    slug = base
    counter = 2
    while themes.theme_exists(slug, db.session) and slug != exclude:
        slug = f"{base}-{counter}"
        counter += 1
    return slug


def init_themes_page_routes(app: Flask):
    def _error(message: str, code: str, status: int):
        return jsonify(asdict(RouteError(error=message, code=code))), status

    def _render_page(selected_slug: str):
        # Built-in themes are hand-crafted and have no conversation; custom themes
        # carry the transcript that designed them (and the in-flight status that
        # tells the chat whether a generation is still running).
        selected_theme = (
            None
            if themes.is_builtin(selected_slug)
            else themes.get_custom_theme(selected_slug, db.session)
        )
        return render_template(
            "themes_page/index.html",
            # Render the page AS the theme being viewed (overriding the active default),
            # previewing its working draft when one is pending — so the look is visible
            # before it's made default or published.
            theme=selected_slug,
            theme_css_url=url_for("theme_preview_css", slug=selected_slug),
            system_themes=[
                {"slug": slug, "label": label} for slug, label in themes.THEMES.items()
            ],
            custom_themes=[
                {"slug": theme.slug, "label": theme.label}
                for theme in themes.list_custom_themes(db.session)
            ],
            selected_slug=selected_slug,
            selected_label=themes.list_themes(db.session)[selected_slug],
            selected_is_builtin=themes.is_builtin(selected_slug),
            selected_conversations=selected_theme.conversations if selected_theme else [],
            selected_status=selected_theme.status if selected_theme else None,
            # A finished generation leaves a working draft (READY) awaiting Save; the
            # panel shows the publish/discard controls only then.
            selected_has_draft=(
                selected_theme is not None
                and selected_theme.status == PAGE_VERSION_STATUS_READY
                and selected_theme.working_theme is not None
            ),
            default_slug=themes.get_theme(db.session),
        )

    @app.route("/themes", methods=["GET"])
    def themes_index():
        return redirect(url_for("themes_show", slug=themes.get_theme(db.session)))

    @app.route("/themes/<slug>", methods=["GET"])
    def themes_show(slug: str):
        if not themes.theme_exists(slug, db.session):
            abort(404)
        return _render_page(slug)

    def _hx_refresh():
        # Theme CSS lives on <html data-theme> / the linked stylesheet, outside any
        # swappable fragment, so ask htmx for a full page refresh.
        response = make_response("", 204)
        response.headers["HX-Refresh"] = "true"
        return response

    @app.route("/themes/<slug>/default", methods=["POST"])
    def themes_set_default(slug: str):
        if not themes.theme_exists(slug, db.session):
            return _error(gettext("Unknown theme: %(slug)s", slug=slug), "theme_unknown", 400)
        themes.set_theme(slug, db.session)
        return _hx_refresh()

    @app.route("/themes/<slug>/publish", methods=["POST"])
    def themes_publish(slug: str):
        """Save a finished generation: promote the working draft into the published
        theme the app serves. Enabled only when a READY draft exists."""
        theme = themes.get_custom_theme(slug, db.session)
        if theme is None:
            abort(404)
        if theme.status != PAGE_VERSION_STATUS_READY or theme.working_theme is None:
            return _error(gettext("No theme draft to publish."), "theme_draft_missing", 409)
        themes.publish_theme(slug, db.session)
        return _hx_refresh()

    @app.route("/themes/<slug>/discard", methods=["POST"])
    def themes_discard(slug: str):
        """Drop a finished generation's draft and keep the published theme as-is."""
        theme = themes.get_custom_theme(slug, db.session)
        if theme is None:
            abort(404)
        themes.discard_theme_draft(slug, db.session)
        return _hx_refresh()

    @app.route("/themes/create", methods=["POST"])
    def themes_create():
        label = (request.form.get("label") or "").strip()
        if not label:
            return _error(gettext("Theme name is required"), "theme_name_required", 400)
        slug = _unique_slug(label)
        # A new theme starts published as an empty token override (the classic
        # look) with no conversation yet; the chat with the generator agent fills
        # in a working_theme that is later published over this one.
        themes.save_custom_theme(
            CustomTheme(
                slug=slug,
                label=label,
                status=PAGE_VERSION_STATUS_ACCEPTED,
                conversations=[],
                published_theme=ThemeAssets(tokens_css=f'[data-theme="{slug}"] {{\n}}\n'),
                working_theme=None,
            ), db.session
        )
        return redirect(url_for("themes_show", slug=slug))

    @app.route("/themes/<slug>/rename", methods=["POST"])
    def themes_rename(slug: str):
        """Rename a custom theme. The slug is re-derived from the new label and the
        theme moves to it, so the response redirects to the new URL."""
        if themes.is_builtin(slug):
            return _error(gettext("System themes cannot be renamed"), "system_theme_locked", 400)
        if themes.get_custom_theme(slug, db.session) is None:
            abort(404)
        label = (request.form.get("label") or "").strip()
        if not label:
            return _error(gettext("Theme name is required"), "theme_name_required", 400)
        new_slug = _unique_slug(label, exclude=slug)
        themes.rename_custom_theme(slug, new_slug, label, db.session)
        return redirect(url_for("themes_show", slug=new_slug))

    @app.route("/themes/<slug>/delete", methods=["POST"])
    def themes_delete(slug: str):
        if themes.is_builtin(slug):
            return _error(gettext("System themes cannot be deleted"), "system_theme_locked", 400)
        themes.delete_custom_theme(slug, db.session)
        return redirect(url_for("themes_index"))

    def _theme_status_payload(theme: CustomTheme) -> dict:
        """Poll contract for an in-flight theme generation: the status the client
        gates Send/Cancel on, the timestamp that drives the elapsed counter (the last
        prompt that kicked off the run), and the conversation feed."""
        started_at = next(
            (entry.created_at for entry in reversed(theme.conversations)
             if entry.type == CONVERSATION_TYPE_USER),
            None,
        )
        return asdict(ThemeStatusPayload(
            slug=theme.slug,
            status=theme.status,
            started_at=started_at,
            messages=[
                ThemeMessagePayload(type=entry.type, content=entry.content)
                for entry in theme.conversations
            ],
        ))

    @app.route("/themes/<slug>/chat", methods=["POST"])
    def themes_chat(slug: str):
        """Start or continue an async theme generation, returning at once. The run
        lives on the theme (status + transcript), not this request, so it survives tab
        close / reload. A generation already running is rejected."""
        if themes.is_builtin(slug):
            return _error(gettext("System themes cannot be generated."), "system_theme_locked", 400)
        theme = themes.get_custom_theme(slug, db.session)
        if theme is None:
            abort(404)
        if theme.status == PAGE_VERSION_STATUS_IN_PROGRESS:
            return _error(gettext("A generation is already running."), "generation_already_running", 409)
        payload = request.get_json(silent=True) or {}
        message = (payload.get("message") or "").strip()
        if not message:
            return _error(gettext("Message is required."), "message_required", 400)
        if llm_config.selected_key_missing(db.session, web_services().api_keys):
            return _error(
                gettext(
                    "No API key configured. Add your %(provider)s API key in Settings → AI Generation.",
                    provider=llm_config.selected_provider_label(db.session),
                ),
                "api_key_missing",
                400,
            )

        themes.add_theme_message(slug, CONVERSATION_TYPE_USER, message, db.session)
        themes.set_theme_status(slug, PAGE_VERSION_STATUS_IN_PROGRESS, db.session)
        task_queue.enqueue(GENERATE_THEME, slug, message)
        return jsonify(asdict(ThemeChatStarted(slug=slug))), 202

    @app.route("/themes/<slug>/status", methods=["GET"])
    def themes_status(slug: str):
        """Poll an in-flight generation: status, timing, and the conversation feed."""
        theme = themes.get_custom_theme(slug, db.session)
        if theme is None:
            abort(404)
        return _theme_status_payload(theme)

    @app.route("/themes/<slug>/cancel", methods=["POST"])
    def themes_cancel(slug: str):
        """Cancel a generation: flag CANCELLED (the running task polls this and stops).
        The published theme is untouched, so the UI snaps back to it on reload."""
        theme = themes.get_custom_theme(slug, db.session)
        if theme is None:
            abort(404)
        themes.set_theme_status(slug, PAGE_VERSION_STATUS_CANCELLED, db.session)
        return "", 204

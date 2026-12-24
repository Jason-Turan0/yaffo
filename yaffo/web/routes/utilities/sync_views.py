"""The sync automation pages: setup sections, status line, consent, Items, Test.

A sync is a type of automation, so it lives on the automation detail URL; this
module supplies its view model and the routes its sections post to. Every setup
change goes through yaffo.lib.sync.setup, which clears the consent whenever something the
consent covers changes. See docs/development/automation-sync-adapters.md (UI).
"""
from __future__ import annotations

import json
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from flask import Flask, abort, current_app, jsonify, redirect, render_template, request, url_for
from flask_babel import format_number, gettext, ngettext
from sqlalchemy.orm import Session

from yaffo.lib.automation.automation_dispatch import invoke_automation
from yaffo.lib.db import db
from yaffo.lib.db.models import (
    Album, Automation, MediaItem, SyncItem,
    EVENT_ALBUM_CHANGED, EVENT_DEVICE_ONLINE, EVENT_MEDIA_DELETED, SYNC_HANDLER_FOLDER_TARGET,
    SYNC_HANDLER_PEER_SOURCE, SYNC_ITEM_CANT_REMOVE,
    SYNC_ITEM_DELETED_AT_SOURCE, SYNC_ITEM_FAILED, SYNC_ITEM_IMPORTED, SYNC_ITEM_LINKED_EXISTING, SYNC_ITEM_PENDING,
    SYNC_ITEM_REMOVED, SYNC_ITEM_REMOVED_REMOTELY, SYNC_ITEM_REMOVING, SYNC_ITEM_SENT, SYNC_ITEM_SKIPPED,
    SYNC_ROLE_SOURCE,
    SYNC_ROLE_TARGET, TRIGGER_TYPE_EVENT, TRIGGER_TYPE_SCHEDULE,
)
from yaffo.lib.db.repositories import album_repository, media_dir_repository, p2p_repository, sync_repository, settings_repository
from yaffo.lib.db.repositories import automation_repository as repo
from yaffo.lib.db.repositories.media_filter_repository import apply_media_filters
from yaffo.lib.distance_units import get_saved_distance_unit
from yaffo.lib.filters.media_filter_params import query_params_from_wire, selections_from_wire
from yaffo.lib.filters.layout import FILTER_LAYOUT, default_keys, merge_layout
from yaffo.p2p.errors import P2PServiceError
from yaffo.p2p.peer_api import PeerApiError, parse_scope_key
from yaffo.p2p.signaling import CallError
from yaffo.web.routes.filter_panel import (
    build_filters_context, filter_selections, remote_filters_context, to_media_filters, to_query_params,
    to_wire_filters,
)
from yaffo.web.routes.utilities import sync_text
from yaffo.web.routes.utilities.sync_account import AccountView, account_view, init_sync_account_routes
from yaffo.web.routes.utilities.common import automations_sidebar_context
from yaffo.lib.sync import access, connections, guards, setup
from yaffo.lib.sync.adapters import AdapterUnavailable, LoadedAdapter, runnable_adapters
from yaffo.lib.sync.consent import has_consent
from yaffo.lib.sync.folder_target import CONVERT_FRAME, CONVERT_OFF, ON_LEAVE_KEEP
from yaffo.lib.sync.options import (
    OPTION_BOOL, OPTION_LOCAL_FOLDER, OPTION_REMOTE_COLLECTION, OPTION_REMOTE_FOLDER, OptionError,
)
from yaffo.lib.sync.preview import PREVIEW_PAGE_SIZE, PREVIEW_PAGE_SIZES, PROBLEM_SERVICE_ERROR, PROBLEM_SIGN_IN, preview_sync
from yaffo.lib.sync.schemas import (
    DEFAULT_IMPORT_LAYOUT, IMPORT_LAYOUTS, RUNTIME_NEEDS_CONSENT, RUNTIME_READY, SELECTION_ALBUM, SELECTION_QUERY,
    SELECTION_SCRIPT,
    Selection, SyncColumn, SyncSchemaError,
)
from yaffo.lib.sync.target_run import ITEM_NOT_SENT
from yaffo.lib import job_codes as codes
from yaffo.web.services import peer_transport, web_services

ITEMS_PAGE_SIZE = 25
ITEMS_PAGE_SIZES = (25, 50, 100, 250)
# The order statuses are listed in, per direction: problems first, then the main
# outcome, then the rest. A status not listed here (none today) goes last.
ITEM_STATUS_ORDER = {
    SYNC_ROLE_SOURCE: (SYNC_ITEM_FAILED, SYNC_ITEM_IMPORTED, SYNC_ITEM_LINKED_EXISTING, SYNC_ITEM_DELETED_AT_SOURCE,
                       SYNC_ITEM_SKIPPED),
    SYNC_ROLE_TARGET: (SYNC_ITEM_FAILED, SYNC_ITEM_CANT_REMOVE, SYNC_ITEM_SENT, SYNC_ITEM_PENDING, SYNC_ITEM_REMOVING,
                       SYNC_ITEM_REMOVED, SYNC_ITEM_REMOVED_REMOTELY),
}
STEP_DONE = "done"
STEP_TODO = "todo"
STEP_LOCKED = "locked"


@dataclass(frozen=True)
class OptionField:
    key: str
    type: str
    label: str
    help: str | None
    required: bool
    value: Any
    choices: list[dict]
    problem: str | None = None
    create: bool = False              # remote_collection: the picker offers a new, named one
    value_label: str | None = None    # remote types: what the chosen value is called now


@dataclass(frozen=True)
class ItemRow:
    id: int
    label: str
    status: str
    status_label: str
    error: str | None
    where: str | None
    media_item_id: int | None
    sent_as: str | None
    updated_at: Any


@dataclass
class SyncPage:
    automation: Automation
    adapter: LoadedAdapter
    column: SyncColumn
    role: str
    status_text: str
    status_chip: str
    options: list[OptionField]
    options_done: bool
    where_done: bool
    albums: list[Album] = field(default_factory=list)
    filter_match_count: int | None = None
    filter_summary: str | None = None
    media_dirs: list[dict] = field(default_factory=list)
    import_root_path: str | None = None
    triggers: list[TriggerSummary] = field(default_factory=list)
    consent_terms: list[ConsentTerm] = field(default_factory=list)
    missing_labels: list[str] = field(default_factory=list)
    consented: bool = False
    missing: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    folder_target: bool = False
    summary: str | None = None
    options_summary: str | None = None
    where_summary: str | None = None
    status: str = RUNTIME_READY
    attention: bool = False
    account: AccountView | None = None
    hosts: list[str] = field(default_factory=list)
    items_summary: str | None = None
    layout_choices: list[dict[str, str]] = field(default_factory=sync_text.import_layout_choices)
    peer_source: bool = False
    shown_options: dict[str, Any] = field(default_factory=dict)
    import_summary: str | None = None

    @property
    def options_locked(self) -> bool:
        return self.account is not None and not self.account.done

    @property
    def is_web(self) -> bool:
        return self.account is not None

    @property
    def reviews_before_enable(self) -> bool:
        """Turning it on goes through the review modal: it reaches past this machine
        (a web account or a paired device)."""
        return self.is_web or self.peer_source

    @property
    def selection(self) -> Selection | None:
        return self.column.config.selection

    @property
    def can_turn_on(self) -> bool:
        return not self.missing and not (self.consented and self.automation.enabled)


def display_path(path: str | None) -> str | None:
    """A path as people read it: the home folder shown as ~."""
    if not path:
        return path
    home = str(Path.home())
    if path == home or path.startswith(home + "/") or path.startswith(home + "\\"):
        return "~" + path[len(home):]
    return path


def _option_label(text: str) -> str:
    return gettext(text) if text else text


REMOTE_TYPES = (OPTION_REMOTE_FOLDER, OPTION_REMOTE_COLLECTION)
# Files shown on the peer filter screen: each is a live preview call to the device.
PEER_FILTER_PREVIEW_SIZE = 24


def remote_value_label(value: Any) -> str | None:
    if isinstance(value, dict) and value.get("new"):
        return gettext("%(name)s (new)", name=value.get("label"))
    if isinstance(value, dict):
        return value.get("label")
    return None


def shown_options(session: Session, adapter: LoadedAdapter, options: dict[str, Any]) -> dict[str, Any]:
    """The options as the page names them: a paired device by its current name. The
    saved label is the name it had when it was chosen and is part of the consent hash,
    so renaming the device doesn't rewrite it (that would turn the sync off)."""
    device = options.get("device")
    if adapter.handler_key != SYNC_HANDLER_PEER_SOURCE or not isinstance(device, dict) or not device.get("id"):
        return options
    known = p2p_repository.get_known_device(session, device["id"])
    if known is None or not known.display_name:
        return options
    return {**options, "device": {**device, "label": known.display_name}}


def _option_fields(adapter: LoadedAdapter, values: dict, session: Session) -> list[OptionField]:
    fields = []
    shown = shown_options(session, adapter, values)
    for key, spec in adapter.options.items():
        value = values.get(key)
        problem = None
        if spec["type"] == OPTION_LOCAL_FOLDER and value:
            check = (guards.folder_source_problem if adapter.role == SYNC_ROLE_SOURCE
                     else guards.folder_target_problem)
            problem = sync_text.guard_text(check(session, Path(value)))
        fields.append(OptionField(
            key=key, type=spec["type"], label=_option_label(spec.get("label", key)),
            help=_option_label(spec["help"]) if spec.get("help") else None,
            required=bool(spec.get("required") or spec.get("needed")),
            value=value if value is not None else spec.get("default"),
            choices=[{"value": c["value"], "label": _option_label(c["label"])} for c in spec.get("choices", [])],
            problem=problem, create=bool(spec.get("create")),
            value_label=remote_value_label(shown.get(key)) if spec["type"] in REMOTE_TYPES else None,
        ))
    return fields


def _matching_count(session: Session, query: dict | None) -> int | None:
    if not query:
        return None
    return apply_media_filters(session, session.query(MediaItem.id), selections_from_wire(query)).count()


def _import_root_path(session: Session, import_root: dict | None) -> str | None:
    if not import_root:
        return None
    root, _ = guards.resolve_import_root(session, import_root)
    return str(root) if root else None


@dataclass(frozen=True)
class TriggerSummary:
    """One enabled trigger, for the When section. A schedule's cron is described in
    the browser (the cron builder's describeCron), like on the triggers screen."""
    kind: str
    cron: str | None = None
    text: str | None = None


def _triggers(session: Session, automation: Automation) -> list[TriggerSummary]:
    summaries = []
    for trigger in sorted(automation.triggers, key=lambda t: t.id):
        if not trigger.enabled:
            continue
        if trigger.trigger_type == TRIGGER_TYPE_SCHEDULE:
            summaries.append(TriggerSummary(kind=TRIGGER_TYPE_SCHEDULE, cron=trigger.cron))
        elif trigger.event_type == EVENT_ALBUM_CHANGED:
            summaries.append(TriggerSummary(kind=TRIGGER_TYPE_EVENT,
                                            text=gettext("When the album changes (after a minute's quiet)")))
        elif trigger.event_type == EVENT_MEDIA_DELETED:
            summaries.append(TriggerSummary(kind=TRIGGER_TYPE_EVENT,
                                            text=gettext("When a sent photo is deleted from Yaffo")))
        elif trigger.event_type == EVENT_DEVICE_ONLINE:
            summaries.append(TriggerSummary(kind=TRIGGER_TYPE_EVENT,
                                            text=gettext("When the device comes online (after a minute's quiet)")))
        else:
            summaries.append(TriggerSummary(kind=TRIGGER_TYPE_EVENT, text=trigger.event_type))
    return summaries


@dataclass(frozen=True)
class ConsentTerm:
    """One line of what the user agrees to when turning a sync on."""
    label: str
    value: str


def consent_terms(session: Session, page_column: SyncColumn, adapter: LoadedAdapter) -> list[ConsentTerm]:
    """What the sync will do, line by line, for the review before turning it on.
    Every line is covered by the consent hash: changing any of them turns the sync off."""
    config = page_column.config
    options = config.options
    if config.role == SYNC_ROLE_SOURCE and adapter.needs_connection:
        return _web_source_terms(session, config, adapter)
    if config.role == SYNC_ROLE_TARGET and adapter.needs_connection:
        return _web_target_terms(session, config, adapter)
    if adapter.handler_key == SYNC_HANDLER_PEER_SOURCE:
        return _peer_source_terms(session, config, adapter)
    if config.role == SYNC_ROLE_SOURCE:
        root = _import_root_path(session, config.import_root)
        if not options.get("folder") or not root:
            return []
        return [
            ConsentTerm(gettext("Copies new photos from"), display_path(adapter.handler.describe_source(options))),
            ConsentTerm(gettext("Into"), sync_text.import_into_text(display_path(root),
                                                                   (config.import_root or {}).get("layout"))),
            ConsentTerm(gettext("Already in your library"), gettext("Linked, not copied again")),
            ConsentTerm(gettext("The originals"), gettext("Never changed or deleted")),
        ]
    if not options.get("folder") or config.selection is None:
        return []
    if config.selection.kind == SELECTION_ALBUM:
        album = session.get(Album, config.selection.album_id)
        what = gettext("The photos in the album %(album)s", album=album.name if album else "?")
    elif config.selection.kind == SELECTION_SCRIPT:
        what = gettext("The photos selected by your custom rule")
    else:
        what = gettext("The photos matching your filter")
    convert = options.get("convert", CONVERT_OFF)
    form = (gettext("JPEG copies, sized for a photo frame") if convert == CONVERT_FRAME
            else gettext("JPEG copies") if convert != CONVERT_OFF else gettext("Copies of the originals"))
    if options.get("on_leave") == ON_LEAVE_KEEP:
        leave = gettext("Its copy stays in the folder")
    else:
        leave = gettext("Yaffo deletes its copy, to the trash (only copies it wrote and nobody changed)")
    return [
        ConsentTerm(gettext("Sends"), what),
        ConsentTerm(gettext("To"), display_path(adapter.handler.describe_destination(options))),
        ConsentTerm(gettext("As"), form),
        ConsentTerm(gettext("If a photo leaves or is deleted"), leave),
    ]


def _web_source_terms(session: Session, config, adapter: LoadedAdapter) -> list[ConsentTerm]:
    """The review before turning on a web source: from where, as which account, into
    where, and which hosts Yaffo will talk to for it."""
    root = _import_root_path(session, config.import_root)
    connection = connections.get(session, config.connection_key)
    if root is None or connection is None:
        return []
    service = adapter.preset.label if adapter.preset else adapter.name
    return [
        ConsentTerm(gettext("Copies new photos and videos from"), adapter.handler.describe_source(config.options)),
        ConsentTerm(gettext("Signed in as"), connection.account_label or connection.account_id),
        ConsentTerm(gettext("Into"), sync_text.import_into_text(display_path(root),
                                                               (config.import_root or {}).get("layout"))),
        ConsentTerm(gettext("Already in your library"), gettext("Linked, not copied again")),
        ConsentTerm(gettext("Deleted in %(service)s", service=service), gettext("Kept in your library")),
        ConsentTerm(gettext("Yaffo talks to"), ", ".join(access.hosts(session, adapter, config.connection_key))),
        ConsentTerm(gettext("In %(service)s", service=service), gettext("Nothing is changed or deleted")),
    ]


def _peer_source_terms(session: Session, config, adapter: LoadedAdapter) -> list[ConsentTerm]:
    """The review before turning on an import from a paired device: from where, into
    where, and by which paths the photos may travel."""
    options = shown_options(session, adapter, config.options)
    root = _import_root_path(session, config.import_root)
    device = remote_value_label(options.get("device"))
    if root is None or not device or not remote_value_label(options.get("scope")):
        return []
    if options.get("allow_relay"):
        paths = gettext("On your network, over a direct connection, or through Yaffo's relay "
                        "(up to %(num)s GB per run)", num=format_number(options.get("relay_budget_gb") or 0))
    else:
        paths = gettext("Only on your network or over a direct connection")
    which = gettext("Only those matching your filters") if config.source_filters else gettext("All of them")
    return [
        ConsentTerm(gettext("Copies new photos and videos from"), adapter.handler.describe_source(options)),
        ConsentTerm(gettext("Which ones"), which),
        ConsentTerm(gettext("Into"), sync_text.import_into_text(display_path(root),
                                                               (config.import_root or {}).get("layout"))),
        ConsentTerm(gettext("Already in your library"), gettext("Linked, not copied again")),
        ConsentTerm(gettext("Copied"), paths),
        ConsentTerm(gettext("Deleted or no longer shared on %(device)s", device=device),
                    gettext("Kept in your library")),
        ConsentTerm(gettext("On %(device)s", device=device), gettext("Nothing is changed or deleted")),
    ]


def _web_target_terms(session: Session, config, adapter: LoadedAdapter) -> list[ConsentTerm]:
    if config.selection is None:
        return []
    connection = connections.get(session, config.connection_key)
    if connection is None:
        return []
    if config.selection.kind == SELECTION_ALBUM:
        album = session.get(Album, config.selection.album_id)
        what = gettext("The photos in the album %(album)s", album=album.name if album else "?")
    elif config.selection.kind == SELECTION_SCRIPT:
        what = gettext("The photos selected by your custom rule")
    else:
        what = gettext("The photos matching your filter")
    terms = [
        ConsentTerm(gettext("Sends"), what),
        ConsentTerm(gettext("To"), adapter.handler.describe_destination(config.options)),
        ConsentTerm(gettext("Signed in as"), connection.account_label or connection.account_id),
        ConsentTerm(gettext("Yaffo talks to"), ", ".join(access.hosts(session, adapter, config.connection_key))),
    ]
    if adapter.provider == "google_photos":
        terms.append(ConsentTerm(gettext("If a photo leaves the selection"),
                                 gettext("Removed from Yaffo's album; the upload stays in your Google Photos library")))
    elif adapter.provider == "onedrive":
        terms.append(ConsentTerm(gettext("If a photo leaves the selection"),
                                 gettext("Yaffo deletes its unchanged copy from OneDrive")))
    elif adapter.provider == "immich":
        terms.append(ConsentTerm(gettext("If a photo leaves the selection"),
                                 gettext("Taken out of the album; a photo Yaffo uploaded also goes to Immich's trash")))
        terms.append(ConsentTerm(gettext("Photos Immich already has"),
                                 gettext("Added to the album, not uploaded again")))
    if adapter.provider in ("google_photos", "onedrive"):
        terms.append(ConsentTerm(gettext("Cloud filenames"),
                                 gettext("Include a Yaffo id so an interrupted upload is not duplicated")))
    return terms


def missing_labels(page_missing: list[str], role: str, web: bool = False) -> list[str]:
    """What still has to be done before the sync can be turned on, in words."""
    labels = []
    for code in page_missing:
        if code == "account":
            labels.append(gettext("Sign in"))
            continue
        if code == "import_root":
            text = gettext("Choose where in your library the photos go")
        elif code == "selection":
            text = gettext("Choose what to send")
        elif code == "selector_code":
            text = gettext("Publish the custom rule")
        elif code in ("option:folder", "folder") and web:
            text = (gettext("Choose a folder to import from") if role == SYNC_ROLE_SOURCE
                    else gettext("Choose a destination folder"))
        elif code in ("option:folder", "folder"):
            text = (gettext("Choose a folder to copy from") if role == SYNC_ROLE_SOURCE
                    else gettext("Choose a folder outside your library"))
        elif code == "option:device":
            text = gettext("Choose a paired device")
        elif code == "option:scope":
            text = gettext("Choose what to import from the device")
        else:
            text = gettext("Finish the folder and options")
        if text not in labels:
            labels.append(text)
    return labels


def build_page(session: Session, automation: Automation) -> SyncPage | None:
    try:
        column = sync_repository.load_sync(automation)
        adapter = setup.adapter_of(session, automation)
    except (SyncSchemaError, AdapterUnavailable):
        return None
    config, runtime = column.config, column.runtime
    options = _option_fields(adapter, config.options, session)
    options_done = all(o.value not in (None, "") or not o.required for o in options) and \
        not any(o.problem for o in options)
    account = account_view(session, automation, adapter, config)
    if account is not None and not account.done:
        options_done = False
    consented = has_consent(config, adapter, automation.published_code)
    status = runtime.status if consented or runtime.status != RUNTIME_READY else RUNTIME_NEEDS_CONSENT
    chip = ("chip-success" if automation.enabled and status == RUNTIME_READY else
            "chip-warning" if status != RUNTIME_READY else "")
    page = SyncPage(
        automation=automation, adapter=adapter, column=column, role=config.role,
        status_text=sync_text.runtime_text(status, runtime.pause_code, automation.enabled),
        status_chip=chip, options=options, options_done=options_done,
        where_done=bool(config.import_root if config.role == SYNC_ROLE_SOURCE else config.selection),
        triggers=_triggers(session, automation),
        consent_terms=consent_terms(session, column, adapter),
        consented=consented,
        missing=setup.missing_setup(session, automation) + [o.key for o in options if o.problem],
        counts=sync_repository.status_counts(session, automation.id),
        folder_target=adapter.handler_key == SYNC_HANDLER_FOLDER_TARGET,
        account=account, hosts=access.hosts(session, adapter, config.connection_key),
        peer_source=adapter.handler_key == SYNC_HANDLER_PEER_SOURCE,
        shown_options=shown_options(session, adapter, config.options),
    )
    if config.role == SYNC_ROLE_TARGET:
        page.albums = album_repository.list_albums(session)
        if config.selection and config.selection.kind == SELECTION_QUERY:
            page.filter_match_count = _matching_count(session, config.selection.query)
    else:
        page.media_dirs = media_dir_repository.list_media_dirs(session)
        page.import_root_path = _import_root_path(session, config.import_root)
    page.missing_labels = missing_labels(page.missing, config.role, web=account is not None)
    page.status = status
    page.attention = status != RUNTIME_READY and status != RUNTIME_NEEDS_CONSENT
    page.options_summary = _options_summary(
        options, hide_layout=page.role == SYNC_ROLE_TARGET and config.selection is not None
        and config.selection.kind == SELECTION_SCRIPT)
    page.where_summary = _where_summary(session, page)
    if page.peer_source:
        page.import_summary = _import_summary(page)
    page.summary = _summary(page)
    page.items_summary = items_summary(page.counts, config.role, page.folder_target)
    return page


def _options_summary(options: list[OptionField], *, hide_layout: bool = False) -> str | None:
    """The options in one line, for the collapsed section: the folder, then each
    choice's label."""
    parts = []
    for option in options:
        if hide_layout and option.key == "layout":
            continue
        if option.type == OPTION_LOCAL_FOLDER and option.value:
            parts.append(display_path(option.value))
        elif option.type in REMOTE_TYPES and option.value_label:
            parts.append(option.value_label)
        elif option.choices:
            label = next((c["label"] for c in option.choices if c["value"] == option.value), None)
            if label:
                parts.append(label)
        elif option.type == OPTION_BOOL and option.value:
            parts.append(option.label)
    return " · ".join(parts) or None


def _import_summary(page: SyncPage) -> str:
    """What a peer import takes from its share, for the collapsed section."""
    if page.column.config.source_filters:
        return gettext("Photos matching a filter")
    scope = remote_value_label(page.shown_options.get("scope"))
    return gettext("Everything in %(scope)s", scope=scope) if scope else gettext("Everything it shares")


def _where_summary(session: Session, page: SyncPage) -> str | None:
    config = page.column.config
    if page.role == SYNC_ROLE_SOURCE:
        if not page.import_root_path:
            return None
        layout = sync_text.import_layout_label((config.import_root or {}).get("layout")).lower()
        return f"{display_path(page.import_root_path)} · {layout}"
    if config.selection is None:
        return None
    if config.selection.kind == SELECTION_ALBUM:
        album = session.get(Album, config.selection.album_id)
        return gettext("The album %(album)s", album=album.name) if album else gettext("A deleted album")
    if config.selection.kind == SELECTION_SCRIPT:
        return gettext("Custom rule")
    return ngettext("Photos matching a filter (%(num)d now)", "Photos matching a filter (%(num)d now)",
                    page.filter_match_count or 0)


def _summary(page: SyncPage) -> str | None:
    """A short description of what the sync does for the page header."""
    if page.peer_source:
        source = page.adapter.handler.describe_source(page.shown_options)
        if source:
            return gettext("Imports new photos from %(source)s", source=source)
        return gettext("Copies new photos from a paired device into your library.")
    if page.is_web and page.role == SYNC_ROLE_SOURCE:
        options = page.column.config.options
        if any(remote_value_label(options.get(o.key)) for o in page.options if o.type in REMOTE_TYPES):
            return gettext("Imports new photos from %(source)s",
                           source=page.adapter.handler.describe_source(options))
        return gettext("Imports new photos from %(service)s into your library.",
                       service=page.account.provider_label)
    if page.is_web and page.role == SYNC_ROLE_TARGET:
        destination = page.adapter.handler.describe_destination(page.column.config.options)
        return gettext("%(what)s → %(destination)s", what=page.where_summary or gettext("Selected photos"),
                       destination=destination)
    folder = display_path(next((o.value for o in page.options if o.type == OPTION_LOCAL_FOLDER), None))
    if page.role == SYNC_ROLE_SOURCE:
        if folder:
            return gettext("Imports new photos from %(source)s", source=folder)
        return gettext("Copies new photos from a folder into your library.")
    if folder and page.where_summary:
        return gettext("%(what)s → %(folder)s", what=page.where_summary, folder=folder)
    return gettext("Keeps an album or a filter's photos copied to a folder.")


def connection_key_of(automation: Automation) -> str | None:
    if not automation.is_sync:
        return None
    try:
        return sync_repository.load_sync(automation).config.connection_key
    except SyncSchemaError:
        return None


def can_enable(session: Session, automation: Automation) -> bool:
    page = build_page(session, automation)
    return page is not None and page.consented and not page.missing


@dataclass(frozen=True)
class StatusChip:
    code: str
    label: str
    count: int


@dataclass
class ItemsPage:
    """One page of the Items panel: the rows, the status chips for the current
    search, and the pagination component's state (pages count from 0)."""
    rows: list[ItemRow]
    counts: dict[str, int]
    chips: list[StatusChip]
    pagination: dict[str, Any]


def ordered_statuses(counts: dict[str, int], role: str) -> list[str]:
    order = ITEM_STATUS_ORDER.get(role, ())
    return sorted(counts, key=lambda code: (order.index(code) if code in order else len(order), code))


def status_chips(counts: dict[str, int], role: str, selected: str | None, folder_target: bool) -> list[StatusChip]:
    """A chip per status that occurs (with the current search), in the direction's
    order. The selected status always has one, even at 0, so a search that empties
    it still shows which filter is on."""
    shown = dict(counts)
    if selected and selected not in shown:
        shown[selected] = 0
    return [StatusChip(code, sync_text.item_status_label(code, folder_target), shown[code])
            for code in ordered_statuses(shown, role)]


def _item_label(row: SyncItem, item: MediaItem | None) -> str:
    if item is not None:
        return Path(item.full_file_path).name
    details = row.details or {}
    name = details.get("filename") or (details.get("record") or {}).get("filename")
    return name or row.remote_id or row.item_key


def _item_where(row: SyncItem, item: MediaItem | None, role: str) -> str | None:
    """Sources: where the photo is in the library. Targets: where it was sent (a
    Folder target's path inside the folder, or the routing target)."""
    if role == SYNC_ROLE_SOURCE:
        return display_path(item.full_file_path) if item is not None else None
    return row.remote_id or row.target


def items_page(session: Session, automation_id: int, role: str, status: str | None, search: str | None,
               page: int, page_size: int, folder_target: bool) -> ItemsPage:
    counts = sync_repository.status_counts(session, automation_id, search)
    total = counts.get(status, 0) if status else sum(counts.values())
    last_page = max(0, (total - 1) // page_size)
    page = min(max(0, page), last_page)
    found = sync_repository.items_page(session, automation_id, status, page * page_size, page_size, search)
    rows = [ItemRow(
        id=row.id, label=_item_label(row, item), status=row.status,
        status_label=sync_text.item_status_label(row.status, folder_target),
        error=sync_text.item_error_text(row.error_code), where=_item_where(row, item, role),
        media_item_id=item.id if item is not None else None,
        sent_as=gettext("sent as JPEG") if (row.details or {}).get("sent_as") else None,
        updated_at=row.updated_at,
    ) for row, item in found]
    return ItemsPage(rows=rows, counts=counts, chips=status_chips(counts, role, status, folder_target), pagination={
        "current_page": page, "total_items": total, "page_size": page_size, "page_sizes": list(ITEMS_PAGE_SIZES),
    })


def items_summary(counts: dict[str, int], role: str, folder_target: bool) -> str | None:
    """The Items panel's heading line: each status with its count, in the same
    order as the chips."""
    if not counts:
        return None
    return " · ".join(f"{format_number(counts[code])} {sync_text.item_status_label(code, folder_target).lower()}"
                      for code in ordered_statuses(counts, role))


def _require_peer_sync(slug: str) -> Automation:
    automation = _require_sync(slug)
    try:
        adapter = setup.adapter_of(db.session, automation)
    except (SyncSchemaError, AdapterUnavailable):
        abort(404)
    if adapter.handler_key != SYNC_HANDLER_PEER_SOURCE:
        abort(404)
    return automation


def _require_sync(slug: str) -> Automation:
    automation = repo.get_by_slug(db.session, slug)
    if automation is None or not automation.is_sync:
        abort(404)
    return automation


def _back(automation: Automation, error: str | None = None):
    if error:
        return redirect(url_for("automations_show", slug=automation.slug, sync_error=error))
    return redirect(url_for("automations_show", slug=automation.slug))


def create_from_form(session: Session, name: str, kind: str, adapter_id: str | None) -> Automation | None:
    """A new sync from the New automation dialog's Import/Send choice."""
    role = {"import": SYNC_ROLE_SOURCE, "send": SYNC_ROLE_TARGET}.get(kind)
    if role is None:
        return None
    adapters = {a.id: a for a in runnable_adapters(session, role)}
    try:
        adapter = adapters[int(adapter_id or 0)]
    except (KeyError, ValueError):
        return None
    automation = setup.create_sync(session, name, adapter.id)
    if role == SYNC_ROLE_SOURCE:
        dirs = media_dir_repository.list_media_dirs(session)
        if dirs:
            setup.set_import_root(session, automation, dirs[0]["id"], setup.default_import_subpath(name))
    return automation


def init_sync_routes(app: Flask) -> None:
    init_sync_account_routes(app)

    @app.route("/utilities/automations/<slug>/sync/options", methods=["POST"])
    def sync_update_options(slug: str):
        automation = _require_sync(slug)
        adapter = setup.adapter_of(db.session, automation)
        values = {}
        for key, spec in adapter.options.items():
            if spec["type"] == OPTION_BOOL:
                values[key] = key in request.form
            elif spec["type"] in REMOTE_TYPES:
                raw = request.form.get(key, "").strip()
                try:
                    values[key] = json.loads(raw) if raw else None
                except ValueError:
                    return _back(automation, error="not_remote_value")
            elif key in request.form:
                values[key] = request.form.get(key, "").strip()
        try:
            setup.set_options(db.session, automation, values)
        except OptionError as e:
            return _back(automation, error=e.code)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/selection", methods=["POST"])
    def sync_update_selection(slug: str):
        automation = _require_sync(slug)
        kind = request.form.get("kind")
        if kind == SELECTION_ALBUM:
            album_id = request.form.get("album_id", type=int)
            if album_id is None or db.session.get(Album, album_id) is None:
                return _back(automation, error="album_required")
            setup.set_selection(db.session, automation, Selection(kind=SELECTION_ALBUM, album_id=album_id))
        elif kind == SELECTION_SCRIPT:
            setup.set_selection(db.session, automation, Selection(kind=SELECTION_SCRIPT))
            return redirect(url_for("automations_edit", slug=automation.slug))
        elif kind == SELECTION_QUERY:
            if not request.args:
                return redirect(url_for("sync_filter", slug=automation.slug))
            filters = build_filters_context(db.session, request.args)
            wire = to_wire_filters(filters)
            if not wire:
                return _back(automation, error="filter_required")
            setup.set_selection(db.session, automation, Selection(kind=SELECTION_QUERY, query=wire))
        else:
            abort(400)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/import-filter", methods=["POST"])
    def sync_update_import_filter(slug: str):
        """A peer import's "What to import": everything the share holds, or only the
        photos matching a filter (chosen on the peer filter screen, whose filters
        arrive as the querystring)."""
        automation = _require_peer_sync(slug)
        kind = request.form.get("kind")
        if kind == "all":
            setup.set_import_filters(db.session, automation, None)
        elif kind == SELECTION_QUERY:
            if not request.args:
                return redirect(url_for("sync_peer_filter", slug=automation.slug))
            filters = to_wire_filters(filter_selections(db.session, request.args))
            if not filters:
                return _back(automation, error="filter_required")
            setup.set_import_filters(db.session, automation, filters)
        else:
            abort(400)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/peer-filter", methods=["GET"])
    def sync_peer_filter(slug: str):
        """Choose which of a share's photos a peer import takes: the filter panel
        over the paired device's library (its facets, scoped to the grant), how many
        files match, and a preview. Opens on the saved filter when there is one."""
        automation = _require_peer_sync(slug)
        config = sync_repository.load_sync(automation).config
        device = config.options.get("device") or {}
        scope_value = config.options.get("scope") or {}
        if not device.get("id") or not scope_value.get("id"):
            return _back(automation, error="setup_incomplete")
        if not request.args and config.source_filters:
            return redirect(url_for("sync_peer_filter", slug=automation.slug, **query_params_from_wire(
                config.source_filters, get_saved_distance_unit(db.session))))
        try:
            scope = parse_scope_key(scope_value["id"])
        except PeerApiError:
            return _back(automation, error="setup_incomplete")
        selections = filter_selections(db.session, request.args)
        filters = to_wire_filters(selections)
        result, error = {}, None
        service = current_app.extensions.get("p2p_service")
        if service is None:
            error = gettext("Device sharing is not running.")
        else:
            try:
                result = service.list_files.send(device["id"], scope.media_dir_id, scope.relative_path, filters,
                                                 offset=0, limit=PEER_FILTER_PREVIEW_SIZE, album_id=scope.album_id)
            except (CallError, P2PServiceError) as exc:
                error = gettext("Could not ask the device: %(reason)s", reason=str(exc))
            except FutureTimeoutError:
                error = gettext("The device didn't answer. Is it online?")
        shown = shown_options(db.session, setup.adapter_of(db.session, automation), config.options)
        return render_template(
            "utilities/sync_peer_filter.html", selected=automation,
            device_id=device["id"], device_name=remote_value_label(shown.get("device")),
            scope=scope, scope_label=remote_value_label(scope_value),
            filters=remote_filters_context(selections, result.get("facets") or {}),
            files=result.get("files") or [], match_count=int(result.get("total") or 0), error=error,
            filter_layout=merge_layout(settings_repository.get(db.session, FILTER_LAYOUT)), filter_default_keys=default_keys(),
            has_filters=bool(filters),
        )

    @app.route("/utilities/automations/<slug>/sync/filter", methods=["GET"])
    def sync_filter(slug: str):
        """Choose "photos matching a filter": the library's filter panel, the number
        of photos it matches, and a preview of the first ones."""
        automation = _require_sync(slug)
        filters = build_filters_context(db.session, request.args)
        query = apply_media_filters(db.session, db.session.query(MediaItem), to_media_filters(filters))
        total = query.count()
        preview = query.order_by(MediaItem.date_taken.desc()).limit(24).all()
        return render_template(
            "utilities/sync_filter.html", selected=automation, filters=filters, match_count=total,
            preview=preview, filter_params=to_query_params(filters),
            filter_layout=merge_layout(settings_repository.get(db.session, FILTER_LAYOUT)), filter_default_keys=default_keys(),
            has_filters=bool(to_wire_filters(filters)),
        )

    @app.route("/utilities/automations/<slug>/sync/import-root", methods=["POST"])
    def sync_update_import_root(slug: str):
        automation = _require_sync(slug)
        media_dir_id = request.form.get("media_dir_id") or ""
        subpath = request.form.get("subpath") or ""
        layout = request.form.get("layout") or DEFAULT_IMPORT_LAYOUT
        if layout not in IMPORT_LAYOUTS:
            return _back(automation, error="unknown_layout")
        _, problem = guards.resolve_import_root(db.session, {"media_dir_id": media_dir_id, "subpath": subpath})
        if problem and problem != guards.PROBLEM_MEDIA_DIR_MISSING:
            return _back(automation, error=problem)
        setup.set_import_root(db.session, automation, media_dir_id, subpath, layout)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/turn-on", methods=["POST"])
    def sync_turn_on(slug: str):
        automation = _require_sync(slug)
        page = build_page(db.session, automation)
        if page is None or page.missing:
            return _back(automation, error="setup_incomplete")
        setup.turn_on(db.session, automation)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/turn-off", methods=["POST"])
    def sync_turn_off(slug: str):
        setup.turn_off(db.session, _require_sync(slug))
        return _back(_require_sync(slug))

    @app.route("/utilities/automations/<slug>/sync/items", methods=["GET"])
    def sync_items(slug: str):
        """The Items panel's body: status chips with counts, the page of rows, and the
        pager, all narrowed by the search box (`q`)."""
        automation = _require_sync(slug)
        status = request.args.get("status") or None
        search = (request.args.get("q") or "").strip()[:200] or None
        page_number = request.args.get("page", default=0, type=int) or 0
        page_size = request.args.get("page-size", default=ITEMS_PAGE_SIZE, type=int)
        if page_size not in ITEMS_PAGE_SIZES:
            page_size = ITEMS_PAGE_SIZE
        adapter = setup.adapter_of(db.session, automation)
        folder_target = adapter.handler_key == SYNC_HANDLER_FOLDER_TARGET
        result = items_page(db.session, automation.id, adapter.role, status, search, page_number, page_size,
                            folder_target)
        return render_template(
            "utilities/sync_items.html", selected=automation, status=status, search=search or "",
            items=result, role=adapter.role, folder_target=folder_target,
        )

    @app.route("/utilities/automations/<slug>/sync/items/retry", methods=["POST"])
    def sync_retry_failed(slug: str):
        """Make failed items eligible again (including ones the target refused) and
        start a run."""
        automation = _require_sync(slug)
        db.session.query(SyncItem).filter(
            SyncItem.automation_id == automation.id, SyncItem.status == SYNC_ITEM_FAILED,
        ).update({SyncItem.error_code: ITEM_NOT_SENT}, synchronize_session=False)
        db.session.commit()
        if automation.enabled:
            invoke_automation(automation, None)
        return _back(automation)

    @app.route("/utilities/automations/<slug>/sync/test", methods=["POST"])
    def sync_test(slug: str):
        automation = _require_sync(slug)
        params = request.get_json(silent=True) or {}
        if not isinstance(params, dict):
            params = {}
        page = params.get("page", 0)
        page_size = params.get("page_size", PREVIEW_PAGE_SIZE)
        page = page if isinstance(page, int) and not isinstance(page, bool) else 0
        page_size = page_size if isinstance(page_size, int) and not isinstance(page_size, bool) else PREVIEW_PAGE_SIZE
        preview = preview_sync(db.session, web_services().secrets, peer_transport(), automation, page, page_size)
        payload = asdict(preview)
        payload["problem_text"] = _preview_problem_text(payload["problem"])
        payload["pagination_html"] = render_template("utilities/sync_test_pager.html", pagination={
            "current_page": preview.current_page, "total_items": preview.total_items,
            "page_size": preview.page_size, "page_sizes": PREVIEW_PAGE_SIZES,
        })
        return jsonify(payload)


def render_sync_page(automation: Automation, recent_runs: list, trigger_context: dict) -> str:
    page = build_page(db.session, automation)
    if page is None:
        abort(500)
    return render_template(
        "utilities/sync_detail.html", selected=automation, selected_slug=automation.slug, sync=page,
        recent_runs=recent_runs, sync_error=request.args.get("sync_error"),
        sync_error_text=error_text(request.args.get("sync_error")),
        **trigger_context,
        **automations_sidebar_context(),
    )


def _preview_problem_text(code: str | None) -> str | None:
    if not code:
        return None
    if code == "setup_incomplete":
        return gettext("Finish the setup first.")
    if code == "invalid_config":
        return gettext("This sync's setup can't be used.")
    if code == codes.OUTCOME_SYNC_WAITING_FOR_FOLDER:
        return gettext("The folder isn't connected.")
    if code in sync_text.PEER_OUTCOMES:
        return sync_text.outcome_sentence({"outcome": code})
    if code == PROBLEM_SIGN_IN:
        return gettext("Sign in first.")
    if code == PROBLEM_SERVICE_ERROR:
        return gettext("The service didn't answer as expected. Try again in a while.")
    return sync_text.pause_text(code)


def error_text(code: str | None) -> str | None:
    if not code:
        return None
    return {
        "album_required": gettext("Choose an album."),
        "filter_required": gettext("Set at least one filter first."),
        "setup_incomplete": gettext("Finish the setup first."),
        "required": gettext("Fill in the required fields."),
        "not_absolute": gettext("Choose a folder with the folder picker."),
        "not_remote_value": gettext("Use Choose… to select a device, folder, or album."),
        "bad_new_name": gettext("Give the new album a name of at most 200 characters."),
        "unknown_layout": gettext("Choose how to arrange the photos."),
        "sign_in_failed": gettext("The sign-in didn't complete. Try again."),
        "account_unknown": gettext("That account isn't available any more."),
        "instance_missing": gettext("Enter the server's address."),
        "instance_invalid": gettext("That isn't a server address. Enter one like https://photos.example.com."),
        "instance_has_path": gettext("Enter only the server's address, without a path."),
        "instance_http_public": gettext("A server on the internet must use https."),
        "instance_http_unconfirmed": gettext("This server uses http. Confirm the warning to connect to it anyway."),
        "api_key_missing": gettext("Enter the key."),
        "api_key_invalid": gettext("That key can't be right: it's too long or has line breaks."),
        "username_missing": gettext("Enter the username."),
        "password_missing": gettext("Enter the password."),
        "username_invalid": gettext("That username can't be right."),
        "password_invalid": gettext("That password can't be right."),
        "rejected": gettext("The service refused that key or password."),
        "unreachable": gettext("Yaffo couldn't reach the server. Check the address and that it's running."),
        "tls_failed": gettext("The server didn't answer a secure (https) connection. If it uses http on your home "
                              "network, enter its address starting with http://."),
        "whoami_failed": gettext("The server answered, but not as expected. Check the address."),
    }.get(code) or sync_text.guard_text(code)

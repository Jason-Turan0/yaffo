"""Test: what a sync run would do, without doing it.

Targets: the diff against the ledger ("would add 12, remove 3") and how many photos
would be converted. Sources: the records, listed a page at a time until the listing
ends or the time budget runs out, each marked new, already imported, already in the
library, or edited. No files are written, nothing is downloaded, and the ledger
isn't touched.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from yaffo.lib.db.models import (
    Automation, MediaItem,
    SYNC_ITEM_CANT_REMOVE, SYNC_ITEM_DELETED_AT_SOURCE, SYNC_ITEM_FAILED, SYNC_ITEM_PENDING,
    SYNC_ITEM_REMOVED_REMOTELY, SYNC_ITEM_REMOVING, SYNC_ITEM_SENT, SYNC_ROLE_SOURCE,
)
from yaffo.lib.db.repositories import sync_repository
from yaffo.lib.secrets import SecretStore
from yaffo.lib.sync import access, setup
from yaffo.lib.sync.adapters import AdapterUnavailable, LoadedAdapter, load_adapter, source_handler, target_handler
from yaffo.lib.sync.convert import UnsupportedFormat, needs_conversion
from yaffo.lib.sync.files import file_sha1
from yaffo.lib.sync.folder_target import FolderTarget, LAYOUT_PER_TARGET
from yaffo.lib.sync.handlers import ERROR_AUTH, ERROR_NOT_FOUND, HookContext
from yaffo.lib.sync.peer_client import Transport
from yaffo.lib.sync.schemas import (
    PASS_INCREMENTAL, PAUSE_OPTION_MISSING, PAUSE_SELECTION_MISSING, SyncColumn, SyncSchemaError,
)
from yaffo.lib.sync.selection import SelectionMissing, resolve_selection
from yaffo.lib.sync.starlark_adapter import HookFailed
from yaffo.lib.sync.target_layout import one_drive_targets
from yaffo.lib.sync.target_run import PERMANENT_ITEM_ERRORS, item_key

PREVIEW_PAGE_SIZE = 10
PREVIEW_PAGE_SIZES = (10, 25, 50)
CONVERSION_CHECK_LIMIT = 500
HASH_CHECK_LIMIT = 50
# How long a source Test keeps listing pages. The request runs on the web server's
# small thread pool, so a large cloud library is counted partly ("more").
SOURCE_LIST_BUDGET_SECONDS = 5.0

RECORD_NEW = "new"
RECORD_IMPORTED = "imported"
RECORD_IN_LIBRARY = "in_library"
RECORD_CHANGED = "changed"
RECORD_DELETED = "deleted_at_source"

PROBLEM_SERVICE_ERROR = "service_error"
PROBLEM_SIGN_IN = "needs_sign_in"


@dataclass(frozen=True)
class RecordPreview:
    filename: str
    size: int | None
    state: str
    media_item_id: int | None = None


@dataclass(frozen=True)
class SamplePreview:
    filename: str
    media_item_id: int | None
    destination: str | None = None


@dataclass
class SyncTestResult:
    role: str
    problem: str | None = None
    would_add: int = 0
    would_remove: int = 0
    unchanged: int = 0
    convert: int = 0
    unsupported: int = 0
    add_samples: list[SamplePreview] = field(default_factory=list)
    remove_samples: list[SamplePreview] = field(default_factory=list)
    records: list[RecordPreview] = field(default_factory=list)
    more: bool = False
    detail: str | None = None
    current_page: int = 0
    page_size: int = PREVIEW_PAGE_SIZE
    total_items: int = 0
    state_counts: dict[str, int] = field(default_factory=dict)
    # Sources: how many files the source says it has, when it reports a total.
    source_total: int | None = None


def _target(session: Session, automation: Automation, column: SyncColumn, adapter: LoadedAdapter,
            page: int, page_size: int) -> SyncTestResult:
    handler = target_handler(adapter)
    options = column.config.options
    result = SyncTestResult(role=column.config.role)
    result.problem = handler.destination_problem(options)
    caps = handler.capabilities(options)
    try:
        desired = resolve_selection(session, column.config.selection, automation.name,
                                    automation.published_code)
        if adapter.provider == "onedrive" and adapter.role != SYNC_ROLE_SOURCE:
            desired = one_drive_targets(session, desired, column.config.selection,
                                        options.get("layout", LAYOUT_PER_TARGET))
    except SelectionMissing:
        result.problem = PAUSE_SELECTION_MISSING
        return result
    except ValueError as e:
        result.problem, result.detail = PAUSE_SELECTION_MISSING, str(e)
        return result
    rows = {row.item_key: row for row in sync_repository.rows(session, automation.id)}
    wanted = {item_key(d.media_item_id, d.target, caps): d for d in desired}
    to_add = []
    for key, d in wanted.items():
        row = rows.get(key)
        if row is None or row.status not in (SYNC_ITEM_SENT, SYNC_ITEM_REMOVED_REMOTELY, SYNC_ITEM_CANT_REMOVE,
                                             SYNC_ITEM_REMOVING):
            if row is not None and row.status == SYNC_ITEM_FAILED and row.error_code in PERMANENT_ITEM_ERRORS:
                continue
            to_add.append(d)
        elif row.status == SYNC_ITEM_SENT:
            result.unchanged += 1
    to_remove = [row for row in rows.values() if row.status == SYNC_ITEM_REMOVING
                 or (row.status in (SYNC_ITEM_SENT, SYNC_ITEM_PENDING) and row.item_key not in wanted
                     and row.remote_id is not None)]
    result.would_add, result.would_remove = len(to_add), len(to_remove)
    result.total_items = result.would_add + result.would_remove
    result.current_page = min(page, max(0, (result.total_items - 1) // page_size))
    result.page_size = page_size
    start = result.current_page * page_size
    end = start + page_size
    page_additions = to_add[start:min(end, len(to_add))]
    page_removals = to_remove[max(0, start - len(to_add)):max(0, end - len(to_add))]
    media_ids = {d.media_item_id for d in to_add[:CONVERSION_CHECK_LIMIT]}
    media_ids.update(d.media_item_id for d in page_additions)
    media_ids.update(row.media_item_id for row in page_removals if row.media_item_id is not None)
    media = {m.id: m for m in session.query(MediaItem).filter(MediaItem.id.in_(media_ids)).all()}
    for d in to_add[:CONVERSION_CHECK_LIMIT]:
        item = media.get(d.media_item_id)
        if item is None:
            continue
        try:
            if Path(item.full_file_path).is_file() and needs_conversion(Path(item.full_file_path), caps.accepts):
                result.convert += 1
        except UnsupportedFormat:
            result.unsupported += 1
    def planned_destination(d) -> str | None:
        if adapter.provider == "onedrive" and isinstance(options.get("folder"), dict):
            suffix = " › ".join(d.target.split("/")) if d.target != "." else ""
            return f"OneDrive › {options['folder']['label']}" + (f" › {suffix}" if suffix else "")
        if not isinstance(handler, FolderTarget):
            return None
        item = media[d.media_item_id]
        source = Path(item.full_file_path)
        filename = source.name
        try:
            if source.is_file() and needs_conversion(source, caps.accepts):
                filename = f"{source.stem}.jpg"
        except UnsupportedFormat:
            pass
        planned = handler.planned_relative_path(
            {"target": d.target, "filename": filename,
             "taken_at": {"local": item.date_taken} if item.date_taken else {}},
            options.get("layout", LAYOUT_PER_TARGET))
        return str(Path(options["folder"]).joinpath(*planned.parts))

    result.add_samples = [SamplePreview(Path(media[d.media_item_id].full_file_path).name, d.media_item_id,
                                        planned_destination(d))
                          for d in page_additions if d.media_item_id in media]
    def removal_destination(row) -> str | None:
        if adapter.provider == "onedrive":
            return f"OneDrive › {row.target}"
        if isinstance(handler, FolderTarget) and row.remote_id:
            return str(Path((row.details or {}).get("folder") or options["folder"]) / row.remote_id)
        return None

    result.remove_samples = [SamplePreview(
        Path(media[row.media_item_id].full_file_path).name if row.media_item_id in media
        else row.remote_id or row.item_key,
        row.media_item_id if row.media_item_id in media else None,
        removal_destination(row),
    ) for row in page_removals]
    return result


def _classify(session: Session, automation: Automation, records: list[dict],
              hash_budget: int) -> list[RecordPreview]:
    """What a run would do with each record. Local files are hashed only while
    `hash_budget` lasts, since hashing reads the whole file."""
    known = sync_repository.rows_by_key(session, automation.id, [r["source_id"] for r in records])
    known_ids = {row.media_item_id for row in known.values() if row.media_item_id is not None}
    local_ids = {item_id for (item_id,) in session.query(MediaItem.id).filter(MediaItem.id.in_(known_ids))}
    previews = []
    for index, record in enumerate(records):
        row = known.get(record["source_id"])
        media_item_id = row.media_item_id if row is not None and row.media_item_id in local_ids else None
        if record.get("deleted"):
            state = RECORD_DELETED
        elif row is not None and row.status != SYNC_ITEM_FAILED:
            state = (RECORD_IMPORTED if row.fingerprint == record.get("updated_at")
                     or row.status == SYNC_ITEM_DELETED_AT_SOURCE else RECORD_CHANGED)
        else:
            state = RECORD_NEW
            digest = record.get("hash") or {}
            sha1 = digest.get("value") if digest.get("algo") == "sha1" else None
            if sha1 is None and index < hash_budget and record.get("local_path"):
                try:
                    sha1 = file_sha1(Path(record["local_path"]))
                except OSError:
                    sha1 = None
            if sha1:
                match = session.query(MediaItem.id).filter(MediaItem.sha1 == sha1).first()
                if match:
                    state = RECORD_IN_LIBRARY
                    media_item_id = match.id
        previews.append(RecordPreview(filename=record.get("filename") or record["source_id"],
                                      size=None if record.get("deleted") else record.get("size"),
                                      state=state, media_item_id=media_item_id))
    return previews


def _source(session: Session, store: SecretStore, transport: Transport, automation: Automation, column: SyncColumn, adapter: LoadedAdapter,
            page_number: int, page_size: int) -> SyncTestResult:
    """Every page the source lists within SOURCE_LIST_BUDGET_SECONDS, live. A web
    source reads through the sync's account with read grants only; nothing is
    downloaded."""
    handler = source_handler(adapter)
    handler.connect(transport)
    options = column.config.options
    result = SyncTestResult(role=column.config.role)
    result.problem = handler.source_problem(options)
    if result.problem:
        return result
    cursor = column.runtime.cursor("list")
    client = access.attach(session, store, adapter, column.config, read_only=True, vouched=column.runtime.followups)
    ctx = HookContext(options=options, state={**column.runtime.state, "checkpoint": cursor.checkpoint},
                      run_id=None, pass_kind=PASS_INCREMENTAL, preview=True, automation_id=automation.id,
                      filters=column.config.source_filters)
    started = time.monotonic()
    next_cursor = None
    while True:
        try:
            page = handler.list_page(next_cursor, ctx)
        except HookFailed as e:
            result.problem, result.detail = PROBLEM_SERVICE_ERROR, str(e)
            return result
        error = page.get("error")
        if (client is not None and client.auth_failed) or (error and error.get("code") == ERROR_AUTH):
            result.problem = PROBLEM_SIGN_IN
            return result
        if error:
            result.problem = PAUSE_OPTION_MISSING if error.get("code") == ERROR_NOT_FOUND else PROBLEM_SERVICE_ERROR
            result.detail = error.get("message") or error.get("code")
            return result
        records = [r for r in page.get("records") or [] if isinstance(r, dict) and r.get("source_id")]
        result.records.extend(_classify(session, automation, records,
                                        max(0, HASH_CHECK_LIMIT - len(result.records))))
        total = (page.get("progress") or {}).get("total")
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            result.source_total = total
        next_cursor = page.get("next_cursor")
        if next_cursor is None or time.monotonic() - started >= SOURCE_LIST_BUDGET_SECONDS:
            break
    for record in result.records:
        result.state_counts[record.state] = result.state_counts.get(record.state, 0) + 1
    result.would_add = result.state_counts.get(RECORD_NEW, 0)
    result.more = next_cursor is not None
    result.total_items = len(result.records)
    result.current_page = min(page_number, max(0, (result.total_items - 1) // page_size))
    result.page_size = page_size
    start = result.current_page * page_size
    result.records = result.records[start:start + page_size]
    return result


def preview_sync(session: Session, store: SecretStore, transport: Transport, automation: Automation, page: int = 0,
                 page_size: int = PREVIEW_PAGE_SIZE) -> SyncTestResult:
    page = max(0, page)
    if page_size not in PREVIEW_PAGE_SIZES:
        page_size = PREVIEW_PAGE_SIZE
    try:
        column = sync_repository.load_sync(automation)
        adapter = load_adapter(session, column.config.adapter_id)
    except (SyncSchemaError, AdapterUnavailable):
        return SyncTestResult(role="", problem="invalid_config")
    missing = setup.missing_setup(session, automation)
    if "account" in missing:
        return SyncTestResult(role=column.config.role, problem=PROBLEM_SIGN_IN)
    if any(code.startswith("option:") for code in missing):
        return SyncTestResult(role=column.config.role, problem="setup_incomplete")
    if column.config.role == SYNC_ROLE_SOURCE:
        return _source(session, store, transport, automation, column, adapter, page, page_size)
    if column.config.selection is None:
        return SyncTestResult(role=column.config.role, problem="setup_incomplete")
    return _target(session, automation, column, adapter, page, page_size)

import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, flash, redirect, render_template, request, url_for
from flask_babel import format_date as babel_format_date
from flask_babel import gettext
from sqlalchemy import func, select
from sqlalchemy.orm import Query, selectinload

from yaffo.lib.db import db
from yaffo.lib.db.models import (
    ApplicationSettings,
    Face,
    MediaItem,
    MediaLabel,
)
from yaffo.lib.db.repositories.media_dir_repository import get_media_dirs
from yaffo.lib.db.repositories.media_filter_repository import apply_media_filters
from yaffo.lib.db.repositories import media_embedding_repository, settings_repository
from yaffo.lib.filters.layout import FILTER_LAYOUT, default_keys, merge_layout
from yaffo.lib.filters.media_filter_params import LIBRARY_DENSITIES, LIBRARY_VIEWS
from yaffo.web.routes.filter_panel import build_filters_context, to_media_filters, to_query_params
from yaffo.web.helpers.context import context
from yaffo.web.helpers.filter_chips import filter_chips
from yaffo.web.helpers.media_display import display_ratio
from yaffo.lib.indexing.media_sizes import has_photos_without_size
from yaffo.lib.logging_config import get_logger
from yaffo.lib.media.photo_dates import parse_date_taken
from yaffo.lib.model_errors import ModelUnavailable
from yaffo.lib.search.tokenizer import clean_phrase
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import FILL_MEDIA_SIZES
from yaffo.web.services import web_services

logger = get_logger(__name__)

LIBRARY_VIEW_SETTING = "library_view"
LIBRARY_DENSITY_SETTING = "library_density"


def _resolve_preference(session, param: str, setting_name: str, options: tuple[str, ...]) -> str:
    """The URL's choice (saved as the new preference when it changes) or the saved
    preference, defaulting to the first option. The preference lives in
    ApplicationSettings like the theme and distance-unit choices."""
    setting = session.query(ApplicationSettings).filter_by(name=setting_name).first()
    saved = setting.value if setting and setting.value in options else options[0]
    requested = request.args.get(param)
    if requested not in options:
        return saved
    if requested != saved:
        if setting is None:
            session.add(ApplicationSettings(name=setting_name, type="string", value=requested))
        else:
            setting.value = requested
        session.commit()
    return requested



# "No item precedes this batch" — distinct from None, which means the preceding
# item is undated (the undated tail spans batches too and must merge like a day).
_NO_PREVIOUS_ITEM = object()


def _timeline_groups(media_items: list, previous_day=_NO_PREVIOUS_ITEM) -> list[dict]:
    """The batch's items bucketed by calendar day, in the batch's (date desc) order.
    Each group carries pre-formatted, locale-aware labels; a group opens a new
    month when the month changes, which the template renders as a heavier divider.
    Undated items collect in one trailing group.

    `previous_day` is the day of the item just before this batch (infinite-scroll
    fragments continue mid-library; None = that item is undated): it seeds the
    month-divider logic, and a first group continuing that same day — or
    continuing the undated tail — is marked `continuation` so the template
    suppresses its header and the client merges it into the section above."""
    groups: list[dict] = []
    for media_item in media_items:
        taken = parse_date_taken(media_item.date_taken)
        day = taken.date() if taken else None
        if groups and groups[-1]["date"] == day:
            groups[-1]["media_items"].append(media_item)
            continue
        if groups:
            previous = groups[-1]["date"]
        else:
            previous = None if previous_day is _NO_PREVIOUS_ITEM else previous_day
        same_month = (day is not None and previous is not None
                      and (day.year, day.month) == (previous.year, previous.month))
        groups.append({
            "date": day,
            "day_label": babel_format_date(day, format="full") if day else gettext("Unknown date"),
            "month_label": babel_format_date(day, "MMMM y") if day else None,
            "month_start": not same_month,
            "continuation": not groups and previous_day is not _NO_PREVIOUS_ITEM and day == previous_day,
            "media_items": [media_item],
        })
    return groups


# Cap on rendered year labels so a century-spanning library still reads.
MAX_SCRUBBER_YEAR_LABELS = 20
# An empty stretch longer than this many months is drawn as a short break rather
# than to scale: one far-off date (a camera clock set to year 5000, a batch of
# 1950s scans) would otherwise squeeze every real month into a sliver of the rail.
GAP_COLLAPSE_MONTHS = 24
# ...and each break takes this many months' worth of rail.
COLLAPSED_GAP_MONTHS = 3


def _timeline_index(
    narrow: Callable[[Query], Query], page_size: int, base_params: dict,
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """The scrubber's data, built from per-month counts of the whole *filtered*
    library, which `narrow` cuts a query down to (newest first). The rail axis is TIME (calendar months, newest at the
    top), so year labels space evenly instead of bunching in sparse years; each
    month's count renders as a horizontal density bar at its band. An empty
    stretch longer than GAP_COLLAPSE_MONTHS is collapsed to a short break, so the
    axis is only to scale between breaks: every month therefore carries its own
    rail position (top/height, in %), which the drag JS reads rather than
    recomputing a linear axis. Every month also carries its item offset —
    offset // page_size is the page where it starts, because the gallery orders
    by date desc. Returns (month index for the drag JS, density bars, per-year
    marks for the labels and no-JS fallback links, collapsed breaks).
    Undated items are absent: they sort after every dated one."""
    # Group on the "YYYY-MM" prefix of date_taken — the SAME value the gallery
    # orders by — never the year/month columns. Any disagreement between the two
    # (rows with a year but no date_taken sort into the undated tail, not their
    # year slot) would drift every older month's offset and land jumps on the
    # wrong page.
    month_prefix = func.substr(MediaItem.date_taken, 1, 7)
    raw_rows = (
        narrow(db.session.query(month_prefix, func.count(MediaItem.id)))
        .filter(MediaItem.date_taken.isnot(None))
        .group_by(month_prefix)
        .order_by(month_prefix.desc())
        .all()
    )
    rows = [
        (int(prefix[:4]), int(prefix[5:7]), count)
        for prefix, count in raw_rows
        if prefix and len(prefix) >= 7 and prefix[:4].isdigit() and prefix[5:7].isdigit()
    ]
    if not rows:
        return [], [], [], []

    def month_key(year: int, month: int) -> int:
        return year * 12 + month

    # Lay the months out in rail units (one unit per calendar month), newest at 0.
    # Empty months between two photo months keep their space unless the run is
    # long enough to collapse into a break.
    keys = [month_key(year, month) for year, month, _count in rows]
    slot_tops: list[float] = []
    break_units: list[tuple[float, float]] = []
    cursor = 0.0
    for index, key in enumerate(keys):
        if index:
            empty = keys[index - 1] - key - 1
            if empty > GAP_COLLAPSE_MONTHS:
                break_units.append((cursor, COLLAPSED_GAP_MONTHS))
                cursor += COLLAPSED_GAP_MONTHS
            else:
                cursor += empty
        slot_tops.append(cursor)
        cursor += 1
    total_units = cursor

    def percent(units: float) -> float:
        return units / total_units * 100

    def units_for_key(key: int) -> float | None:
        """The rail position of the top of any calendar month, or None when it
        falls inside a collapsed break (the break has no months to point at)."""
        if key >= keys[0]:
            return 0.0
        if key < keys[-1]:
            return total_units
        for index in range(len(keys)):
            if keys[index] == key:
                return slot_tops[index]
            if keys[index] > key > keys[index + 1]:
                newer_bottom = slot_tops[index] + 1
                if slot_tops[index + 1] - newer_bottom != keys[index] - keys[index + 1] - 1:
                    return None
                return newer_bottom + (keys[index] - 1 - key)
        return total_units

    max_count = max(count for _y, _m, count in rows)
    height = round(percent(1), 3)
    months: list[dict] = []
    bars: list[dict] = []
    offset = 0
    for (year, month, count), top_units in zip(rows, slot_tops):
        top = round(percent(top_units), 3)
        months.append({"year": year, "month": month, "count": count, "offset": offset,
                       "top": top, "height": height})
        bars.append({
            "top": top,
            "height": height,
            # Never thinner than 15%: a one-photo month must still leave a visible tick.
            "width": round(15 + 85 * count / max_count),
        })
        offset += count

    breaks = [
        {"top": round(percent(start), 3), "height": round(percent(size), 3)}
        for start, size in break_units
    ]

    # One mark per year that has photos (a year with none is either empty rail or
    # inside a break, and a chip for it would jump somewhere else), at the top of
    # that year's span; the link lands on the page of the year's newest photo.
    years = list(dict.fromkeys(year for year, _month, _count in rows))
    step = -(-len(years) // MAX_SCRUBBER_YEAR_LABELS)  # ceil division
    year_marks: list[dict] = []
    for year in years[::step]:
        top_key = min(keys[0], month_key(year, 12))
        index, entry = next(
            (i, m) for i, m in enumerate(months) if month_key(m["year"], m["month"]) <= top_key)
        top_units = units_for_key(top_key)
        if top_units is None:  # December sits in the break above: start at the photos
            top_units = slot_tops[index]
        # page-size rides along: the page number below is computed with THIS
        # request's page size, so a link that omits it lands on a page the
        # server paginates differently and the #month anchor points at nothing.
        # (The drag path never hit this — its JS builds the URL from the current
        # location, which already carries the size.)
        params = {**base_params, "view": "timeline", "page-size": page_size,
                  "page": entry["offset"] // page_size + 1}
        # The month's first photo lands mid-page; the #month anchor scrolls to it.
        anchor = f"month-{entry['year']:04d}-{entry['month']:02d}"
        year_marks.append({
            "year": year,
            "percent": round(percent(top_units), 2),
            "url": f"{url_for('index')}?{urlencode(params, doseq=True)}#{anchor}",
        })
    return months, bars, year_marks, breaks


def _search(text: str) -> list[int] | None:
    """Ids of what `text` describes, best first, or None when searching isn't possible."""
    try:
        return web_services().search.matches(db.session, text)
    except ModelUnavailable:
        logger.warning("could not search the library", exc_info=True)
        flash(gettext("Searching by description isn't available yet. Yaffo may still be downloading what it needs."),
              "warning")
        return None


def _same_as_label(filters: dict, search_text: str) -> str | None:
    """The gallery's address with only the label when the search says the same as a label in
    the filter, by its name or what it looks for. Otherwise None. Both together would show
    nearly the label's own photos under two chips that read alike."""
    phrase = clean_phrase(search_text)
    label = next((label for label in filters["labels"] if label.id in filters["selected_label_ids"]
                  and phrase in (clean_phrase(label.name), clean_phrase(label.phrase))), None)
    if label is None:
        return None
    params = {name: values for name, values in request.args.to_dict(flat=False).items() if name not in ("q", "page")}
    if filters["selected_labels_match_type"] == "any":  # a search within "this or that" label is only this one
        params["labels"] = [str(label.id)]
    return f"{url_for('index')}?{urlencode(params, doseq=True)}"


def _label_action(filters: dict, search_text: str, found: bool, back: str) -> dict | None:
    """The one label button that makes sense: save this search as a label, or edit the label
    that already looks for it, or the only label in the filter."""
    if search_text:
        phrase = clean_phrase(search_text)
        label = next((label for label in filters["labels"] if clean_phrase(label.phrase) == phrase), None)
        if label is None:
            return {"text": gettext("Save as label"),
                    "url": url_for("labels_new", phrase=search_text, back=back)} if found else None
        label_id = label.id
    elif len(filters["selected_label_ids"]) == 1:
        [label_id] = filters["selected_label_ids"]
        if all(label.id != label_id for label in filters["labels"]):
            return None
    else:
        return None
    return {"text": gettext("Edit label"), "url": url_for("labels_edit", label_id=label_id, back=back)}


@context("yaffo-gallery")
def init_home_routes(app: Flask):
    @app.route("/", methods=["GET"])
    def index():
        # First: saving a changed view commits, and a commit expires everything the
        # session has loaded. After the page's items, each would be re-fetched one by
        # one as the template touched it.
        view = _resolve_preference(db.session, "view", LIBRARY_VIEW_SETTING, LIBRARY_VIEWS)
        density = _resolve_preference(db.session, "density", LIBRARY_DENSITY_SETTING, LIBRARY_DENSITIES)
        # Compact shows photos of unknown size as squares, so find the sizes when it is
        # chosen. File sync does the same, but only for people who turned it on.
        if (request.args.get("density") == "compact" and not web_services().run_mode.demo
                and has_photos_without_size(db.session)):
            task_queue.enqueue(FILL_MEDIA_SIZES)
        # Parse filter parameters + build the sidebar's option lists (shared with
        # the locations page, which filters client-side from the same panel).
        filters = build_filters_context(db.session, request.args)
        page = request.args.get("page", default=1, type=int)
        page_size = request.args.get("page-size", type=int)
        search_text = (request.args.get("q") or "").strip()
        if search_text and (label_url := _same_as_label(filters, search_text)):
            return redirect(label_url)
        matches = _search(search_text) if search_text else None
        if matches is None:
            search_text = ""
        # As one JSON parameter: a search can match more photos than SQLite allows variables.
        matched = func.json_each(json.dumps(matches or [])).table_valued("key", "value", name="matched")

        def narrow(query: Query) -> Query:
            query = apply_media_filters(db.session, query, to_media_filters(filters))
            return query if matches is None else query.filter(MediaItem.id.in_(select(matched.c.value)))

        filter_page_size = page_size if page_size else 25
        # Eager-load with IN queries, not JOINs: joining faces -> people goes through
        # people_face as a nested join SQLite can't index, so it copies the whole table
        # on every query; joined collections also multiply rows (faces x labels).
        query = (
            db.session.query(MediaItem)
            .options(selectinload(MediaItem.faces).selectinload(Face.people))
            .options(selectinload(MediaItem.labels).selectinload(MediaLabel.label))
        )

        # Apply filters (semantics shared with the p2p sharing handler —
        # see media_filter_repository, and with the album add screen via
        # to_media_filters).
        query = narrow(query)
        if matches is not None and view == "grid":  # best match first
            query = query.join(matched, matched.c.value == MediaItem.id).order_by(matched.c.key)
        else:
            query = query.order_by(MediaItem.date_taken.desc())

        # Get total count of filtered results
        media_count = query.count()

        # Apply pagination
        offset = (page - 1) * filter_page_size
        media_items = query.limit(filter_page_size).offset(offset).all()


        # Get unique people from photos (for display in cards)
        for media_item in media_items:
            # Unique people across all the photo's faces, by name. Sorted, not just
            # de-duplicated: set iteration order follows id() hashing, so an unsorted
            # list reshuffles the name chips on every reload. Matches how the detail
            # view orders the same people.
            media_item.people = sorted(
                {
                    person
                    for face in media_item.faces
                    for person in face.people
                },
                key=lambda person: person.name,
            )
            # Split the stored path into name + folder for the hover details
            file_path = Path(media_item.full_file_path) if media_item.full_file_path else None
            media_item.file_name = file_path.name if file_path else ""
            media_item.folder = str(file_path.parent) if file_path else ""
            media_item.display_ratio = display_ratio(media_item.width, media_item.height)

        filters["page_sizes"] = [10, 25, 50, 100, 250]
        filters["page_size"] = filter_page_size

        filter_params = {"q": search_text, **to_query_params(filters)}
        base_params = {k: v for k, v in filter_params.items() if v not in (None, "", [])}
        timeline_groups: list[dict] = []
        timeline_index: list[dict] = []
        timeline_bars: list[dict] = []
        timeline_year_marks: list[dict] = []
        timeline_breaks: list[dict] = []
        next_fragment_url = None
        if view == "timeline":
            filter_params = {**filter_params, "view": "timeline"}
            # Only a FRAGMENT continues mid-library: the item just before the
            # batch seeds day/month continuity so a day split across batches
            # doesn't repeat its header. A full render at page > 1 (a scrubber
            # jump) starts fresh — the landing needs its day header and divider.
            is_fragment = request.args.get("fragment") == "sections"
            previous_day = _NO_PREVIOUS_ITEM
            if is_fragment and offset > 0:
                previous_item = query.limit(1).offset(offset - 1).first()
                if previous_item:
                    taken = parse_date_taken(previous_item.date_taken)
                    previous_day = taken.date() if taken else None
            timeline_groups = _timeline_groups(media_items, previous_day)
            if page * filter_page_size < media_count:
                # The infinite-scroll sentinel's target: same filters, next batch.
                params = {**base_params, "view": "timeline", "page-size": filter_page_size,
                          "page": page + 1, "fragment": "sections"}
                next_fragment_url = f"{url_for('index')}?{urlencode(params, doseq=True)}"
            if is_fragment:
                return render_template(
                    "_timeline_sections.html",
                    timeline_groups=timeline_groups,
                    next_fragment_url=next_fragment_url,
                )
            timeline_index, timeline_bars, timeline_year_marks, timeline_breaks = _timeline_index(
                narrow, filter_page_size, base_params)
        # The header toggle: same filters, page 1, other view.
        view_urls = {
            option: f"{url_for('index')}?{urlencode({**base_params, 'view': option}, doseq=True)}"
            for option in LIBRARY_VIEWS
        }
        # The density toggle: same filters, view and page, other density.
        density_params = {**base_params, "view": view, "page-size": filter_page_size, "page": page}
        density_urls = {
            option: f"{url_for('index')}?{urlencode({**density_params, 'density': option}, doseq=True)}"
            for option in LIBRARY_DENSITIES
        }

        chips = filter_chips(filters, base_params, url_for("index"))
        # Picking a suggested label turns on its filter in place of the typed text.
        without_search = {key: value for key, value in base_params.items() if key != "q"}
        label_urls = {
            label.id: f"{url_for('index')}?{urlencode({**without_search, 'labels': ids}, doseq=True)}"
            for label in filters["labels"] if filters["label_counts"].get(label.id)
            for ids in [sorted({*filters["selected_label_ids"], label.id})]
        }

        # Surface unavailable media folders (an unplugged external drive makes
        # every photo under it 404) so the gallery explains itself instead of
        # silently showing broken images.
        missing_media_dirs = [str(d) for d in get_media_dirs(db.session) if not d.exists()]
        if missing_media_dirs:
            flash(gettext(
                "Media folders are not available: %(directories)s. "
                "If they are on an external drive, make sure the drive is connected.",
                directories=", ".join(missing_media_dirs),
            ), "warning")

        pagination = {
            "current_page": page,
            "total_items": media_count,
            "page_size": filter_page_size,
            "page_sizes": [10, 25, 50, 100, 250],
        }

        return render_template(
            "index.html",
            media_items=media_items,
            filters=filters,
            filter_params=filter_params,
            view=view,
            view_urls=view_urls,
            density=density,
            density_urls=density_urls,
            timeline_groups=timeline_groups,
            timeline_index=timeline_index,
            timeline_bars=timeline_bars,
            timeline_year_marks=timeline_year_marks,
            timeline_breaks=timeline_breaks,
            next_fragment_url=next_fragment_url,
            media_count=media_count,
            can_search=web_services().search.is_installed(),
            search_text=search_text,
            # Whether other filters are why a search shows nothing.
            matches_elsewhere=bool(matches) and not media_count,
            missing_from_search=media_embedding_repository.count_missing(db.session) if search_text else 0,
            chips=chips,
            label_urls=label_urls,
            label_action=_label_action(
                filters, search_text, bool(matches), f"{url_for('index')}?{urlencode(base_params, doseq=True)}"),
            pagination=pagination,
            filter_layout=merge_layout(settings_repository.get(db.session, FILTER_LAYOUT)),
            filter_default_keys=default_keys(),
        )

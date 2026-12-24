"""Sidebar filter layout: which filters appear in the panel and in what order.
One layout shared by every page that renders the configurable panel (home
gallery, locations map, albums add, remote gallery), persisted in
ApplicationSettings (name=filter_layout) as a JSON list of {key, visible}.

FILTERS is the source of truth for the available filter *controls* (key -> label +
template + the parameters it sets, which are declared in
filters/media_filter_params.py; every parameter belongs to exactly one control).
The saved layout is *merged* onto it on read: known keys keep their saved order and
visibility, unknown saved keys are dropped, and any registry filter missing from the
saved layout is appended (visible) — so adding a filter here makes it show up without
a migration, and removing one drops it cleanly.
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from werkzeug.datastructures import MultiDict

from yaffo.lib.db.repositories.settings_repository import Setting
from yaffo.lib.filters.media_filter_params import applied_keys, parse_filter_params


@dataclass(frozen=True)
class FilterDef:
    """A configurable filter control: its stable key, sidebar label, include
    template, and the filter parameters (media_filter_params keys) it sets."""
    key: str
    label: str
    template: str
    params: tuple[str, ...]


# Registry + default order (matches the historical sidebar order).
FILTERS: list[FilterDef] = [
    FilterDef("year", "Year", "filters/_year.html", ("year",)),
    FilterDef("month", "Month", "filters/_month.html", ("month",)),
    FilterDef("path", "File", "filters/_path.html", ("path",)),
    FilterDef("people", "People", "filters/_people.html", ("person_ids", "person_match_type")),
    FilterDef("gender", "Gender", "filters/_gender.html", ("gender",)),
    FilterDef("labels", "Label", "filters/_labels.html", ("label_ids", "labels_match_type")),
    FilterDef("tags", "Tags", "filters/_tags.html", ("tag_name", "tag_value")),
    FilterDef("locations", "Locations", "filters/_locations.html", (
        "location_names", "location_match_type", "unnamed",
        "proximity_lat", "proximity_lon", "proximity_distance", "proximity_location",
    )),
    FilterDef("device", "Device", "filters/_device.html", ("device",)),
    FilterDef("favorite", "Favorites", "filters/_favorite.html", ("favorite",)),
    FilterDef("media_type", "Media Type", "filters/_media_type.html", ("media_type",)),
    FilterDef("shape", "Shape", "filters/_shape.html", ("shape",)),
]
_BY_KEY = {f.key: f for f in FILTERS}


@dataclass(frozen=True)
class FilterLayoutItem:
    """One row of the resolved layout the sidebar/modal render from."""
    key: str
    label: str
    template: str
    visible: bool


def applied_count(args: MultiDict) -> int:
    """How many filters the URL narrows by: the count on the narrow-screen
    Filters button of the gallery-panel pages. A control counts once however many
    of its parameters or values are set (two people, a place plus radius); a
    URL-only parameter with no control (exact media ids) counts as one more."""
    applied = applied_keys(parse_filter_params(args))
    owned = {key for control in FILTERS for key in control.params}
    return sum(1 for control in FILTERS if applied.intersection(control.params)) + len(applied - owned)


def control_params() -> dict[str, list[str]]:
    """Each control's parameter keys, so a page that filters in the browser can
    keep the Filters count the way applied_count computes it."""
    return {control.key: list(control.params) for control in FILTERS}


def default_keys() -> list[str]:
    """The registry order — what 'Reset to defaults' restores (all visible)."""
    return [f.key for f in FILTERS]


def _parse_layout(text: str) -> list[dict]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("the filter layout must be a list")
    return data


# The saved [{key, visible}], in display order. Read it through merge_layout, and save
# only what clean_layout returns.
FILTER_LAYOUT: Setting[Sequence[dict]] = Setting(
    "filter_layout", "json", default=(), parse=_parse_layout, serialize=json.dumps,
)


def merge_layout(saved: Sequence[dict]) -> list[FilterLayoutItem]:
    """The resolved layout: saved order/visibility for known keys, then any registry
    filter not in `saved` appended (visible)."""
    items = [
        FilterLayoutItem(f.key, f.label, f.template, entry["visible"])
        for entry in clean_layout(saved)
        for f in [_BY_KEY[entry["key"]]]
    ]
    listed = {item.key for item in items}
    return items + [FilterLayoutItem(f.key, f.label, f.template, True) for f in FILTERS if f.key not in listed]


def clean_layout(items: Sequence[dict]) -> list[dict]:
    """`items` as [{key, visible}], keeping only known keys, the first time each
    appears. List order is display order."""
    cleaned: dict[str, dict] = {}
    for entry in items:
        key = entry.get("key") if isinstance(entry, dict) else None
        if key in _BY_KEY and key not in cleaned:
            cleaned[key] = {"key": key, "visible": bool(entry.get("visible", True))}
    return list(cleaned.values())

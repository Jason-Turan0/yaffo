"""The active filters as chips above the gallery, each with a link that removes it."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from flask_babel import format_decimal, get_locale, gettext, ngettext

from yaffo.lib.common import MEDIA_TYPE_VIDEO, SHAPE_LANDSCAPE, SHAPE_PORTRAIT


@dataclass(frozen=True)
class FilterChip:
    text: str
    remove_url: str
    # The word between this chip and the one before it: two people are "Ana or Ben".
    joiner: str | None = None


def filter_chips(filters: Mapping[str, Any], params: Mapping[str, Any], base_url: str) -> list[FilterChip]:
    """A chip per active filter in `params`, the page's querystring parameters without empty
    ones. The search comes first, in quotes, so it can't be taken for a label of that name.
    `filters` is the filter panel's context, which has the names behind the ids."""
    chips: list[FilterChip] = []

    def add(text: str, *names: str, joiner: str | None = None, **changed: Any) -> None:
        """`names` are the parameters to drop and `changed` those to set instead."""
        left = {key: value for key, value in params.items() if key not in names} | changed
        chips.append(FilterChip(text, f"{base_url}?{urlencode(left, doseq=True)}", joiner))

    def add_each(name: str, texts: Mapping[Any, str], match_type: str = "any") -> None:
        joiner = gettext("and") if match_type == "all" else gettext("or")
        values = params.get(name) or []
        for index, value in enumerate(values):
            rest = [other for other in values if other != value]
            add(texts.get(value, str(value)), *([] if rest else [name]), joiner=joiner if index else None,
                **({name: rest} if rest else {}))

    if params.get("q"):
        add(gettext("“%(text)s”", text=params["q"]), "q")
    if params.get("year"):
        add(str(params["year"]), "year")
    if params.get("month"):
        months = {month["value"]: month["name"] for month in filters["months"]}
        add(months[params["month"]], "month")
    if params.get("path"):
        add(gettext("File: %(text)s", text=params["path"]), "path")
    add_each("person", {person.id: person.name for person in filters["people"]},
             filters["selected_person_match_type"])
    if params.get("gender") is not None:
        add({option["value"]: option["name"] for option in filters["genders"]}[params["gender"]], "gender")
    add_each("labels", {label.id: label.name for label in filters["labels"]}, filters["selected_labels_match_type"])
    if params.get("tag-name"):
        value = params.get("tag-value")
        add(f"{params['tag-name']}: {value}" if value else params["tag-name"], "tag-name", "tag-value")
    add_each("location", {})
    if params.get("unnamed"):
        add(gettext("No location name"), "unnamed")
    near = ("proximity-lat", "proximity-lon", "proximity-distance", "proximity-location")
    if all(params.get(name) is not None for name in near[:3]):
        place = params.get(near[3]) or f"{params[near[0]]:.3f}, {params[near[1]]:.3f}"
        unit = filters["selected_distance_unit_label"]
        if get_locale().language != "de":  # German nouns keep their capital
            unit = unit.lower()
        add(gettext("Within %(distance)s %(unit)s of %(place)s", distance=format_decimal(params[near[2]]),
                    unit=unit, place=place), *near)
    if params.get("device"):
        add(params["device"], "device")
    if params.get("favorite"):
        add(gettext("Favorites Only"), "favorite")
    if params.get("media-type"):
        add(gettext("Videos Only") if params["media-type"] == MEDIA_TYPE_VIDEO else gettext("Photos Only"), "media-type")
    if params.get("shape"):
        shapes = {SHAPE_PORTRAIT: gettext("Portrait"), SHAPE_LANDSCAPE: gettext("Landscape")}
        add(shapes.get(params["shape"], gettext("Square")), "shape")
    if params.get("item"):
        count = len(params["item"])
        add(ngettext("%(num)d chosen item", "%(num)d chosen items", count), "item")
    return chips

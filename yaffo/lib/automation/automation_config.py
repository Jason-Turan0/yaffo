"""Declarative config schemas for system automations.

A system automation can expose runtime-tunable settings stored in
`Automation.config` (JSON). This module is the single source of truth for which
handler exposes which fields, read in two places that can't diverge: the
automations route (validation + the render context the Configure modal needs) and
the task that runs the automation (reading the live value). Custom automations
carry no config schema -- they encode their behaviour in their Starlark.

Add a tunable setting = add one `ConfigField` to the handler's list.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from flask_babel import lazy_gettext

from yaffo.lib.db.models import (
    Automation,
    AUTOMATION_HANDLER_FILE_SYNC,
    AUTOMATION_HANDLER_AUTO_ASSIGN_FACES,
    AUTO_ASSIGN_FACES_DEFAULT_THRESHOLD,
    AUTOMATION_HANDLER_EXPORT_PHOTO_TAG,
    AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME,
    AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS,
    GEOTAG_FROM_NEIGHBORS_DEFAULT_MINUTES,
    AUTOMATION_HANDLER_CLASSIFY_LABELS,
    CLASSIFY_LABELS_DEFAULT_THRESHOLD,
    CLASSIFY_LABELS_DEFAULT_MAX,
)


@dataclass(frozen=True)
class ConfigOption:
    value: str
    label: Any
    help: Optional[Any] = None


@dataclass(frozen=True)
class ConfigField:
    """A single runtime setting on a system automation, written to Automation.config.

    `type` drives both the input rendered in the Configure modal and the coercion
    applied on save: 'float'/'int' -> number input, 'slider' -> range input for a
    whole number (needs min and max), 'string' -> text input,
    'bool' -> checkbox, 'distance' -> numeric input plus mi/km unit selector.
    min/max/step apply to the numeric types only.

    `help` is always shown under the input. `helper` is shown when its icon beside the
    label is hovered, for text most people don't need. `preview` names what shows the
    effect of the value being chosen: a builder in yaffo/web/helpers/config_previews.py
    and a renderer of the same name in static/utilities/automations.js."""
    key: str
    label: Any
    type: str
    default: str | float | int | bool
    help: Optional[Any] = None
    helper: Optional[Any] = None
    preview: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    required: bool = True
    unit_key: str | None = None
    options: tuple[ConfigOption, ...] = ()


AUTOMATION_CONFIG: dict[str, list[ConfigField]] = {
    AUTOMATION_HANDLER_FILE_SYNC: [
        ConfigField(
            key="face_detection_threshold",
            label=lazy_gettext("Threshold"),
            help=lazy_gettext("Low finds more faces, Medium is balanced, and High keeps only more confident faces."),
            default="medium",
            type="select",
            options=(
                ConfigOption(
                    value="low",
                    label=lazy_gettext("Low"),
                    help=lazy_gettext("More sensitive; finds more weak, small, blurry, or side-angle faces, but may add false positives."),
                ),
                ConfigOption(
                    value="medium",
                    label=lazy_gettext("Medium"),
                    help=lazy_gettext("Balanced default for normal library indexing."),
                ),
                ConfigOption(
                    value="high",
                    label=lazy_gettext("High"),
                    help=lazy_gettext("Stricter; keeps fewer, more confident faces and may miss harder faces."),
                ),
            ),
        ),
        ConfigField(
            key="face_detection_size",
            label=lazy_gettext("Scan Speed"),
            help=lazy_gettext(
                "Fast scans quickest, Balanced keeps the default behavior, and Thorough is slower but better at finding small or distant faces."
            ),
            default="medium",
            type="select",
            options=(
                ConfigOption(
                    value="small",
                    label=lazy_gettext("Fast"),
                    help=lazy_gettext("Faster scans that may miss small or distant faces."),
                ),
                ConfigOption(
                    value="medium",
                    label=lazy_gettext("Balanced"),
                    help=lazy_gettext("Balanced default for detection quality and scan speed."),
                ),
                ConfigOption(
                    value="large",
                    label=lazy_gettext("Thorough"),
                    help=lazy_gettext("Slower scans with better detection for small or distant faces."),
                ),
            ),
        ),
    ],
    AUTOMATION_HANDLER_AUTO_ASSIGN_FACES: [
        ConfigField(
            key="threshold",
            label=lazy_gettext("Match threshold"),
            helper=lazy_gettext(
                "How alike a face must look to someone before Yaffo assigns it "
                "(0 = least similar, 100 = most similar). Higher is stricter: fewer "
                "assignments, and fewer mistakes."
            ),
            min=0,
            max=100,
            step=1,
            default=AUTO_ASSIGN_FACES_DEFAULT_THRESHOLD,
            type='slider',
            preview="face_match",
        ),
        ConfigField(
            key="assign_multiple_matches",
            label=lazy_gettext("Assign when multiple people match"),
            helper=lazy_gettext(
                "When on, a face that looks like more than one person is always "
                "assigned to the best match. When off, it's assigned only if one "
                "person is clearly the best match, and otherwise left for you."
            ),
            default=False,
            type='bool',
        ),
    ],
    AUTOMATION_HANDLER_EXPORT_PHOTO_TAG: [
        ConfigField(
            key="export_location_tag_enabled",
            label=lazy_gettext("Export Location Tags"),
            default=False,
            type='bool'
        ),
        ConfigField(
            key="export_people_tag_enabled",
            label=lazy_gettext("Export People Tags"),
            default=False,
            type='bool'
        ),
        ConfigField(
            key="export_labels_enabled",
            label=lazy_gettext("Export Labels"),
            help=lazy_gettext("Write the photo's classification labels into the file's keywords."),
            default=False,
            type='bool'
        ),
        ConfigField(
            key="export_custom_tags_enabled",
            label=lazy_gettext("Export Custom Tags"),
            help=lazy_gettext("Write the photo's manual tags (name, or name: value) into the file's keywords."),
            default=False,
            type='bool'
        ),
        ConfigField(
            key="export_favorite_enabled",
            label=lazy_gettext("Export Favorite"),
            help=lazy_gettext("Write a \"Favorite\" keyword into the file when the photo is marked a favorite."),
            default=False,
            type='bool'
        ),
    ],
    AUTOMATION_HANDLER_ASSIGN_LOCATION_NAME: [
        ConfigField(
            key="reuse_nearby_enabled",
            label=lazy_gettext("Reuse a nearby photo's name"),
            help=lazy_gettext(
                "Copy the location name of the closest already-named photo within "
                "the radius below. Free, offline, and keeps your own naming."
            ),
            default=True,
            type='bool',
        ),
        ConfigField(
            key="nearby_radius",
            label=lazy_gettext("Nearby radius"),
            help=lazy_gettext(
                "How close an already-named photo must be to copy its name. Larger "
                "values reuse names more aggressively and make fewer online lookups."
            ),
            max=100,
            default=10,
            type='distance',
            unit_key="nearby_radius_unit",
        ),
        ConfigField(
            key="reverse_geocode_enabled",
            label=lazy_gettext("Look up name online (OpenStreetMap)"),
            help=lazy_gettext(
                "When no nearby photo is named, reverse-geocode the coordinates via "
                "OpenStreetMap Nominatim (throttled to ~1 request/second)."
            ),
            default=True,
            type='bool',
        ),
        ConfigField(
            key="overwrite_existing",
            label=lazy_gettext("Overwrite existing location names"),
            help=lazy_gettext("When off, photos that already have a location name are left untouched."),
            default=False,
            type='bool',
        ),
    ],
    AUTOMATION_HANDLER_GEOTAG_FROM_NEIGHBORS: [
        ConfigField(
            key="max_minutes",
            label=lazy_gettext("Time window (minutes)"),
            help=lazy_gettext(
                "A photo with no GPS borrows the coordinates of the closest-in-time "
                "GPS-tagged photo, but only if it was taken within this many minutes "
                "(so coordinates aren't copied across a long gap / a different place)."
            ),
            min=1,
            max=1440,
            step=1,
            default=GEOTAG_FROM_NEIGHBORS_DEFAULT_MINUTES,
            type='int',
        ),
    ],
    AUTOMATION_HANDLER_CLASSIFY_LABELS: [
        ConfigField(
            key="confidence_threshold",
            label=lazy_gettext("Confidence threshold"),
            help=lazy_gettext(
                "A photo gets a label only when the CLIP image–text similarity is at or above this confidence "
                "(0 = least similar, 100 = most similar) Higher is stricter: fewer, more confident labels."
            ),
            min=0.0,
            max=100.0,
            step=1,
            default=CLASSIFY_LABELS_DEFAULT_THRESHOLD,
            type='int',
        ),
        ConfigField(
            key="max_labels",
            label=lazy_gettext("Max labels per photo"),
            help=lazy_gettext("At most this many labels are kept per photo (the highest-scoring ones)."),
            min=1,
            max=20,
            step=1,
            default=CLASSIFY_LABELS_DEFAULT_MAX,
            type='int',
        ),
    ],
}


def config_fields_for(automation: Automation) -> list[ConfigField]:
    """The config schema for an automation (empty if it exposes none)."""
    return AUTOMATION_CONFIG.get(automation.handler or "", [])


def config_value(automation: Automation, field: ConfigField) -> float:
    """The live value of a config field: the stored value, else the default."""
    stored = (automation.config or {}).get(field.key)
    return stored if isinstance(stored, (str, bool, int, float)) else field.default

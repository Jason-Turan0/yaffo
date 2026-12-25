"""Previews of what an automation setting would do, by the name in ConfigField.preview.

Each builder returns a dataclass that the renderer of the same name in
static/utilities/automations.js turns into text for the value being chosen.
"""
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from yaffo.web.helpers.match_preview import build_match_preview

CONFIG_PREVIEWS: dict[str, Callable[[Session], Any]] = {
    "face_match": build_match_preview,
}

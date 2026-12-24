"""Map face boxes from a photo's raw pixel buffer into its EXIF-upright frame.

Before the upright-detection fix, Yaffo ran detection on the raw (possibly sideways)
buffer, so a quarter-turned photo's stored boxes are in raw coordinates. Those rows
are recognizable: the media item has no stored width/height/orientation. The mapping
mirrors what PIL.ImageOps.exif_transpose does to the pixels.
"""
from __future__ import annotations

from pathlib import Path

import pillow_heif
from PIL import Image

pillow_heif.register_heif_opener()

EXIF_ORIENTATION = 0x0112


def exif_orientation(path: Path) -> tuple[int, int, int]:
    """(orientation, raw width, raw height)."""
    with Image.open(path) as im:
        return int(im.getexif().get(EXIF_ORIENTATION, 1) or 1), im.width, im.height


def _point(o: int, x: float, y: float, w: int, h: int) -> tuple[float, float]:
    return {
        1: (x, y),
        2: (w - x, y),          # mirror horizontal
        3: (w - x, h - y),      # rotate 180
        4: (x, h - y),          # mirror vertical
        5: (y, x),              # transpose
        6: (h - y, x),          # rotate 90 CW
        7: (h - y, w - x),      # transverse
        8: (y, w - x),          # rotate 90 CCW
    }[o]


def raw_box_to_upright(box: dict, orientation: int, raw_w: int, raw_h: int) -> dict:
    """Box {top,right,bottom,left} in raw pixels -> the same region in upright pixels."""
    if orientation not in range(2, 9):
        return dict(box)
    corners = [_point(orientation, x, y, raw_w, raw_h)
               for x in (box["left"], box["right"]) for y in (box["top"], box["bottom"])]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return {"top": round(min(ys)), "right": round(max(xs)), "bottom": round(max(ys)), "left": round(min(xs))}

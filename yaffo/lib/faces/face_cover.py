"""The picture on a person's card: their face with some room around it, cut from the
photo when the page asks for it. The browser keeps it, so nothing is stored."""
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from yaffo.lib.media.image import exif_orientation, image_from_path, upright_box

# How much wider than the face the cover is: enough for the whole head and shoulders.
COVER_ZOOM = 1.8
# Pixels per side: sharp on a card on a high-density screen.
COVER_EDGE = 400


def cover_etag(photo_path: Path, region: dict[str, int], upright_region: bool) -> str:
    """Changes when the cover would. Raises OSError when the photo can't be reached."""
    stat = photo_path.stat()
    box = [region[side] for side in ("top", "right", "bottom", "left")]
    key = f"{photo_path}|{stat.st_mtime_ns}|{stat.st_size}|{box}|{upright_region}|{COVER_ZOOM}|{COVER_EDGE}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def _square_around(region: dict[str, int], width: int, height: int) -> tuple[int, int, int, int]:
    """The cover's (left, top, right, bottom), moved or shrunk to stay inside the photo."""
    face_edge = max(region["right"] - region["left"], region["bottom"] - region["top"])
    edge = max(1, min(round(face_edge * COVER_ZOOM), width, height))
    left = (region["left"] + region["right"] - edge) // 2
    top = (region["top"] + region["bottom"] - edge) // 2
    left = min(max(left, 0), width - edge)
    top = min(max(top, 0), height - edge)
    return left, top, left + edge, top + edge


@dataclass(frozen=True)
class CutCover:
    cover: Image.Image
    face: Image.Image  # the face alone, at the photo's own size
    face_center: tuple[float, float]  # in the cover's pixels


def cut_cover(photo_path: Path, region: dict[str, int], upright_region: bool) -> CutCover:
    """`upright_region` is False for a face found before indexing turned photos upright,
    whose region is still on the unrotated picture (see scripts/backfill_orientation.py)."""
    image = image_from_path(photo_path)
    if not upright_region:
        top, right, bottom, left = upright_box(
            **region, orientation=exif_orientation(image), raw_width=image.width, raw_height=image.height)
        region = {"top": top, "right": right, "bottom": bottom, "left": left}
    image = ImageOps.exif_transpose(image)
    square = _square_around(region, image.width, image.height)
    cover = image.crop(square)
    scale = min(1.0, COVER_EDGE / cover.width)
    cover.thumbnail((COVER_EDGE, COVER_EDGE))
    return CutCover(
        cover=cover,
        face=image.crop((region["left"], region["top"], region["right"], region["bottom"])),
        face_center=(((region["left"] + region["right"]) / 2 - square[0]) * scale,
                     ((region["top"] + region["bottom"]) / 2 - square[1]) * scale),
    )


def cover_jpeg(photo_path: Path, region: dict[str, int], upright_region: bool) -> bytes:
    buffer = io.BytesIO()
    cut_cover(photo_path, region, upright_region).cover.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()

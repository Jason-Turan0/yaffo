"""How good a face would look on a person's card.

Indexing stores how sure the detector was and how big the face is, which says little about
that: a dark, blurry or turned-away face can still be an obvious one. So this looks at the
picture. Every part scores 0 to 1 and they multiply, each with a floor, so one weakness
costs a face its place without ruling it out when there is nothing better.

The ranges were set by eye on one library's 10 people, 30 faces each (December 2026).
"""
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from yaffo.lib.faces.face_analysis import DetectedFace

GOOD_COVER = "a portrait of a smiling person with eyes open looking at the camera"
BAD_COVERS = (
    "a person with closed eyes",
    "a blurry dark photo of a person",
    "a person looking away from the camera",
    "a person wearing sunglasses",
)

_FACE_EDGE = 160
_MIDDLE = slice(24, 136)  # leaves out hair and background at the edges


@dataclass(frozen=True)
class CoverPhrases:
    good: np.ndarray
    bad: list[np.ndarray]


def _between(value: float, low: float, high: float) -> float:
    """0 at `low` or under, 1 at `high` or over."""
    return min(max((value - low) / (high - low), 0.0), 1.0)


def light(face: Image.Image) -> float:
    """Low for a face that is dark, washed out, or half in shadow."""
    middle = _gray(face)[_MIDDLE, _MIDDLE]
    mean = float(middle.mean())
    lost = float(((middle < 25) | (middle > 245)).mean())
    return min(_between(mean, 45, 95), 1 - _between(mean, 185, 235)) * (1 - min(lost, 0.5))


def sharpness(face: Image.Image) -> float:
    """How much fine detail there is, at one size so that big and small faces compare. It
    tops out at sharp enough: the most detail of all is often noise, or a photo of a screen."""
    edges = cv2.Laplacian(cv2.GaussianBlur(_gray(face), (3, 3), 0), cv2.CV_64F)
    return _between(float(np.log1p(edges[_MIDDLE, _MIDDLE].var())), 2.5, 5)


def _gray(face: Image.Image) -> np.ndarray:
    return np.asarray(face.convert("L").resize((_FACE_EDGE, _FACE_EDGE), Image.Resampling.LANCZOS))


def facing_camera(faces: list[DetectedFace], center: tuple[float, float]) -> float:
    """1 for a level face whose nose is midway between the eyes, less the more it turns or
    tilts. Of the `faces` found in the cover, it judges the one nearest `center`."""
    seen = [face for face in faces if face.landmarks is not None]
    if not seen:
        return 0.0
    face = min(seen, key=lambda f: np.hypot((f.location_left + f.location_right) / 2 - center[0],
                                            (f.location_top + f.location_bottom) / 2 - center[1]))
    left_eye, right_eye, nose = np.asarray(face.landmarks, dtype=np.float64)[:3]
    across = right_eye - left_eye
    tilt = abs(float(np.degrees(np.arctan2(across[1], across[0]))))
    middle = nose - (left_eye + right_eye) / 2
    turn = abs(float((middle * across).sum() / ((across ** 2).sum() + 1e-6)))
    return (1 - _between(turn, 0.08, 0.35)) * (1 - _between(tilt, 10, 35))


def fits_description(cover: np.ndarray, phrases: CoverPhrases) -> float:
    """Whether the search model finds the picture more like GOOD_COVER than BAD_COVERS."""
    worst = max(float(np.einsum("d,d->", cover, bad)) for bad in phrases.bad)
    return _between(float(np.einsum("d,d->", cover, phrases.good)) - worst, -0.04, 0.04)


def looks_like_them(similarity: float | None) -> float:
    """Low for a face unlike the person's others, which may be someone else's."""
    return 1.0 if similarity is None else _between(similarity, 0.2, 0.45)


def cover_score(
    *, clarity: float, light: float, sharpness: float, facing: float, description: float, likeness: float,
) -> float:
    return (clarity * (0.4 + 0.6 * light) * (0.4 + 0.6 * sharpness) * (0.3 + 0.7 * facing)
            * (0.4 + 0.6 * description) * (0.3 + 0.7 * likeness))

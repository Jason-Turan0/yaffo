"""Stand-ins for the services that tasks and indexing are given."""
from collections.abc import Callable, Sequence

import numpy as np

from yaffo.lib.faces.face_analysis import DetectedFace, DetectionSettings


class FakeFaceDetector:
    """Finds the same `faces` in every image, or raises `error`. Keeps the shape of each
    image it was given."""

    def __init__(self, faces: Sequence[DetectedFace] = (), error: Exception | None = None) -> None:
        self.faces = list(faces)
        self.error = error
        self.shapes: list[tuple[int, ...]] = []

    def detect(self, image_rgb: np.ndarray, settings: DetectionSettings) -> list[DetectedFace]:
        self.shapes.append(image_rgb.shape)
        if self.error is not None:
            raise self.error
        return self.faces


class FakeLabelModel:
    """`texts` is what every `embed_texts` call returns; `image` turns an image into its
    embedding."""

    def __init__(self, texts: Sequence[Sequence[float]] = (), image: Callable | None = None,
                 error: Exception | None = None) -> None:
        self.texts = texts
        self.image = image
        self.error = error

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        if self.error is not None:
            raise self.error
        return np.asarray(self.texts, dtype=np.float32)

    def embed_image(self, image_rgb) -> np.ndarray:
        return np.asarray(self.image(image_rgb), dtype=np.float32)

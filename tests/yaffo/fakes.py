"""Stand-ins for the services that tasks and indexing are given."""
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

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


class FakeExifTool:
    """`data` is what every file's metadata reads as, `tags` what `read_tags` returns.
    Keeps the arguments of each write."""

    def __init__(self, data: dict[str, Any] | None = None, tags: dict[str, Any] | None = None,
                 installed: bool = True) -> None:
        self.data = data
        self.tags = tags or {}
        self.installed = installed
        self.writes: list[list[str]] = []

    def is_installed(self) -> bool:
        return self.installed

    def read(self, path: Path) -> dict[str, Any] | None:
        return self.data if self.installed else None

    def read_batch(self, paths: list[Path]) -> dict[Path, dict[str, Any] | None]:
        return {path: self.read(path) for path in paths}

    def read_tags(self, path: Path, tags: list[str], timeout: float | None = None) -> dict[str, Any]:
        if not self.installed:
            raise FileNotFoundError("exiftool not available")
        return self.tags

    def write(self, args: list[str]) -> None:
        self.writes.append(args)


class FakeFfmpeg:
    """Writes `frame` as every frame, or fails when it is None. Keeps the video and offset
    of each grab."""

    def __init__(self, frame: bytes | None = b"frame", installed: bool = True) -> None:
        self.frame = frame
        self.installed = installed
        self.grabs: list[tuple[Path, float]] = []

    def is_installed(self) -> bool:
        return self.installed

    def grab_frame(self, video_path: Path, offset_seconds: float, out_path: Path) -> bool:
        self.grabs.append((video_path, offset_seconds))
        if not self.installed or self.frame is None:
            return False
        out_path.write_bytes(self.frame)
        return True

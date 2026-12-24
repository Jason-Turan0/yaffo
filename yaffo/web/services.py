"""What the web process gives its routes. `create_app` keeps one `WebServices` on the app;
a route reads it with `web_services()` and passes plain arguments to shared code."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from flask import Flask, current_app

from yaffo.lib.faces.face_analysis import FaceDetector
from yaffo.lib.labeling.image_classifier import LabelModel
from yaffo.lib.media.exiftool import ExifTool
from yaffo.lib.media.ffmpeg import Ffmpeg

_EXTENSION = "yaffo_services"


@dataclass(frozen=True)
class WebServices:
    """The web process only asks if these are installed, and where. It never loads the
    models or runs the tools."""
    faces: FaceDetector
    labels: LabelModel
    exiftool: ExifTool
    ffmpeg: Ffmpeg


def build_web_services(models_dir: Path, asset_dir: Path, ffmpeg_dir: Path) -> WebServices:
    return WebServices(
        faces=FaceDetector(models_dir),
        labels=LabelModel(models_dir),
        exiftool=ExifTool(asset_dir),
        ffmpeg=Ffmpeg(ffmpeg_dir),
    )


def init_web_services(app: Flask, services: WebServices) -> None:
    app.extensions[_EXTENSION] = services


def web_services() -> WebServices:
    return current_app.extensions[_EXTENSION]

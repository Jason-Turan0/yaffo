from dataclasses import replace
from types import SimpleNamespace

import pytest

from yaffo.web.services import init_web_services, web_services

pytestmark = pytest.mark.unit


def _installed_at(app, *, exiftool=None, ffmpeg=None, labels=None, faces=None):
    init_web_services(app, replace(
        web_services(), exiftool=SimpleNamespace(path=exiftool), ffmpeg=SimpleNamespace(path=ffmpeg),
        labels=SimpleNamespace(path=labels), faces=SimpleNamespace(path=faces)))


def test_settings_system_info_shows_exiftool_and_model_paths(app, client, tmp_path):
    exiftool = tmp_path / "bin" / "exiftool"
    ffmpeg = tmp_path / "bin" / "ffmpeg"
    classification_model = tmp_path / "cache" / "models" / "clip" / "ViT-B-32__openai"
    face_model = tmp_path / "home" / ".insightface" / "models" / "buffalo_l"

    _installed_at(app, exiftool=exiftool, ffmpeg=ffmpeg, labels=classification_model, faces=face_model)

    body = client.get("/settings").get_data(as_text=True)

    assert "ExifTool Path:" in body
    assert str(exiftool) in body
    assert "FFmpeg Path:" in body
    assert str(ffmpeg) in body
    assert "Image Classification Model:" in body
    assert str(classification_model) in body
    assert "Downloaded model cache used for image classification." in body
    assert "Face Recognition Model:" in body
    assert str(face_model) in body
    assert "Downloaded model cache used for face recognition." in body
    assert "An application component failed to download." not in body


def test_settings_system_info_shows_exiftool_missing(app, client):
    _installed_at(app)

    body = client.get("/settings").get_data(as_text=True)

    assert "ExifTool Path:" in body
    assert "FFmpeg Path:" in body
    assert "Not found" in body
    assert "An application component failed to download." in body
    assert "Double check network settings and restart the application." in body
    assert 'data-icon="warning"' in body


def test_settings_system_info_shows_pending_model_downloads(app, client):
    _installed_at(app)

    body = client.get("/settings").get_data(as_text=True)

    assert "Not found" in body
    assert "Will be downloaded on app start." in body
    assert "An application component failed to download." in body

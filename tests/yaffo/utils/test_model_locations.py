import pytest
import numpy as np
import sys
import types

from yaffo.web.app import create_app
from yaffo.lib.db import db
from yaffo.lib.db.models import Automation, AUTOMATION_STATUS_READY
from yaffo.lib.faces import face_analysis
from yaffo.lib.faces.face_analysis import FaceDetector
from yaffo.lib.labeling import image_classifier
from yaffo.lib.labeling.image_classifier import LabelModel
from yaffo.lib.model_errors import ModelLoadFailed, ModelNotInstalled

pytestmark = pytest.mark.unit


@pytest.fixture
def app(tmp_path):
    application = create_app(db_path=tmp_path / "test.db", config={"TESTING": True})
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


def _install(folder, files):
    for name in files:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).touch()


def _detect(detector, settings):
    return detector.detect(np.zeros((10, 10, 3), dtype=np.uint8), settings)


# Each model: its class, where it belongs under the models folder, and its files.
_MODELS = pytest.mark.parametrize("model_class, folder, files", [
    (FaceDetector, f"insightface/models/{face_analysis.MODEL_NAME}", sorted(face_analysis.REQUIRED_MODEL_FILES)),
    (LabelModel, f"clip/{image_classifier.MODEL_NAME}", sorted(image_classifier._FILES.values())),
], ids=["faces", "labels"])


@_MODELS
def test_model_is_installed_when_all_its_files_are_there(tmp_path, model_class, folder, files):
    model = model_class(tmp_path)
    assert (model.is_installed(), model.path) == (False, None)

    _install(tmp_path / folder, files[:-1])
    assert (model.is_installed(), model.path) == (False, None)

    _install(tmp_path / folder, files)
    assert (model.is_installed(), model.path) == (True, tmp_path / folder)


def test_face_app_uses_file_sync_detection_config(app, monkeypatch, tmp_path):
    model_cache = tmp_path / "models"
    downloaded = model_cache / "insightface" / "models" / face_analysis.MODEL_NAME
    downloaded.mkdir(parents=True)
    for model_file in face_analysis.REQUIRED_MODEL_FILES:
        (downloaded / model_file).touch()

    prepared = []

    class FakeFaceAnalysis:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def prepare(self, **kwargs):
            prepared.append(kwargs)

        def get(self, bgr):
            return []

    insightface_module = types.ModuleType("insightface")
    insightface_app_module = types.ModuleType("insightface.app")
    insightface_app_module.FaceAnalysis = FakeFaceAnalysis
    monkeypatch.setitem(sys.modules, "insightface", insightface_module)
    monkeypatch.setitem(sys.modules, "insightface.app", insightface_app_module)
    monkeypatch.setattr(face_analysis, "select_providers", lambda: ["CPUExecutionProvider"])

    detector = FaceDetector(model_cache)
    with app.app_context():
        db.session.add(Automation(
            slug="file_sync",
            name="File sync",
            is_system=True,
            handler="file_sync",
            status=AUTOMATION_STATUS_READY,
            config={
                "face_detection_threshold": "low",
                "face_detection_size": "large",
            },
        ))
        db.session.commit()

        _detect(detector, face_analysis.load_detection_settings(db.session))

    assert prepared == [{
        "ctx_id": -1,
        "det_thresh": 0.35,
        "det_size": (960, 960),
    }]


def test_face_app_reprepares_when_detection_config_changes(app, monkeypatch, tmp_path):
    model_cache = tmp_path / "models"
    downloaded = model_cache / "insightface" / "models" / face_analysis.MODEL_NAME
    downloaded.mkdir(parents=True)
    for model_file in face_analysis.REQUIRED_MODEL_FILES:
        (downloaded / model_file).touch()

    prepared = []

    class FakeFaceAnalysis:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def prepare(self, **kwargs):
            prepared.append(kwargs)

        def get(self, bgr):
            return []

    insightface_module = types.ModuleType("insightface")
    insightface_app_module = types.ModuleType("insightface.app")
    insightface_app_module.FaceAnalysis = FakeFaceAnalysis
    monkeypatch.setitem(sys.modules, "insightface", insightface_module)
    monkeypatch.setitem(sys.modules, "insightface.app", insightface_app_module)
    monkeypatch.setattr(face_analysis, "select_providers", lambda: ["CPUExecutionProvider"])

    detector = FaceDetector(model_cache)
    with app.app_context():
        automation = Automation(
            slug="file_sync",
            name="File sync",
            is_system=True,
            handler="file_sync",
            status=AUTOMATION_STATUS_READY,
            config={
                "face_detection_threshold": "medium",
                "face_detection_size": "medium",
            },
        )
        db.session.add(automation)
        db.session.commit()

        _detect(detector, face_analysis.load_detection_settings(db.session))
        automation.config = {
            "face_detection_threshold": "high",
            "face_detection_size": "small",
        }
        db.session.commit()
        _detect(detector, face_analysis.load_detection_settings(db.session))

    assert prepared == [
        {"ctx_id": -1, "det_thresh": 0.5, "det_size": (640, 640)},
        {"ctx_id": -1, "det_thresh": 0.65, "det_size": (320, 320)},
    ]


def test_label_model_says_when_it_is_not_installed(tmp_path):
    model = LabelModel(tmp_path)
    with pytest.raises(ModelNotInstalled):
        model.embed_image(np.zeros((10, 10, 3), dtype=np.uint8))
    with pytest.raises(ModelNotInstalled):
        model.embed_texts(["dog"])


def test_label_model_says_when_its_files_are_broken(tmp_path):
    _install(tmp_path / "clip" / image_classifier.MODEL_NAME, image_classifier._FILES.values())
    with pytest.raises(ModelLoadFailed):
        LabelModel(tmp_path).embed_texts(["dog"])

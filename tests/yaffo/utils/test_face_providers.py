"""Which ONNX Runtime provider face analysis runs on, and how it falls back."""
import sys
import types

import numpy as np
import onnxruntime
import pytest

from yaffo.utils import face_analysis
from yaffo.utils.face_analysis import (
    COREML_PROVIDER, CPU_PROVIDER, DetectionSettings, ModelLocation,
)

pytestmark = pytest.mark.unit

COREML = [COREML_PROVIDER, CPU_PROVIDER]
CPU = [CPU_PROVIDER]


class FakeSession:
    def __init__(self, providers):
        self.providers = list(providers)

    def get_providers(self):
        return self.providers

    def set_providers(self, providers):
        self.providers = list(providers)


class FakeFaceAnalysis:
    """Mimics InsightFace: a negative ctx_id forces every model onto the CPU."""
    fail_load_on_coreml = False
    fail_get_on_coreml = False
    fail_always = False

    def __init__(self, providers, **kwargs):
        if self.fail_load_on_coreml and providers[0] == COREML_PROVIDER:
            raise RuntimeError("compile failed")
        self.models = {name: types.SimpleNamespace(session=FakeSession(providers))
                       for name in ("detection", "recognition")}
        self.get_calls = 0

    def prepare(self, ctx_id, det_thresh, det_size):
        if ctx_id < 0:
            for model in self.models.values():
                model.session.set_providers(CPU)

    def get(self, bgr):
        self.get_calls += 1
        on_coreml = self.models["recognition"].session.providers[0] == COREML_PROVIDER
        if self.fail_always or (self.fail_get_on_coreml and on_coreml):
            raise RuntimeError("inference failed")
        return [types.SimpleNamespace(
            bbox=(1, 1, 5, 5), normed_embedding=np.ones(512, dtype=np.float32))]


@pytest.fixture
def fake(monkeypatch, tmp_path):
    class Fake(FakeFaceAnalysis):
        pass

    module = types.ModuleType("insightface.app")
    module.FaceAnalysis = Fake
    monkeypatch.setitem(sys.modules, "insightface", types.ModuleType("insightface"))
    monkeypatch.setitem(sys.modules, "insightface.app", module)
    monkeypatch.setattr(face_analysis, "get_model_location",
                        lambda: ModelLocation(path=tmp_path, source="downloaded"))
    for name, value in (("_app", None), ("_app_settings", None),
                        ("_app_providers", []), ("_load_failed", False)):
        monkeypatch.setattr(face_analysis, name, value)
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: COREML)
    use_size(monkeypatch, 640)
    return Fake


def use_size(monkeypatch, size):
    monkeypatch.setattr(face_analysis, "get_detection_settings",
                        lambda: DetectionSettings(threshold=0.5, size=(size, size)))


def providers_of(app):
    return {name: model.session.providers for name, model in app.models.items()}


def detect():
    return face_analysis.detect_faces(np.zeros((10, 10, 3), dtype=np.uint8))


@pytest.mark.parametrize("available, expected", [
    (["CoreMLExecutionProvider", "AzureExecutionProvider", "CPUExecutionProvider"], COREML),
    (["AzureExecutionProvider", "CPUExecutionProvider"], CPU),
    (["CPUExecutionProvider"], CPU),
])
def test_select_providers(monkeypatch, available, expected):
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: available)
    assert face_analysis.select_providers() == expected


def test_coreml_stays_enabled_after_prepare(fake):
    assert providers_of(face_analysis.get_app()) == {"detection": COREML, "recognition": COREML}


def test_detector_follows_the_configured_size(fake, monkeypatch):
    for size, detector in ((320, CPU), (640, COREML), (960, CPU)):
        use_size(monkeypatch, size)
        assert providers_of(face_analysis.get_app()) == {
            "detection": detector, "recognition": COREML}


def test_falls_back_to_cpu_when_coreml_cannot_load(fake):
    fake.fail_load_on_coreml = True
    assert len(detect()) == 1
    assert providers_of(face_analysis.get_app()) == {"detection": CPU, "recognition": CPU}


def test_failed_coreml_inference_retries_on_cpu_and_stays_there(fake, monkeypatch):
    fake.fail_get_on_coreml = True
    assert len(detect()) == 1
    use_size(monkeypatch, 320)
    use_size(monkeypatch, 640)
    assert len(detect()) == 1
    app = face_analysis.get_app()
    assert app.get_calls == 3  # the failure, its retry, then straight to the CPU
    assert providers_of(app) == {"detection": CPU, "recognition": CPU}


def test_cpu_inference_errors_still_propagate(fake, monkeypatch):
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: CPU)
    fake.fail_always = True
    with pytest.raises(RuntimeError):
        detect()
    assert face_analysis.get_app().get_calls == 1

"""Which ONNX Runtime provider face analysis runs on, and how it falls back."""
import sys
import types

import numpy as np
import onnxruntime
import pytest

from yaffo.lib.faces.face_analysis import (
    COREML_PROVIDER, CPU_PROVIDER, DetectionSettings, FaceDetector,
)
from yaffo.lib.faces import face_analysis
from yaffo.lib.model_errors import ModelLoadFailed, ModelNotInstalled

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
    loaded: list = []

    def __init__(self, providers, **kwargs):
        if self.fail_load_on_coreml and providers[0] == COREML_PROVIDER:
            raise RuntimeError("compile failed")
        self.models = {name: types.SimpleNamespace(session=FakeSession(providers))
                       for name in ("detection", "recognition")}
        self.get_calls = 0
        self.loaded.append(self)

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


def install(models_dir):
    folder = models_dir / "insightface" / "models" / face_analysis.MODEL_NAME
    folder.mkdir(parents=True)
    for name in face_analysis.REQUIRED_MODEL_FILES:
        (folder / name).touch()


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """InsightFace replaced by a fake. `fake.loaded` lists the models that were loaded."""
    class Fake(FakeFaceAnalysis):
        loaded = []

    module = types.ModuleType("insightface.app")
    module.FaceAnalysis = Fake
    monkeypatch.setitem(sys.modules, "insightface", types.ModuleType("insightface"))
    monkeypatch.setitem(sys.modules, "insightface.app", module)
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: COREML)
    return Fake


@pytest.fixture
def detector(fake, tmp_path):
    install(tmp_path)
    return FaceDetector(tmp_path)


def sized(size):
    return DetectionSettings(threshold=0.5, size=(size, size))


def providers_of(app):
    return {name: model.session.providers for name, model in app.models.items()}


def detect(detector, size=640):
    return detector.detect(np.zeros((10, 10, 3), dtype=np.uint8), sized(size))


@pytest.mark.parametrize("available, expected", [
    (["CoreMLExecutionProvider", "AzureExecutionProvider", "CPUExecutionProvider"], COREML),
    (["AzureExecutionProvider", "CPUExecutionProvider"], CPU),
    (["CPUExecutionProvider"], CPU),
])
def test_select_providers(monkeypatch, available, expected):
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: available)
    assert face_analysis.select_providers() == expected


def test_creating_a_detector_loads_nothing(fake, detector):
    assert detector.is_installed()
    assert fake.loaded == []


def test_the_model_loads_once(fake, detector):
    detect(detector)
    detect(detector)
    assert len(fake.loaded) == 1


def test_coreml_stays_enabled_after_prepare(fake, detector):
    detect(detector)
    assert providers_of(fake.loaded[-1]) == {"detection": COREML, "recognition": COREML}


def test_detector_follows_the_configured_size(fake, detector):
    for size, provider in ((320, CPU), (640, COREML), (960, CPU)):
        detect(detector, size)
        assert providers_of(fake.loaded[-1]) == {"detection": provider, "recognition": COREML}


def test_falls_back_to_cpu_when_coreml_cannot_load(fake, detector):
    fake.fail_load_on_coreml = True
    assert len(detect(detector)) == 1
    assert providers_of(fake.loaded[-1]) == {"detection": CPU, "recognition": CPU}


def test_failed_coreml_inference_retries_on_cpu_and_stays_there(fake, detector):
    fake.fail_get_on_coreml = True
    assert len(detect(detector)) == 1
    assert len(detect(detector, 320)) == 1
    assert len(detect(detector, 640)) == 1
    [app] = fake.loaded
    assert app.get_calls == 4  # the failure, its retry, then straight to the CPU
    assert providers_of(app) == {"detection": CPU, "recognition": CPU}


def test_cpu_inference_errors_still_propagate(fake, detector, monkeypatch):
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: CPU)
    fake.fail_always = True
    with pytest.raises(RuntimeError, match="inference failed"):
        detect(detector)
    assert fake.loaded[-1].get_calls == 1


def test_faces_are_found_once_a_missing_model_arrives(fake, tmp_path):
    # On a first launch the workers run while the web process is still downloading the model.
    detector = FaceDetector(tmp_path)
    with pytest.raises(ModelNotInstalled):
        detect(detector)

    install(tmp_path)

    assert len(detect(detector)) == 1


def test_a_broken_model_is_not_loaded_again_for_every_photo(fake, detector, monkeypatch):
    attempts = []

    def broken(self, providers, **kwargs):
        attempts.append(providers)
        raise RuntimeError("corrupt model")

    monkeypatch.setattr(fake, "__init__", broken)
    for _ in range(2):
        with pytest.raises(ModelLoadFailed, match="corrupt model"):
            detect(detector)
    assert attempts == [COREML, CPU]  # one load, with its CPU fallback

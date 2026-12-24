"""Face detection + embedding via InsightFace (SCRFD detector + ArcFace embedder).

Replaces the dlib HOG detector + dlib 128-d ResNet embedder. On the Turan-Benchmark
set this was ~20x faster at detection and far more accurate (detection recall 99%
vs 79%; recognition AUC 0.993 vs 0.848) -- see benchmarks/face/. Embeddings are
512-d, L2-normalized float32, compared by cosine similarity (the matching code in
faces/similarity already uses cosine).

The model (`buffalo_l`, ~280MB) is downloaded to ROOT_DIR/models on app start and
loads lazily as a per-process singleton -- so a spawn worker pays the load once,
and the host (which never imports task code) never loads it at all. Only the
detection + recognition sub-models are loaded; gender/age/landmark extras are not.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib.common import MODEL_CACHE_DIR
from yaffo.lib.db.models import AUTOMATION_HANDLER_FILE_SYNC, Automation
from yaffo.lib.logging_config import get_logger

logger = get_logger(__name__, "background_tasks")

MODEL_NAME = "buffalo_l"
REQUIRED_MODEL_FILES = {"det_10g.onnx", "w600k_r50.onnx", "genderage.onnx"}
DEFAULT_DETECTION_THRESHOLD = "medium"
DEFAULT_DETECTION_SIZE = "medium"
DETECTION_THRESHOLDS = {
    "low": 0.35,
    "medium": 0.5,
    "high": 0.65,
}
DETECTION_SIZES = {
    "small": (320, 320),
    "medium": (640, 640),
    "large": (960, 960),
}
DET_SIZE = DETECTION_SIZES[DEFAULT_DETECTION_SIZE]
EMBEDDING_DIM = 512
CPU_PROVIDER = "CPUExecutionProvider"
COREML_PROVIDER = "CoreMLExecutionProvider"
# The detector's ONNX graph is exported for 640x640, and CoreML compiles it for that
# shape: at any other size every inference raises. Those sizes detect on the CPU.
COREML_DETECTION_SIZE = (640, 640)

_app = None
_app_settings: Any = None
_app_providers: list[str] = []
_load_failed = False
_missing_logged = False


@dataclass(frozen=True)
class ModelLocation:
    path: Path | None
    source: str


@dataclass(frozen=True)
class DetectionSettings:
    threshold: float
    size: tuple[int, int]


def _model_root() -> str:
    """InsightFace loads models from `<root>/models/<name>`."""
    return str(MODEL_CACHE_DIR / "insightface")


def get_model_location() -> ModelLocation:
    downloaded = MODEL_CACHE_DIR / "insightface" / "models" / MODEL_NAME
    if all((downloaded / model_file).is_file() for model_file in REQUIRED_MODEL_FILES):
        return ModelLocation(path=downloaded, source="downloaded")

    return ModelLocation(path=None, source="pending")


def _preset(value, default: str, supported: dict) -> str:
    return value if isinstance(value, str) and value in supported else default


def detection_settings_from_config(config: Any) -> DetectionSettings:
    """The detection settings a File Sync config asks for. Missing or unknown presets
    use the defaults."""
    values = config if isinstance(config, dict) else {}
    threshold = _preset(values.get("face_detection_threshold"),
                        DEFAULT_DETECTION_THRESHOLD, DETECTION_THRESHOLDS)
    size = _preset(values.get("face_detection_size"),
                   DEFAULT_DETECTION_SIZE, DETECTION_SIZES)
    return DetectionSettings(threshold=DETECTION_THRESHOLDS[threshold], size=DETECTION_SIZES[size])


def load_detection_settings(session: Session) -> DetectionSettings:
    """Read the saved File Sync face-detection presets."""
    automation = (
        session.query(Automation)
        .filter(Automation.handler == AUTOMATION_HANDLER_FILE_SYNC)
        .first()
    )
    return detection_settings_from_config(automation.config if automation is not None else None)


def select_providers() -> list[str]:
    """ONNX Runtime providers in preference order: CoreML where this build of
    onnxruntime has it (macOS), and always the CPU last."""
    import onnxruntime

    if COREML_PROVIDER in onnxruntime.get_available_providers():
        return [COREML_PROVIDER, CPU_PROVIDER]
    return [CPU_PROVIDER]


def _load_app(providers: list[str]) -> Any:
    from insightface.app import FaceAnalysis

    logger.info("loading InsightFace model '%s' (%s)", MODEL_NAME, providers[0])
    return FaceAnalysis(
        name=MODEL_NAME,
        root=_model_root(),
        providers=providers,
        # genderage adds a cheap per-face age estimate, aggregated later into a
        # person's birthdate; landmark modules stay off.
        allowed_modules=["detection", "recognition", "genderage"],
    )


def _prepare_app(app: Any, settings: DetectionSettings, providers: list[str]) -> None:
    # A negative ctx_id makes InsightFace force every model onto the CPU.
    accelerated = providers[0] != CPU_PROVIDER
    app.prepare(
        ctx_id=0 if accelerated else -1,
        det_thresh=settings.threshold,
        det_size=settings.size,
    )
    if accelerated:
        wanted = providers if settings.size == COREML_DETECTION_SIZE else [CPU_PROVIDER]
        session = app.models["detection"].session
        if session.get_providers() != wanted:
            session.set_providers(wanted)


def _infer(app: Any, bgr: np.ndarray) -> list[Any]:
    """Run the pipeline, moving this process to the CPU for good if CoreML fails.
    Callers index a photo without faces when detection raises, so an accelerator
    fault would otherwise silently drop the faces from every photo."""
    global _app_providers
    try:
        return app.get(bgr)
    except Exception as e:  # noqa: BLE001 - any accelerator failure is worth one CPU retry
        if _app_providers[:1] != [COREML_PROVIDER]:
            raise
        logger.warning("CoreML face inference failed; using the CPU from now on: %s", e)
        _app_providers = [CPU_PROVIDER]
        _prepare_app(app, _app_settings, _app_providers)
        return app.get(bgr)


def get_app(settings: DetectionSettings) -> Any:
    global _app, _app_settings, _app_providers
    if get_model_location().path is None:
        raise FileNotFoundError(f"InsightFace model package is not installed: {MODEL_NAME}")
    if _app is None:
        _app_providers = select_providers()
        try:
            _app = _load_app(_app_providers)
        except Exception as e:  # noqa: BLE001 - a CoreML compile failure should not disable faces
            if _app_providers[0] == CPU_PROVIDER:
                raise
            logger.warning("CoreML could not load the face model; using the CPU: %s", e)
            _app_providers = [CPU_PROVIDER]
            _app = _load_app(_app_providers)
    if _app_settings != settings:
        logger.info(
            "preparing InsightFace detector threshold=%s det_size=%s",
            settings.threshold,
            settings.size,
        )
        _prepare_app(_app, settings, _app_providers)
        _app_settings = settings
    return _app


@dataclass
class DetectedFace:
    """A face found in an image. Box is in dlib's (top, right, bottom, left)
    convention so it drops into the existing Face rows / thumbnail crop unchanged.
    `embedding` is a 512-d L2-normalized float32 ArcFace vector. `age` is the
    genderage model's predicted age in years; `gender` is 0=female/1=male;
    `det_score` is the detector's confidence (0-1). (None if unavailable.)"""
    location_top: int
    location_right: int
    location_bottom: int
    location_left: int
    embedding: np.ndarray
    age: Optional[float] = None
    gender: Optional[int] = None
    det_score: Optional[float] = None


def detect_faces(image_rgb: np.ndarray, settings: DetectionSettings) -> list[DetectedFace]:
    """Detect faces in an RGB image and return their boxes + ArcFace embeddings.
    Boxes are clamped to the image bounds."""
    global _load_failed, _missing_logged
    if _load_failed:
        return []
    if get_model_location().path is None:
        # Checked for every photo: on a first launch the model is still downloading.
        if not _missing_logged:
            _missing_logged = True
            logger.warning("The face model is not installed yet; indexing without faces until it is")
        return []
    try:
        app = get_app(settings)
    except Exception as e:  # noqa: BLE001 - a broken model should not fail indexing
        _load_failed = True
        logger.warning("InsightFace unavailable; skipping face detection: %s", e)
        return []
    h, w = image_rgb.shape[:2]
    bgr = np.ascontiguousarray(image_rgb[:, :, ::-1])  # InsightFace expects BGR
    out: list[DetectedFace] = []
    for f in _infer(app, bgr):
        x1, y1, x2, y2 = f.bbox
        top, left = max(0, int(round(y1))), max(0, int(round(x1)))
        bottom, right = min(h, int(round(y2))), min(w, int(round(x2)))
        if bottom <= top or right <= left:
            continue
        embedding = np.asarray(f.normed_embedding, dtype=np.float32)
        if not np.all(np.isfinite(embedding)):
            continue  # degenerate crop produced a NaN/inf embedding; skip it
        age = getattr(f, "age", None)
        gender = getattr(f, "gender", None)
        det_score = getattr(f, "det_score", None)
        out.append(DetectedFace(
            location_top=top,
            location_right=right,
            location_bottom=bottom,
            location_left=left,
            embedding=embedding,
            age=float(age) if age is not None else None,
            gender=int(gender) if gender is not None else None,
            det_score=float(det_score) if det_score is not None else None,
        ))
    return out

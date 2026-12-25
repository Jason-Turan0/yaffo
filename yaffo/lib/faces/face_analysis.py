"""Face detection + embedding via InsightFace (SCRFD detector + ArcFace embedder).

Replaces the dlib HOG detector + dlib 128-d ResNet embedder. On the Turan-Benchmark
set this was ~20x faster at detection and far more accurate (detection recall 99%
vs 79%; recognition AUC 0.993 vs 0.848) -- see benchmarks/face/. Embeddings are
512-d, L2-normalized float32, compared by cosine similarity (the matching code in
faces/similarity already uses cosine).

The model (`buffalo_l`, ~280MB) is downloaded on app start. Each worker owns one
`FaceDetector`, which loads it on the first photo. Other processes can create one to
ask if the model is installed, without loading it.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np
from sqlalchemy.orm import Session

from yaffo.lib.db.models import AUTOMATION_HANDLER_FILE_SYNC, Automation
from yaffo.lib.logging_config import get_logger
from yaffo.lib.model_errors import ModelLoadFailed, ModelNotInstalled

logger = get_logger(__name__)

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


@dataclass(frozen=True)
class DetectionSettings:
    threshold: float
    size: tuple[int, int]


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
    # Imported here on purpose, like InsightFace in FaceDetector._open.
    import onnxruntime  # noqa: PLC0415

    if COREML_PROVIDER in onnxruntime.get_available_providers():
        return [COREML_PROVIDER, CPU_PROVIDER]
    return [CPU_PROVIDER]


@dataclass
class DetectedFace:
    """A face found in an image. Box is in dlib's (top, right, bottom, left)
    convention so it drops into the existing Face rows / thumbnail crop unchanged.
    `embedding` is a 512-d L2-normalized float32 ArcFace vector. `age` is the
    genderage model's predicted age in years; `gender` is 0=female/1=male;
    `det_score` is the detector's confidence (0-1). `landmarks` is the 5x2 pixel
    positions of the eyes, nose and mouth corners. (None if unavailable.)"""
    location_top: int
    location_right: int
    location_bottom: int
    location_left: int
    embedding: np.ndarray
    age: Optional[float] = None
    gender: Optional[int] = None
    det_score: Optional[float] = None
    landmarks: Optional[np.ndarray] = None


class FaceDetector:
    """The face model. Creating one loads nothing: the first `detect` does, and the model
    then stays in memory for as long as the detector does.

    `models_dir` is the folder that models are downloaded to."""

    def __init__(self, models_dir: Path) -> None:
        self._root = models_dir / "insightface"  # InsightFace reads <root>/models/<name>
        self._app: Any = None
        self._settings: Optional[DetectionSettings] = None
        self._providers: list[str] = []
        self._load_error: Optional[ModelLoadFailed] = None

    @property
    def path(self) -> Path | None:
        """The model's folder, or None until all of its files are there."""
        folder = self._root / "models" / MODEL_NAME
        return folder if all((folder / name).is_file() for name in REQUIRED_MODEL_FILES) else None

    def is_installed(self) -> bool:
        return self.path is not None

    def detect(self, image_rgb: np.ndarray, settings: DetectionSettings) -> list[DetectedFace]:
        """Detect faces in an RGB image and return their boxes + ArcFace embeddings.
        Boxes are clamped to the image bounds. Raises ModelNotInstalled or
        ModelLoadFailed when the model can't be used."""
        self._make_ready(settings)
        h, w = image_rgb.shape[:2]
        bgr = np.ascontiguousarray(image_rgb[:, :, ::-1])  # InsightFace expects BGR
        out: list[DetectedFace] = []
        for f in self._infer(bgr):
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
                landmarks=getattr(f, "kps", None),
            ))
        return out

    def _make_ready(self, settings: DetectionSettings) -> None:
        if self._load_error is not None:
            raise self._load_error  # broken files stay broken; don't reload them per photo
        if self._app is None and not self.is_installed():
            raise ModelNotInstalled("the face model is not installed")
        try:
            if self._app is None:
                self._load()
            if self._settings != settings:
                logger.info("preparing InsightFace detector threshold=%s det_size=%s",
                            settings.threshold, settings.size)
                self._prepare(settings)
        except Exception as e:  # noqa: BLE001 - InsightFace and onnxruntime raise many types
            self._load_error = ModelLoadFailed(f"the face model could not be loaded: {e}")
            raise self._load_error from e

    def _load(self) -> None:
        self._providers = select_providers()
        try:
            self._app = self._open(self._providers)
        except Exception as e:  # noqa: BLE001 - a CoreML compile failure should not disable faces
            if self._providers[0] == CPU_PROVIDER:
                raise
            logger.warning("CoreML could not load the face model; using the CPU: %s", e)
            self._providers = [CPU_PROVIDER]
            self._app = self._open(self._providers)

    def _open(self, providers: list[str]) -> Any:
        # Imported here on purpose: the web app imports this module only to ask if the model
        # is installed. It shouldn't load InsightFace, or fail to start if that is broken.
        from insightface.app import FaceAnalysis  # noqa: PLC0415

        logger.info("loading InsightFace model '%s' (%s)", MODEL_NAME, providers[0])
        return FaceAnalysis(
            name=MODEL_NAME,
            root=str(self._root),
            providers=providers,
            # genderage adds a cheap per-face age estimate, aggregated later into a
            # person's birthdate; landmark modules stay off.
            allowed_modules=["detection", "recognition", "genderage"],
        )

    def _prepare(self, settings: DetectionSettings) -> None:
        # A negative ctx_id makes InsightFace force every model onto the CPU.
        accelerated = self._providers[0] != CPU_PROVIDER
        self._app.prepare(
            ctx_id=0 if accelerated else -1,
            det_thresh=settings.threshold,
            det_size=settings.size,
        )
        if accelerated:
            wanted = self._providers if settings.size == COREML_DETECTION_SIZE else [CPU_PROVIDER]
            session = self._app.models["detection"].session
            if session.get_providers() != wanted:
                session.set_providers(wanted)
        self._settings = settings

    def _infer(self, bgr: np.ndarray) -> list[Any]:
        """Run the pipeline, moving this detector to the CPU for good if CoreML fails.
        Callers index a photo without faces when detection raises, so an accelerator
        fault would otherwise silently drop the faces from every photo."""
        try:
            return self._app.get(bgr)
        except Exception as e:  # noqa: BLE001 - any accelerator failure is worth one CPU retry
            if self._providers[0] != COREML_PROVIDER or self._settings is None:
                raise
            logger.warning("CoreML face inference failed; using the CPU from now on: %s", e)
            self._providers = [CPU_PROVIDER]
            self._prepare(self._settings)
            return self._app.get(bgr)

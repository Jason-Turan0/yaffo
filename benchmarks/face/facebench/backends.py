"""Pluggable face-pipeline backends.

Each backend exposes a uniform surface so the runner can treat them identically:
  - ``detect(rgb)``  -> list[Box]            (for the detection-count benchmark + timing)
  - ``analyze(rgb)`` -> list[Face]           (boxes + embeddings, for recognition)
  - ``metric`` / ``threshold``               (how to compare embeddings)

`detect` and `analyze` are timed independently, so detection cost is isolated from
embedding cost even for fused pipelines. Backends whose library isn't installed are
skipped (the runner reports which), so you can add them incrementally.

Embeddings for cosine backends are returned L2-normalized, so cosine == dot.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np


@dataclass
class Box:
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


@dataclass
class Face:
    box: Box
    embedding: Optional[np.ndarray]
    # Per-face quality signals (InsightFace with quality=True); see face_quality().
    quality: Optional[dict] = None


def score(metric: str, a: np.ndarray, b: np.ndarray) -> float:
    """Similarity in a 'higher = more alike' space for both metrics, so thresholds
    and ROC are directionally consistent across backends."""
    if metric == "cosine":
        return float(np.dot(a, b))          # inputs are unit-normalized
    return -float(np.linalg.norm(a - b))    # euclidean -> negative distance


def _l2(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v)
    return v / n if n else v


class Backend:
    name: str = "base"
    has_embeddings: bool = True
    metric: str = "cosine"
    threshold: float = 0.0  # in score() space (higher = match)
    # Named operating points the app actually uses for this model (score space), so
    # results can be read at the thresholds that matter, not just an oracle one.
    app_thresholds: dict[str, float] = {}

    @property
    def config(self) -> dict:
        return {}

    def load(self) -> None: ...
    def detect(self, rgb: np.ndarray) -> list[Box]: raise NotImplementedError
    def analyze(self, rgb: np.ndarray) -> list[Face]: raise NotImplementedError


# --------------------------------------------------------------------------- #
# OpenCV: YuNet detector + SFace recognizer (single dependency, no source build)
# --------------------------------------------------------------------------- #
class OpenCVBackend(Backend):
    name = "opencv-yunet-sface"
    metric = "cosine"
    threshold = 0.363  # OpenCV's documented SFace cosine match threshold

    def load(self) -> None:
        import cv2
        from facebench.models import ensure_model
        self._cv2 = cv2
        self._det = cv2.FaceDetectorYN.create(
            str(ensure_model("yunet")), "", (320, 320),
            score_threshold=0.6, nms_threshold=0.3, top_k=5000,
        )
        self._rec = cv2.FaceRecognizerSF.create(str(ensure_model("sface")), "")

    def _raw(self, rgb: np.ndarray):
        bgr = rgb[:, :, ::-1]
        h, w = bgr.shape[:2]
        self._det.setInputSize((w, h))
        _, faces = self._det.detect(bgr)
        return bgr, (faces if faces is not None else [])

    def detect(self, rgb: np.ndarray) -> list[Box]:
        _, faces = self._raw(rgb)
        return [Box(r[0], r[1], r[0] + r[2], r[1] + r[3]) for r in faces]

    def analyze(self, rgb: np.ndarray) -> list[Face]:
        bgr, faces = self._raw(rgb)
        out = []
        for r in faces:
            aligned = self._rec.alignCrop(bgr, r)
            emb = _l2(self._rec.feature(aligned).flatten())
            out.append(Face(Box(r[0], r[1], r[0] + r[2], r[1] + r[3]), emb))
        return out


# --------------------------------------------------------------------------- #
# InsightFace: SCRFD detector + ArcFace embedder (ONNX), configurable
# --------------------------------------------------------------------------- #
# The app's configuration (yaffo/lib/faces/face_analysis.py): buffalo_l, det_size 640,
# det_thresh 0.5 ("medium" presets), CPU, modules detection+recognition+genderage.
APP_MODULES = ("detection", "recognition", "genderage")
# yaffo/lib/faces/similarity.py (buffalo_l / w600k_r50): auto-assign default UI 55 on
# the [0.10, 0.80] band, and PLAUSIBLE_MATCH_SIMILARITY. Only meaningful for the
# w600k_r50 recognizer (buffalo_l, buffalo_m); other recognizers score differently.
R50_THRESHOLDS = {"auto-assign": 0.485, "plausible": 0.35}
INSIGHTFACE_ROOT = Path("~/.insightface").expanduser()


def ensure_insightface_pack(pack: str) -> None:
    """Download a model pack, and flatten it when the zip nests a same-named folder
    (antelopev2 does), which FaceAnalysis can't find otherwise."""
    from insightface.utils.storage import ensure_available
    pack_dir = Path(ensure_available("models", pack, root=str(INSIGHTFACE_ROOT)))
    nested = pack_dir / pack
    if not any(pack_dir.glob("*.onnx")) and nested.is_dir():
        for f in nested.iterdir():
            f.rename(pack_dir / f.name)
        nested.rmdir()


class InsightFaceBackend(Backend):
    metric = "cosine"
    threshold = 0.30  # indicative; read results at app_thresholds / the oracle point

    def __init__(self, name: str = "insightface-scrfd-arcface", pack: str = "buffalo_l",
                 det_size=((640, 640),), det_thresh: float = 0.5,
                 providers: tuple[str, ...] = ("CPUExecutionProvider",),
                 modules: tuple[str, ...] = APP_MODULES, flip: bool = False,
                 app_thresholds: dict[str, float] | None = None, quality: bool = False):
        self.name = name
        self.pack, self.det_size, self.det_thresh = pack, [tuple(s) for s in det_size], det_thresh
        self.providers, self.modules, self.flip = tuple(providers), tuple(modules), flip
        self.quality = quality
        self.app_thresholds = R50_THRESHOLDS if app_thresholds is None else app_thresholds

    @property
    def config(self) -> dict:
        """Everything that changes the output or the timing; a cache keyed on this
        recomputes when a variant's definition changes."""
        config = {"pack": self.pack, "det_size": self.det_size, "det_thresh": self.det_thresh,
                  "providers": self.providers, "modules": self.modules, "flip": self.flip}
        if self.quality:  # only present when on, so existing variants' caches stay valid
            config["quality"] = QUALITY_VERSION
        return config

    def load(self) -> None:
        from insightface.app import FaceAnalysis
        from insightface.utils import face_align
        ensure_insightface_pack(self.pack)
        self._align = face_align
        self._app = FaceAnalysis(name=self.pack, root=str(INSIGHTFACE_ROOT),
                                 providers=list(self.providers), allowed_modules=list(self.modules))
        # ctx_id < 0 makes every insightface model force CPUExecutionProvider.
        ctx_id = -1 if self.providers == ("CPUExecutionProvider",) else 0
        det_size = self.det_size[0] if len(self.det_size) == 1 else self.det_size
        self._app.prepare(ctx_id=ctx_id, det_thresh=self.det_thresh, det_size=det_size)
        self._rec = self._app.models["recognition"]

    def detect(self, rgb: np.ndarray) -> list[Box]:
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        bboxes, _ = self._app.det_model.detect(bgr, max_num=0, metric="default")
        return [Box(b[0], b[1], b[2], b[3]) for b in bboxes]

    def analyze(self, rgb: np.ndarray) -> list[Face]:
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        faces = self._app.get(bgr)
        if not self.flip:
            return [Face(Box(*f.bbox), _l2(np.asarray(f.normed_embedding, dtype=np.float32)),
                         self._quality(bgr, f) if self.quality else None) for f in faces]
        out = []
        for f in faces:
            # Flip test-time augmentation: embed the aligned crop and its mirror, average.
            aligned = self._align.norm_crop(bgr, landmark=f.kps, image_size=self._rec.input_size[0])
            feats = self._rec.get_feat([aligned, np.ascontiguousarray(aligned[:, ::-1])])
            feats = feats / np.linalg.norm(feats, axis=1, keepdims=True)
            out.append(Face(Box(*f.bbox), _l2(feats.mean(axis=0).astype(np.float32)),
                            self._quality(bgr, f) if self.quality else None))
        return out

    def _quality(self, bgr: np.ndarray, f) -> dict:
        aligned = self._align.norm_crop(bgr, landmark=f.kps, image_size=self._rec.input_size[0])
        return face_quality(f.bbox, f.kps, float(f.det_score), float(f.embedding_norm), aligned)


QUALITY_VERSION = 1


def face_quality(bbox, kps, det_score: float, embedding_norm: float, aligned_bgr: np.ndarray) -> dict:
    """Cheap per-face quality signals, all from what InsightFace already computes plus
    simple statistics of the aligned 112x112 crop the recognizer sees.
      det_score       SCRFD confidence
      min_side        smaller bbox side in source pixels
      yaw             |nose x - eye midpoint x| / eye distance (0 frontal, ~1 profile)
      eye_ratio       eye distance / bbox width (small when turned or a bad box)
      embedding_norm  ArcFace feature norm before L2 normalization
      sharpness       variance of the Laplacian of the aligned crop
      brightness      mean gray level of the aligned crop
      contrast        std of the gray level of the aligned crop
    """
    import cv2
    x1, y1, x2, y2 = (float(v) for v in bbox[:4])
    le, re, nose = np.asarray(kps[0]), np.asarray(kps[1]), np.asarray(kps[2])
    eye_dist = float(np.linalg.norm(re - le))
    gray = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return {
        "det_score": det_score,
        "min_side": min(x2 - x1, y2 - y1),
        "yaw": abs(float(nose[0]) - float(le[0] + re[0]) / 2) / max(eye_dist, 1.0),
        "eye_ratio": eye_dist / max(x2 - x1, 1.0),
        "embedding_norm": embedding_norm,
        "sharpness": float(cv2.Laplacian(gray, cv2.CV_32F).var()),
        "brightness": float(gray.mean()),
        "contrast": float(gray.std()),
    }


def insightface_experiments() -> list[InsightFaceBackend]:
    """Quality/speed variants, each compared against the app's configuration."""
    coreml = ("CoreMLExecutionProvider", "CPUExecutionProvider")
    return [
        # detector input size (the app's small/large presets) and multi-scale
        InsightFaceBackend("if-l-det320", det_size=[(320, 320)]),
        InsightFaceBackend("if-l-det960", det_size=[(960, 960)]),
        InsightFaceBackend("if-l-ms128-640", det_size=[(128, 128), (640, 640)]),
        InsightFaceBackend("if-l-ms640-960", det_size=[(640, 640), (960, 960)]),
        # lighter detector, same w600k_r50 recognizer => no re-index
        InsightFaceBackend("if-m", pack="buffalo_m"),
        # stronger recognizer (R100 / Glint360K) => would need re-index + new band
        InsightFaceBackend("if-antelopev2", pack="antelopev2", modules=("detection", "recognition"),
                           app_thresholds={}),
        # flip test-time augmentation
        InsightFaceBackend("if-l-flip", flip=True),
        # runtime-only changes
        InsightFaceBackend("if-l-coreml", providers=coreml),
        InsightFaceBackend("if-l-no-genderage", modules=("detection", "recognition")),
    ]


def quality_backend(pack: str = "buffalo_l") -> InsightFaceBackend:
    """The app's configuration plus per-face quality signals (quality_report.py,
    video_tracks.py); pack="antelopev2" swaps in the R100 recognizer."""
    if pack == "antelopev2":
        return InsightFaceBackend("if-antelopev2-quality", pack="antelopev2",
                                  modules=("detection", "recognition"), app_thresholds={}, quality=True)
    return InsightFaceBackend("if-l-quality", quality=True)


# --------------------------------------------------------------------------- #
# dlib / face_recognition: HOG detector + 128-d embedder (the current baseline)
# --------------------------------------------------------------------------- #
class DlibBackend(Backend):
    name = "dlib-hog-resnet"
    metric = "euclidean"
    threshold = -0.6  # dlib's 0.6 distance match threshold, in -distance space

    def load(self) -> None:
        import face_recognition
        self._fr = face_recognition

    def detect(self, rgb: np.ndarray) -> list[Box]:
        locs = self._fr.face_locations(rgb)
        return [Box(l, t, r, b) for (t, r, b, l) in locs]

    def analyze(self, rgb: np.ndarray) -> list[Face]:
        locs = self._fr.face_locations(rgb)
        encs = self._fr.face_encodings(rgb, locs)
        return [Face(Box(l, t, r, b), np.asarray(e)) for (t, r, b, l), e in zip(locs, encs)]


# --------------------------------------------------------------------------- #
# MediaPipe BlazeFace: detector only
# --------------------------------------------------------------------------- #
class MediaPipeBackend(Backend):
    name = "mediapipe-blazeface"
    has_embeddings = False

    def load(self) -> None:
        import mediapipe as mp
        self._fd = mp.solutions.face_detection.FaceDetection(
            model_selection=1, min_detection_confidence=0.5
        )

    def detect(self, rgb: np.ndarray) -> list[Box]:
        h, w = rgb.shape[:2]
        res = self._fd.process(rgb)
        if not res.detections:
            return []
        boxes = []
        for d in res.detections:
            rb = d.location_data.relative_bounding_box
            x1, y1 = rb.xmin * w, rb.ymin * h
            boxes.append(Box(x1, y1, x1 + rb.width * w, y1 + rb.height * h))
        return boxes

    def analyze(self, rgb: np.ndarray) -> list[Face]:
        return [Face(b, None) for b in self.detect(rgb)]


# --------------------------------------------------------------------------- #
# facenet-pytorch: MTCNN detector + FaceNet (InceptionResnetV1) embedder
# --------------------------------------------------------------------------- #
class FaceNetBackend(Backend):
    name = "facenet-mtcnn"
    metric = "cosine"
    threshold = 0.40  # indicative

    def load(self) -> None:
        import torch
        from facenet_pytorch import MTCNN, InceptionResnetV1
        self._torch = torch
        self._mtcnn = MTCNN(keep_all=True, device="cpu")
        self._resnet = InceptionResnetV1(pretrained="vggface2").eval()

    def detect(self, rgb: np.ndarray) -> list[Box]:
        boxes, _ = self._mtcnn.detect(rgb)
        return [Box(*b) for b in boxes] if boxes is not None else []

    def analyze(self, rgb: np.ndarray) -> list[Face]:
        boxes, _ = self._mtcnn.detect(rgb)
        if boxes is None:
            return []
        crops = self._mtcnn.extract(rgb, boxes, save_path=None)
        with self._torch.no_grad():
            embs = self._resnet(crops)
        return [
            Face(Box(*b), _l2(e.numpy()))
            for b, e in zip(boxes, embs)
        ]


# The default run: one representative per library (the app's InsightFace config).
DEFAULT_BACKENDS = [DlibBackend, OpenCVBackend, InsightFaceBackend, MediaPipeBackend, FaceNetBackend]
# Named groups usable in --backends alongside individual names.
GROUPS = {"insightface-experiments": lambda: [InsightFaceBackend()] + insightface_experiments()}


def _candidates(only: Optional[list[str]]) -> list[Backend]:
    defaults = [cls() for cls in DEFAULT_BACKENDS]
    if not only:
        return defaults
    pool = {b.name: b for b in defaults + insightface_experiments() + [quality_backend()]}
    out: dict[str, Backend] = {}
    for name in only:
        for b in (GROUPS[name]() if name in GROUPS else [pool[name]] if name in pool else []):
            out.setdefault(b.name, b)
        if name not in GROUPS and name not in pool:
            print(f"unknown backend {name!r}; known: {sorted(pool) + sorted(GROUPS)}")
    return list(out.values())


def build_backends(only: Optional[list[str]] = None) -> list[Backend]:
    """Instantiate + load the requested backends (default: one per library), skipping
    any whose library isn't installed (or that fails to initialize)."""
    built = []
    for backend in _candidates(only):
        try:
            backend.load()
        except Exception as e:
            print(f"skip {backend.name}: {type(e).__name__}: {e}")
            continue
        built.append(backend)
        print(f"loaded {backend.name}")
    return built

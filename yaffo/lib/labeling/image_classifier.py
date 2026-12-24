"""Zero-shot image labeling via CLIP (ViT-B/32, OpenAI weights) on onnxruntime.

Two ONNX encoders map images and label texts into a shared 512-d space; cosine
similarity (a dot product, since both are L2-normalized) scores how well a label
describes a photo. Each worker owns one `LabelModel`, which loads each encoder when it
is first used, on the CPU. The tokenizer is vendored (labeling.clip_tokenizer), so no
torch/transformers is pulled in.

The encoders come from immich's pinned ONNX export of open_clip ViT-B-32__openai
(image input [1,3,224,224] float -> [1,512]; text input [1,77] int32 -> [1,512]).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from yaffo.lib.logging_config import get_logger
from yaffo.lib.labeling.clip_tokenizer import tokenize
from yaffo.lib.model_errors import ModelLoadFailed, ModelNotInstalled

logger = get_logger(__name__, "background_tasks")

MODEL_NAME = "ViT-B-32__openai"
EMBEDDING_DIM = 512
_IMAGE_SIZE = 224
# OpenAI CLIP preprocessing constants (immich visual/preprocess_cfg.json).
_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)

_FILES = {"visual": "visual/model.onnx", "textual": "textual/model.onnx"}


# The practical range for OpenAI CLIP ViT-B/32 cosine similarity scores, mapped onto
# the 0-100 strictness slider. 0.18 is the noise floor (slider 0, high recall); 0.298
# is the ceiling (slider 100, high precision). The band is centred so the neutral
# midpoint (slider 50) lands on ~0.239 cosine — the measured sweet spot where most
# photos get their top label while weak matches are dropped.
CLIP_SIMILARITY_FLOOR = 0.18
CLIP_SIMILARITY_CEILING = 0.298


def get_clip_threshold(ui_threshold: int) -> float:
    """Maps a 0-100 strictness slider to the practical CLIP similarity range."""
    ui_threshold = max(0, min(100, ui_threshold))

    # Direct linear mapping: higher slider = higher mathematical threshold
    range_width = CLIP_SIMILARITY_CEILING - CLIP_SIMILARITY_FLOOR
    return CLIP_SIMILARITY_FLOOR + (ui_threshold / 100.0) * range_width


def _normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.clip(norms, 1e-12, None)


def _preprocess(image_rgb: np.ndarray) -> np.ndarray:
    """Resize (shortest side -> 224, bicubic), center-crop, normalize to a
    (1,3,224,224) float32 tensor — the OpenAI CLIP image pipeline."""
    img = Image.fromarray(np.ascontiguousarray(image_rgb)).convert("RGB")
    w, h = img.size
    scale = _IMAGE_SIZE / min(w, h)
    img = img.resize((round(w * scale), round(h * scale)), Image.BICUBIC)
    nw, nh = img.size
    left, top = (nw - _IMAGE_SIZE) // 2, (nh - _IMAGE_SIZE) // 2
    img = img.crop((left, top, left + _IMAGE_SIZE, top + _IMAGE_SIZE))
    arr = (np.asarray(img, dtype=np.float32) / 255.0 - _MEAN) / _STD
    return np.ascontiguousarray(arr.transpose(2, 0, 1)[None], dtype=np.float32)


class LabelModel:
    """The CLIP model. Creating one loads nothing: each encoder loads when it is first
    used. `models_dir` is the folder that models are downloaded to."""

    def __init__(self, models_dir: Path) -> None:
        self._folder = models_dir / "clip" / MODEL_NAME
        self._encoders: dict[str, Any] = {}

    @property
    def path(self) -> Path | None:
        """The model's folder, or None until all of its files are there."""
        return self._folder if all((self._folder / name).is_file() for name in _FILES.values()) else None

    def is_installed(self) -> bool:
        return self.path is not None

    def embed_image(self, image_rgb: np.ndarray) -> np.ndarray:
        """A 512-d L2-normalized CLIP embedding for one RGB (HWC uint8) image. A
        degenerate crop that yields a non-finite vector returns zeros (cosine 0, so no
        label matches) rather than poisoning the similarity math. Raises
        ModelNotInstalled or ModelLoadFailed when the model can't be used."""
        encoder = self._encoder("visual")
        pixels = _preprocess(image_rgb)
        out = np.asarray(encoder.run(None, {encoder.get_inputs()[0].name: pixels})[0][0], dtype=np.float32)
        if not np.all(np.isfinite(out)):
            return np.zeros(EMBEDDING_DIM, dtype=np.float32)
        return _normalize(out)

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        """An (N, 512) array of L2-normalized CLIP embeddings, one per label text.
        The text encoder is fixed-batch-1, so this loops (label sets are small). Raises
        like `embed_image`."""
        encoder = self._encoder("textual")
        name = encoder.get_inputs()[0].name
        tokens = tokenize(texts)
        rows = [encoder.run(None, {name: tokens[i : i + 1]})[0][0] for i in range(len(texts))]
        return _normalize(np.asarray(rows, dtype=np.float32))

    def _encoder(self, kind: str) -> Any:
        if kind not in self._encoders:
            file = self._folder / _FILES[kind]
            if not file.is_file():
                raise ModelNotInstalled(f"the CLIP {kind} encoder is not installed")
            # Imported here on purpose: the web app imports this module only to ask if the
            # model is installed. It shouldn't load ONNX Runtime, or fail to start if that
            # is broken.
            import onnxruntime as ort  # noqa: PLC0415

            logger.info(f"loading CLIP {kind} encoder '{MODEL_NAME}' (CPU)")
            try:
                self._encoders[kind] = ort.InferenceSession(str(file), providers=["CPUExecutionProvider"])
            except Exception as e:  # noqa: BLE001 - onnxruntime raises many types
                raise ModelLoadFailed(f"the CLIP {kind} encoder could not be loaded: {e}") from e
        return self._encoders[kind]

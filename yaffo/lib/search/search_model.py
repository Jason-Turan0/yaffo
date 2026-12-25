"""The model behind searching photos by description: SigLIP 2 (ViT-B/16) on ONNX Runtime.

Two encoders turn photos and phrases into vectors of the same space, so a phrase's dot
product with a photo's vector says how well it describes the photo. Workers encode photos
once and store the result (tasks/implementations/prepare_search.py); the web app encodes
what people type (media_search.py).

The encoders are immich's ONNX export of ViT-B-16-SigLIP2__webli (image input
[1,3,224,224] float -> [1,768]; text input [1,64] ids -> [1,768]).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from yaffo.lib.logging_config import get_logger
from yaffo.lib.model_errors import ModelLoadFailed, ModelNotInstalled
from yaffo.lib.search.tokenizer import PhraseTokenizer

logger = get_logger(__name__)

MODEL_NAME = "ViT-B-16-SigLIP2__webli"
EMBEDDING_DIM = 768
IMAGE_SIZE = 224
# A photo fits a phrase from this score on. Measured on hand-checked photos
# (benchmarks/labels) with phrases as people type them. A little generous: a search shows
# nothing below it, so a missing photo is worse than a wrong one at the end.
MATCH_THRESHOLD = 0.08

_VISUAL, _TEXTUAL, _TOKENIZER = "visual/model.onnx", "textual/model.onnx", "textual/tokenizer.json"
MODEL_FILES = (_VISUAL, _TEXTUAL, _TOKENIZER)
# Encoding a library takes a while; this leaves the computer usable meanwhile.
_MAX_THREADS = 4


def _unit(vector: np.ndarray) -> np.ndarray:
    """Zeros for a vector with NaN or infinity, which then matches nothing."""
    if not np.all(np.isfinite(vector)):
        return np.zeros(EMBEDDING_DIM, dtype=np.float32)
    return vector / max(float(np.linalg.norm(vector)), 1e-12)


def _pixels(image: Image.Image) -> np.ndarray:
    """The whole photo squeezed into a square, as the model was trained, not cropped."""
    square = image.convert("RGB").resize((IMAGE_SIZE, IMAGE_SIZE), Image.Resampling.BICUBIC)
    values = (np.asarray(square, dtype=np.float32) / 255 - 0.5) / 0.5
    return np.ascontiguousarray(values.transpose(2, 0, 1)[None])


class SearchModel:
    """Creating one loads nothing: each encoder loads when it is first used. `models_dir`
    is the folder that models are downloaded to. Encoding raises ModelNotInstalled or
    ModelLoadFailed when the model can't be used."""

    def __init__(self, models_dir: Path) -> None:
        self._folder = models_dir / "siglip2" / MODEL_NAME
        self._encoders: dict[str, Any] = {}
        self._tokenizer: PhraseTokenizer | None = None

    @property
    def path(self) -> Path | None:
        """The model's folder, or None until all of its files are there."""
        return self._folder if all((self._folder / name).is_file() for name in MODEL_FILES) else None

    def is_installed(self) -> bool:
        return self.path is not None

    def embed_image(self, image: Image.Image) -> np.ndarray:
        """The unit vector of an upright photo."""
        return self._run(_VISUAL, _pixels(image))

    def embed_phrase(self, phrase: str) -> np.ndarray:
        """The unit vector of a phrase."""
        encoder = self._encoder(_TEXTUAL)
        if self._tokenizer is None:
            self._tokenizer = PhraseTokenizer(self._folder / _TOKENIZER)
        tokens = self._tokenizer.encode(phrase)
        if encoder.get_inputs()[0].type == "tensor(int32)":
            tokens = tokens.astype(np.int32)
        return self._run(_TEXTUAL, tokens)

    def unload(self) -> None:
        """Free the encoders' memory. They load again when next used."""
        self._encoders.clear()
        self._tokenizer = None

    def _run(self, file: str, value: np.ndarray) -> np.ndarray:
        encoder = self._encoder(file)
        return _unit(np.asarray(encoder.run(None, {encoder.get_inputs()[0].name: value})[0][0], dtype=np.float32))

    def _encoder(self, file: str) -> Any:
        if file not in self._encoders:
            if not self.is_installed():
                raise ModelNotInstalled("the photo search model is not installed")
            # Imported here on purpose: the app must start even when ONNX Runtime is broken.
            import onnxruntime as ort  # noqa: PLC0415

            logger.info("loading %s of '%s' (CPU)", file, MODEL_NAME)
            options = ort.SessionOptions()
            options.intra_op_num_threads = min(_MAX_THREADS, os.cpu_count() or 1)
            try:
                self._encoders[file] = ort.InferenceSession(
                    str(self._folder / file), options, providers=["CPUExecutionProvider"])
            except Exception as e:  # noqa: BLE001 - onnxruntime raises many types
                raise ModelLoadFailed(f"the photo search model could not be loaded: {e}") from e
        return self._encoders[file]

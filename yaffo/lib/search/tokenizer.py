"""Turns a search phrase into the token ids SigLIP 2's text encoder takes.

The model comes with a Hugging Face `tokenizer.json`: byte-pair merges over a 256,000-word
vocabulary. This reads just the parts that file uses, so the app doesn't need the
`tokenizers` package and the network client it brings along.
"""
from __future__ import annotations

import json
import string
from pathlib import Path

import numpy as np

TOKEN_COUNT = 64  # the encoder's fixed input length
_PAD, _EOS, _UNKNOWN = 0, 1, 3
_SPACE = "\u2581"
_DROP_PUNCTUATION = str.maketrans("", "", string.punctuation)


def clean_phrase(text: str) -> str:
    """A phrase the way the model was trained on them: lower case, single spaces and no
    punctuation. Empty when nothing is left to search for."""
    return " ".join(text.translate(_DROP_PUNCTUATION).lower().split())


class PhraseTokenizer:
    def __init__(self, file: Path) -> None:
        model = json.loads(file.read_text(encoding="utf-8"))["model"]
        self._ids: dict[str, int] = model["vocab"]
        self._ranks = {(left, right): rank for rank, (left, right) in enumerate(model["merges"])}

    def encode(self, phrase: str) -> np.ndarray:
        """`phrase` as one row of TOKEN_COUNT ids, cut off when it is longer."""
        ids = [id_ for piece in self._merge(clean_phrase(phrase).replace(" ", _SPACE)) for id_ in self._piece_ids(piece)]
        ids = [*ids[:TOKEN_COUNT - 1], _EOS]
        return np.array([ids + [_PAD] * (TOKEN_COUNT - len(ids))], dtype=np.int64)

    def _merge(self, text: str) -> list[str]:
        """Join neighboring pieces, always the pair that ranks first, until none ranks."""
        pieces = list(text)
        while len(pieces) > 1:
            unranked = len(self._ranks)
            rank, at = min((self._ranks.get(pair, unranked), i) for i, pair in enumerate(zip(pieces, pieces[1:])))
            if rank == unranked:
                break
            pieces[at:at + 2] = [pieces[at] + pieces[at + 1]]
        return pieces

    def _piece_ids(self, piece: str) -> list[int]:
        """A character outside the vocabulary becomes its UTF-8 bytes."""
        if piece in self._ids:
            return [self._ids[piece]]
        return [self._ids.get(f"<0x{byte:02X}>", _UNKNOWN) for byte in piece.encode("utf-8")]

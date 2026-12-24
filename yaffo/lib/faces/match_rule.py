"""Whether a face looks enough like someone to be assigned to them automatically.

The auto-assign automation applies this to one face at a time, and its settings preview
to arrays of faces, so what the preview promises is what the automation does.
"""
from typing import NamedTuple

import numpy as np

from yaffo.lib.common import MEDIA_TYPE_PHOTO, MEDIA_TYPE_VIDEO
from yaffo.lib.faces.face_analysis import MODEL_NAME as FACE_MODEL_NAME

# How far ahead of the next person the best match must be, in cosine similarity, for it
# to be a clear winner. Measured per face model, like the bands in similarity.py.
# buffalo_l (2026-12-24, hand-labeled photos, threshold 40): 81% of family faces assigned
# correctly and 5 to the wrong person, against 74% and 9 when any second person over the
# threshold left the face unassigned. A smaller lead assigns a few more faces but brings
# those mistakes back.
CLEAR_WINNER_MARGINS: dict[str, float] = {
    "buffalo_l": 0.10,
}
CLEAR_WINNER_MARGIN = CLEAR_WINNER_MARGINS[FACE_MODEL_NAME]

# A face scoring under this against everyone looks like nobody known, so auto-ignore may
# hide it. Video faces are blurrier and score lower even for family, hence the lower bar.
# buffalo_l (2026-12-24, hand labels): 78% of non-family photo faces and 1.1% of family
# fall under 0.15; in videos, 35% and 1.1% under 0.10.
NOBODY_KNOWN_CUTOFFS: dict[str, dict[str, float]] = {
    "buffalo_l": {MEDIA_TYPE_PHOTO: 0.15, MEDIA_TYPE_VIDEO: 0.10},
}

type Scores = float | np.ndarray


class MatchDecision(NamedTuple):
    """Booleans, or arrays of them, matching the scores given. Neither is set for a face
    that isn't close enough to anyone."""
    assign: bool | np.ndarray
    unclear: bool | np.ndarray


def decide_match(
    best: Scores, runner_up: Scores, threshold: float, *, always_use_best: bool = False,
) -> MatchDecision:
    """Decide from a face's best score and the next person's (-inf when there is no
    other person). The runner-up counts even when it is under the threshold itself:
    two near-equal scores are a toss-up on either side of it."""
    close_enough = np.greater_equal(best, threshold)
    clear = np.greater_equal(np.subtract(best, runner_up), CLEAR_WINNER_MARGIN) | always_use_best
    return MatchDecision(assign=close_enough & clear, unclear=close_enough & ~clear)


def looks_like_nobody_known(best: float, media_type: str) -> bool:
    """Whether a face's best score against everyone known is low enough to ignore it."""
    return best < NOBODY_KNOWN_CUTOFFS[FACE_MODEL_NAME][media_type]

"""The auto-assign rule: close enough, and clearly closer than to anyone else."""
import numpy as np
import pytest

from yaffo.lib.faces.match_rule import CLEAR_WINNER_MARGIN, decide_match

pytestmark = pytest.mark.unit

THRESHOLD = 0.4


@pytest.mark.parametrize("best, runner_up, expected", [
    (0.70, 0.45, (True, False)),  # both pass, but one is clearly ahead
    (0.70, 0.65, (False, True)),
    (0.41, 0.39, (False, True)),  # a near tie across the threshold
    (0.39, 0.10, (False, False)),
    (0.45, float("-inf"), (True, False)),  # only one person to compare with
])
def test_decides_from_the_best_score_and_the_runner_up(best, runner_up, expected):
    assert decide_match(best, runner_up, THRESHOLD) == expected


def test_can_always_use_the_best_match():
    assert decide_match(0.70, 0.69, THRESHOLD, always_use_best=True) == (True, False)
    assert decide_match(0.39, 0.10, THRESHOLD, always_use_best=True) == (False, False)


def test_a_higher_threshold_never_assigns_more():
    rng = np.random.default_rng(3)
    best = rng.uniform(0, 1, 500)
    runner_up = best - rng.uniform(0, 3 * CLEAR_WINNER_MARGIN, 500)
    assigned = [decide_match(best, runner_up, step / 20).assign.sum() for step in range(21)]
    assert assigned == sorted(assigned, reverse=True)

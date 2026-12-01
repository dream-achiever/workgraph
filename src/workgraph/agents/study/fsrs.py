# SPDX-License-Identifier: Apache-2.0
"""FSRS-5: when to see a question again so you still remember it (ADR-0093 §1).

The Free Spaced Repetition Scheduler models each item's memory with two
numbers: *stability* S (days until recall probability falls to 90%) and
*difficulty* D (1 easy .. 10 hard). After every graded attempt (1 Again,
2 Hard, 3 Good, 4 Easy) both are updated, and the next review is set for the
day recall is expected to drop to the desired retention (default 0.9).

Pure Python, no ``py-fsrs`` dependency. Formulas and the 19 default weights
are FSRS-5 as published in the open-spaced-repetition wiki ("The Algorithm",
github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm): FSRS-5
section for D0, the difficulty update and same-day stability; FSRS-4.5 for
R(t,S) and the interval; FSRS v4 for S0, recall and forget stability. The
post-lapse cap ``min(S'f, S)`` (a lapse never makes memory stronger) follows
the reference implementations, not the wiki's FSRS-5 section.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

W: tuple[float, ...] = (
    0.40255,
    1.18385,
    3.173,
    15.69105,
    7.1949,
    0.5345,
    1.4604,
    0.0046,
    1.54575,
    0.1192,
    1.01925,
    1.9395,
    0.11,
    0.29605,
    2.2698,
    0.2315,
    2.9898,
    0.51655,
    0.6621,
)
DECAY = -0.5
FACTOR = 19 / 81
RETENTION = 0.9
AGAIN, HARD, GOOD, EASY = 1, 2, 3, 4
S_MIN = 0.01
MAX_DAYS = 36500


@dataclass
class State:
    stability: float
    difficulty: float


def retrievability(t: float, s: float) -> float:
    """Probability of recall ``t`` days after the last review."""
    return float((1 + FACTOR * max(0.0, t) / max(s, S_MIN)) ** DECAY)


def interval(s: float, r: float = RETENTION) -> float:
    """Days until recall probability falls to ``r`` (equals S at r = 0.9)."""
    return float(s / FACTOR * (r ** (1 / DECAY) - 1))


def interval_days(s: float, r: float = RETENTION) -> int:
    """The interval as whole days, at least one."""
    return max(1, min(MAX_DAYS, round(interval(s, r))))


def _clamp_d(d: float) -> float:
    return min(10.0, max(1.0, d))


def init_stability(g: int) -> float:
    return W[g - 1]


def init_difficulty(g: int, clamp: bool = True) -> float:
    d = W[4] - math.exp(W[5] * (g - 1)) + 1
    return _clamp_d(d) if clamp else d


def next_difficulty(d: float, g: int) -> float:
    """Linear damping towards 10, then mean reversion to D0(Easy) by w7."""
    delta = -W[6] * (g - 3)
    damped = d + delta * (10 - d) / 9
    return _clamp_d(W[7] * init_difficulty(EASY, clamp=False) + (1 - W[7]) * damped)


def recall_stability(d: float, s: float, r: float, g: int) -> float:
    hard = W[15] if g == HARD else 1.0
    easy = W[16] if g == EASY else 1.0
    return float(s) * float(
        math.exp(W[8])
        * (11 - d)
        * s ** -W[9]
        * (math.exp(W[10] * (1 - r)) - 1)
        * hard
        * easy
        + 1
    )


def forget_stability(d: float, s: float, r: float) -> float:
    sf = W[11] * d ** -W[12] * ((s + 1) ** W[13] - 1) * math.exp(W[14] * (1 - r))
    return float(min(sf, s))


def short_term_stability(s: float, g: int) -> float:
    """A second attempt on the same day."""
    return s * math.exp(W[17] * (g - 3 + W[18]))


def first(g: int) -> State:
    """The state after the very first attempt of a new item."""
    return State(init_stability(g), init_difficulty(g))


def review(state: State, g: int, elapsed_days: float) -> State:
    """The state after an attempt ``elapsed_days`` after the last review."""
    if g not in (AGAIN, HARD, GOOD, EASY):
        raise ValueError(f"grade {g}: 1 Again, 2 Hard, 3 Good or 4 Easy")
    d, s = state.difficulty, state.stability
    if elapsed_days < 1:
        new_s = short_term_stability(s, g)
    else:
        r = retrievability(elapsed_days, s)
        new_s = (
            forget_stability(d, s, r) if g == AGAIN else recall_stability(d, s, r, g)
        )
    return State(max(S_MIN, new_s), next_difficulty(d, g))


def grade_of_score(score: float) -> int:
    """A 0-10 quiz score as a grade: <4 Again, <6 Hard, <8.5 Good, else Easy."""
    if score < 4:
        return AGAIN
    if score < 6:
        return HARD
    if score < 8.5:
        return GOOD
    return EASY


RATING_GRADES = {"missed": AGAIN, "shaky": HARD, "got": GOOD}

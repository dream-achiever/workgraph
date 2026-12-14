# SPDX-License-Identifier: Apache-2.0
"""A scheduled step's own time limit, as seen from inside the step.

The runner stops a step at its ``timeout_s`` (exit 124). A step that only
knows its own constants cannot tell how long it really has: the limit is
stored in ``~/.agents/schedule.json`` and can differ from the code. The
runner therefore puts the wall-clock stop time in ``DEADLINE_ENV`` (epoch
seconds), and a step that does optional or resumable work asks
:func:`seconds_left` before starting it, so it stops cleanly and saves its
progress instead of being killed mid-way (study-sites, 2026-12-14: a daily
audit longer than the whole step limit was killed 8 runs in a row and never
saved that it had started).
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping

DEADLINE_ENV = "WORKGRAPH_STEP_DEADLINE"


def stamp(timeout_s: float, now: Callable[[], float] = time.time) -> str:
    """The value the runner puts in ``DEADLINE_ENV`` for a step."""
    return f"{now() + float(timeout_s):.0f}"


def seconds_left(
    env: Mapping[str, str] | None = None, now: Callable[[], float] = time.time
) -> float | None:
    """Seconds until the scheduler stops this step; None when not run by
    the scheduler (a command typed by hand has no limit)."""
    raw = (os.environ if env is None else env).get(DEADLINE_ENV, "")
    try:
        return float(raw) - now()
    except ValueError:
        return None

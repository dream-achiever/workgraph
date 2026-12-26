# SPDX-License-Identifier: Apache-2.0
"""Does the score prove it? (ADR-0113)

Two rules of a closed loop, both computed from recorded numbers:

* **An idea with a target metric is done only when the metric rose.** The
  band of the metric's runs is frozen when the developer accepts the idea.
  Once the evidence checks pass, the mean of the runs after that day must
  leave the band on the good side; fewer than :data:`MIN_AFTER` runs is
  "not measured yet", never a pass. When it did not rise the report asks which
  was wrong, the idea or the implementation; nothing is reverted by itself.
* **The reviewer's score ranks ideas only once it agrees with the developer**
  on :data:`MIN_DECISIONS` accepted or rejected ideas.
"""

from __future__ import annotations

import datetime as dt
import statistics
from typing import Any

from workgraph.agents.evolve.store import TRACKED
from workgraph.agents.hub import metrics

MIN_AFTER = 3  # runs after the change before its effect is read
MIN_DECISIONS = 8  # developer decisions before the reviewer may rank ideas
MIN_AGREEMENT = 0.75
GOOD_VALUE = 4  # the reviewer's "worth doing", of 5


def _values(rows: list[dict[str, Any]], target: dict[str, Any]) -> list[Any]:
    """``(day, value, higher)`` of the target's runs, oldest first."""
    out = []
    for r in rows:
        if (r.get("feature"), r.get("metric")) != (
            target.get("feature"),
            target.get("metric"),
        ):
            continue
        try:
            row = (str(r["at"]), float(r["value"]), bool(r.get("higher", True)))
        except (KeyError, TypeError, ValueError):
            continue
        out.append(row)
    return sorted(out)


def target(rows: list[dict[str, Any]], spec: str) -> dict[str, Any]:
    """``FEATURE:METRIC`` with the band of its last runs, frozen now."""
    feature, sep, metric = spec.partition(":")
    if not sep or not feature or not metric:
        raise ValueError(f"--metric {spec!r}: use FEATURE:METRIC")
    found = _values(rows, {"feature": feature, "metric": metric})
    if len(found) < metrics.MIN_HISTORY:
        raise ValueError(
            f"--metric {spec}: {len(found)} run(s) recorded, {metrics.MIN_HISTORY} "
            "needed for a baseline; see `workgraph agents improve status`"
        )
    mean, band = metrics.band_of([v for _, v, _ in found][-metrics.WINDOW :])
    return {
        "feature": feature,
        "metric": metric,
        "higher": found[-1][2],
        "mean": round(mean, 4),
        "band": round(band, 4),
    }


def outcome(
    idea: dict[str, Any], rows: list[dict[str, Any]], today: dt.date
) -> tuple[str, str] | None:
    """The target metric as one more check: ``pass``, ``fail`` or ``unknown``
    with a plain reason; None for an idea without a target.

    ``idea["changed_on"]`` is the day its evidence checks first all passed."""
    t = idea.get("target")
    if not isinstance(t, dict):
        return None
    name = f"metric {t['feature']}:{t['metric']}"
    since = str(idea.get("changed_on") or "")
    if not since:
        return "unknown", f"{name}: read once the evidence checks pass"
    after = [v for at, v, _ in _values(rows, t) if at[:10] > since]
    if len(after) < MIN_AFTER:
        return "unknown", (
            f"{name}: not measured yet ({len(after)} of {MIN_AFTER} runs "
            f"after {since})"
        )
    now = statistics.mean(after[-metrics.WINDOW :])
    gain = now - t["mean"] if t["higher"] else t["mean"] - now
    text = f"{name}: {now:.4g} after, {t['mean']} ± {t['band']} before"
    if gain > t["band"]:
        return "pass", text
    return "fail", (text + "; not better: was the idea wrong, or the implementation?")


def agreement(ideas: dict[str, Any]) -> tuple[int, int]:
    """(decisions where reviewer and developer agree, decisions compared)."""
    same = n = 0
    for i in ideas.values():
        status = i.get("status") if isinstance(i, dict) else None
        if status != "rejected" and status not in TRACKED:
            continue
        try:
            value = int((i.get("review") or {}).get("value") or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        if value:
            n += 1
            same += (value >= GOOD_VALUE) == (status != "rejected")
    return same, n


def reviewer_ranks(ideas: dict[str, Any]) -> bool:
    same, n = agreement(ideas)
    return n >= MIN_DECISIONS and same / n >= MIN_AGREEMENT


def agreement_line(ideas: dict[str, Any]) -> str:
    """How far the reviewer's score can be trusted ("" before any decision)."""
    same, n = agreement(ideas)
    if not n:
        return ""
    line = f"The reviewer agreed with you on {same} of {n} decision(s)"
    if n < MIN_DECISIONS:
        return line + (f"; its score stays advisory until {MIN_DECISIONS} are decided.")
    if reviewer_ranks(ideas):
        return line + ", so ideas are ranked by its score."
    return line + f" (below {MIN_AGREEMENT:.0%}), so its score stays advisory."

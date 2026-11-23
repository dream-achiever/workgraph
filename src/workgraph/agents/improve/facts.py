# SPDX-License-Identifier: Apache-2.0
"""Feature facts for the evolve loop (ADR-0080): text lines, no model.

Each line is something a feature, its dependents or a cross feature lacks,
found from the repo's own graph. Evolve numbers them ``F1``, ``F2``... and
an idea that improves a feature must cite one.
"""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

from workgraph.agents.improve import graph as graphmod
from workgraph.agents.improve import units

PER_KIND = {"untested": 3, "cross": 3, "hidden": 2, "changed": 3}


def changed_units(g: graphmod.FeatureGraph, since: dt.datetime) -> dict[str, int]:
    """Units changed since ``since`` and in how many commits."""
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(g.layout.repo),
                "log",
                "--no-merges",
                f"--since={since.strftime('%Y-%m-%d')}",
                "--name-only",
                "--format=format:@@",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    counts: dict[str, int] = {}
    for commit in out.split("@@"):
        hit = {
            u
            for line in commit.split()
            if line.endswith(".py")
            and (u := units.unit_of(g.layout, g.layout.repo / line)) in g.units
        }
        for u in hit:
            counts[u] = counts.get(u, 0) + 1
    return counts


def repo_facts(repo: Path, now: dt.datetime) -> list[str]:
    repo = repo.expanduser().resolve()
    g = graphmod.build(repo)
    if g is None:
        return []
    name = repo.name
    gaps = g.gaps()
    out: list[str] = []
    for ut in gaps["untested"][: PER_KIND["untested"]]:
        out.append(
            f"{name}: feature {ut['unit']} has no test file "
            f"({ut['lines']} lines, {ut['dependents']} direct dependents)"
        )
    for cu in gaps["cross_untested"][: PER_KIND["cross"]]:
        us = ", ".join(cu["units"])
        out.append(
            f"{name}: cross feature on shared data {cu['data']} ({us}): "
            "no test covers two of them together"
        )
    for hl in gaps["hidden_links"][: PER_KIND["hidden"]]:
        a, b = hl["units"]
        out.append(
            f"{name}: {a} and {b} changed together in {hl['commits']} commits "
            "with no import or shared data between them (hidden dependency)"
        )
    changed = changed_units(g, now - dt.timedelta(days=7))
    ranked = sorted(changed, key=lambda u: -len(g.dependents(u, 1)))
    for u in ranked[: PER_KIND["changed"]]:
        direct = sorted(g.dependents(u, 1))
        if not direct:
            continue
        untested = [d for d in direct if not g.units[d].tests]
        out.append(
            f"{name}: feature {u} changed in {changed[u]} commits this week; "
            f"direct dependents {', '.join(direct[:8])}"
            + (f" (no tests: {', '.join(untested)})" if untested else "")
        )
    return out

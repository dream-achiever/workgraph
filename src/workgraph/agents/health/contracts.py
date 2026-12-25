# SPDX-License-Identifier: Apache-2.0
"""Health causes from the run history's own proof (ADR-0104).

* an ``incomplete`` run (its steps passed, a declared output did not): one
  cause per broken output, named ``output-missing``, ``output-stale`` or
  ``output-invalid``, with the exact path and reason;
* a ``deferred`` run whose reason is empty or not in :data:`SKIP_REASONS`
  (``skip-reason-unknown``): a skip must always say why;
* an input a job ``expects`` missing on ``MISSING_INPUT_RUNS`` runs in a row
  (``input-missing``);
* an output contract still broken now, as ``schedule status`` checks it
  (:func:`still_broken`): a sighting at this health run, so the issue opens
  or stays open while the output is broken, whatever closed it before.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.health.causes import Cause
from workgraph.agents.health.evidence import Run
from workgraph.agents.health.issues import Found, issue_id
from workgraph.agents.schedule import contracts as job_contracts
from workgraph.agents.schedule import remedies

# the first word of a deferral (``<kind>: <why>``): a precondition kind of
# schedule/conditions.py, or a hold the dispatcher records
SKIP_REASONS = frozenset(
    {
        "network",
        "route",
        "host",
        "command",
        "ac-power",
        "not-low-power",
        "idle-minutes",
        "office-hours",
        "model-hours",
        "quiet-hours",
        "requires-unmet",
        "deferred",
    }
)
SKIP_UNKNOWN = "skip-reason-unknown"
INPUT_MISSING = "input-missing"
MISSING_INPUT_RUNS = 3  # runs in a row with the same input missing


def skip_kind(reason: str) -> str:
    """The known kind of one deferral reason, ``""`` when unknown or empty."""
    kind = reason.split(":", 1)[0].strip().lower()
    return kind if kind in SKIP_REASONS else ""


def offline(log: str) -> bool:
    """The run's own output says the network failed (the built-in ``network``
    remedies row: DNS, unreachable, timed out)."""
    return any(
        row["name"] == "network" and remedies._row_hits(row, log)
        for row in remedies.BUILTIN
    )


def incomplete(runs: Iterable[Run]) -> list[Cause]:
    """One cause per broken output. A run whose log shows the network failed
    is ``environment`` (career-presence 2026-12-25 03:04: a wake with a route
    but no DNS left the preview stale). ``also``: the grid cell's text for the
    same output (``checks.daily_job``), so the two are one issue."""
    out = []
    for r in runs:
        if r.status != "incomplete":
            continue
        net = offline(r.log)
        for b in r.contract:
            cause = str(b.get("cause") or "output-missing")
            out.append(
                Cause(
                    r.start.date(),
                    r.start,
                    r.job,
                    cause,
                    f"{b.get('path')}: {b.get('why')}",
                    run=True,
                    type="environment" if net else "",
                    also=f"{b.get('cause')}: {b.get('path')}",
                )
            )
    return out


def still_broken(
    paths: HubPaths,
    jobs: Mapping[str, Any],
    state: Mapping[str, Any],
    found: list[Found],
    now: dt.datetime,
) -> list[Found]:
    """Each output ``schedule status`` shows as ``contract BROKEN`` is seen
    again at ``now``. Health otherwise knew of it only from the one
    incomplete run, so a fix marked by hand, ``QUIET_DAYS`` without a run or
    a run outside the window hid an output that is still broken
    (career-presence d9a37d, 2026-12-25: marked fixed at 12:58 while the
    preview stayed stale). The run's own issue (same id) gets the sighting and
    keeps its type; an output broken with no such run (deleted after an ok
    run, run aged out) is a new one. A disabled job owes no output; a failed
    last run is already an issue of its own."""
    by_id = {f.id: f for f in found}
    out: list[Found] = []
    for name, job in sorted(jobs.items()):
        js = state.get(name)
        if not job.enabled or not isinstance(js, dict):
            continue
        if js.get("last_status") == "failed":
            continue
        try:
            broken = job_contracts.broken_since_last_run(job, js, home=paths.home)
        except (OSError, ValueError):
            continue  # an unreadable stamp or contract: schedule says so
        for b in broken or []:
            text = f"{b.path}: {b.why}"
            f = by_id.get(issue_id(name, b.cause, text))
            if f is not None:
                f.last = max(f.last, now)
                continue
            log = f"~/Library/Logs/workgraph/jobs/{name}.log"
            out.append(Found(name, b.cause, text, 1, now, now, log, run=True))
    return out


def unknown_skips(runs: Iterable[Run]) -> list[Cause]:
    out = []
    for r in runs:
        if r.status != "deferred":
            continue
        bad = [d for d in r.deferred if not skip_kind(d)]
        if r.deferred and not bad:
            continue
        why = (
            "deferred without a reason"
            if not r.deferred
            else f"deferred for an unknown reason: {bad[0][:160]}"
        )
        out.append(Cause(r.start.date(), r.start, r.job, SKIP_UNKNOWN, why))
    return out


def missing_inputs(runs: Iterable[Run]) -> list[Cause]:
    """One cause per (job, input) missing on the last ``MISSING_INPUT_RUNS``
    or more runs in a row (a run without the gap ends the streak)."""
    streak: dict[tuple[str, str], list[Run]] = {}
    out: list[Cause] = []

    def close(key: tuple[str, str]) -> None:
        got = streak.pop(key, [])
        if len(got) >= MISSING_INPUT_RUNS:
            last = got[-1]
            out.append(
                Cause(
                    last.start.date(),
                    last.start,
                    key[0],
                    INPUT_MISSING,
                    f"{key[1]} ({len(got)} runs in a row)",
                )
            )

    for r in sorted(runs, key=lambda r: r.start):
        if r.status == "deferred":
            continue  # nothing ran, nothing was looked for
        now = {(r.job, g) for g in r.gaps}
        for key in [k for k in streak if k[0] == r.job and k not in now]:
            close(key)
        for key in now:
            streak.setdefault(key, []).append(r)
    for key in list(streak):
        close(key)
    return out


def all_causes(runs: list[Run]) -> list[Cause]:
    return incomplete(runs) + unknown_skips(runs) + missing_inputs(runs)

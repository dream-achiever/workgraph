# SPDX-License-Identifier: Apache-2.0
"""A complete check for every scheduled job without its own (ADR-0104 §5).

A feature that declares ``[[complete]]`` in its ``feature.toml`` (study,
career-leads, brief, health) is judged by that check. Every other scheduled
job, workgraph's own or personal, is judged by its output contract, checked
at its last run's end, as ``schedule status`` does:

* disabled -> ``skipped (disabled)``;
* last run deferred for a known reason -> ``skipped (<kind>: ...)``; an
  unknown or empty reason -> ``incomplete``;
* no output contract, never ran, last run failed, or a broken output ->
  ``incomplete`` with the exact gap (a missing contract names the command
  that sets one);
* else ``complete``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.health.contracts import skip_kind
from workgraph.agents.hub.complete import Verdict, complete, incomplete, skipped
from workgraph.agents.schedule import contract, contracts
from workgraph.agents.schedule.model import Job, load_jobs, load_state

NO_CONTRACT = (
    "no output contract "
    "(set one: workgraph agents schedule contract {name} --writes PATH)"
)


def verdict(paths: HubPaths, job: Job, js: dict[str, Any]) -> Verdict:
    name = job.name
    if not job.enabled:
        return skipped(name, "disabled")
    status = str(js.get("last_status") or "")
    if status == "deferred":
        why = str(js.get("last_skip_reason") or "")
        kind = skip_kind(why)
        if kind:
            return skipped(name, why[:160])
        return incomplete(
            name,
            (
                f"deferred for an unknown reason: {why[:160]}"
                if why
                else "deferred without a reason"
            ),
        )
    outs = contracts.outputs(job)
    if not outs:
        return incomplete(name, NO_CONTRACT.format(name=name))
    when = js.get("last_end") or js.get("last_start")
    if not status or not when:
        return incomplete(name, "never ran")
    if status == "failed":
        return incomplete(name, f"last run failed (exit {js.get('last_exit', '?')})")
    broken = contract.verify(outs, clock.parse(str(when)), home=paths.home)
    if broken:
        more = f" (+{len(broken) - 1})" if len(broken) > 1 else ""
        return incomplete(name, broken[0].line() + more)
    return complete(name)


def run_all(paths: HubPaths, covered: Iterable[str] = ()) -> list[Verdict]:
    """One verdict per scheduled job whose name has no dedicated check."""
    skip = set(covered)
    try:
        jobs = load_jobs(paths)
        state = load_state(paths)["jobs"]
    except (OSError, ValueError):
        return []
    return [
        verdict(paths, jobs[n], state.get(n, {})) for n in sorted(jobs) if n not in skip
    ]

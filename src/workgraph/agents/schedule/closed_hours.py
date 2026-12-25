# SPDX-License-Identifier: Apache-2.0
"""A model job held back by closed model hours: one ``model-hours`` deferral
per day and reason in the run history and state (``runner._run_due`` calls
:func:`note`), so status and health show today's reason."""

from __future__ import annotations

import datetime as dt

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule.model import Job, load_state, save_state
from workgraph.agents.schedule.runner import RunReport, _append_history, state_lock

MODELS_CLOSED = "model-hours"  # a known skip kind (health.contracts.SKIP_REASONS)


def why_closed(paths: HubPaths, now: dt.datetime) -> str:
    """Why the model hours are closed at ``now``: the day off (work-from-home
    day, holiday) or the hours with their next opening. Not
    ``model_hours.closed_reason``: that one is empty outside the hours for a
    process not marked background, and the dispatcher's check is not."""
    from workgraph.agents.hub import model_hours as hours

    if why := hours.day_off(paths, now.date()):
        return why
    h = hours.load_safe(paths)
    nxt = hours.next_open(paths, now, h)
    when = f"; next {hours.opening(nxt, now)}" if nxt else ""
    return f"outside model hours ({h.label()}{when})"


def note(paths: HubPaths, job: Job, why: str, now: dt.datetime) -> RunReport | None:
    """Record that a due model job did not start because the model hours are
    closed: a ``deferred`` history row and the state's ``last_skip_reason`` /
    ``last_skip_at``, so status and health show today's reason, not an old
    one (an ac-power deferral of 2026-12-08 still shown on 2026-12-25 after
    three closed days). Once per day and reason: the tick runs every 5
    minutes. ``last_deferred`` is not set: the due logic (wait for the hours,
    then catch the missed slot up) stays as it was. The job's report file
    keeps its last real run."""
    reason = f"{MODELS_CLOSED}: {why_closed(paths, now)}"
    key = f"{now.date().isoformat()}|{reason}"
    stamp = now.isoformat(timespec="seconds")
    with state_lock(paths):
        state = load_state(paths)
        js = state["jobs"].setdefault(job.name, {})
        if js.get("models_closed_note") == key:
            return None
        js["models_closed_note"] = key
        js["last_skip_reason"] = reason
        js["last_skip_at"] = stamp
        save_state(paths, state)
    report = RunReport(job.name, "deferred", stamp, why, deferred=[reason])
    _append_history(paths, report)
    return report

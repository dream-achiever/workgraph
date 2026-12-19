# SPDX-License-Identifier: Apache-2.0
"""Self-repair of the automation itself (ADR-0091).

``repair`` keeps the profile's inputs healthy; this module keeps the daily
``career-presence`` job alive. It reads local files only (no GitHub call),
so a watcher such as ``evolve`` can run it every day without network noise.

* job missing (and not removed by you): reinstalled
* job command outdated after an upgrade: steps rewritten, your times kept
* job turned off, scheduler not loaded, no success for days, last run
  failed: reported with the command that fixes it (a developer choice)
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import store
from workgraph.agents.career.presence import repair, settings
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule.model import Job, load_jobs, load_state, save_jobs

STALE_DAYS = 3  # a daily job with no success for this long needs a look
Dispatcher = Callable[[HubPaths], dict[str, Any]]


@dataclass
class Watch:
    repairs: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def state_path(paths: HubPaths) -> Path:
    return settings.presence_dir(paths) / "state.json"


def set_removed(paths: HubPaths, removed: bool) -> None:
    """Remember that you removed the job, so it is never put back."""
    data = store.read_obj(state_path(paths))
    data["job_removed"] = removed
    store.write_obj(state_path(paths), data)


def _dispatcher(paths: HubPaths) -> dict[str, Any]:
    from workgraph.agents.schedule import launchd

    return launchd.status(paths)


def _argv(job: Job) -> list[list[str]]:
    return [list(s.argv) for s in job.steps]


def _job(paths: HubPaths, want: Job, out: Watch) -> Job | None:
    jobs = load_jobs(paths)
    have = jobs.get(want.name)
    if have is None:
        if store.read_obj(state_path(paths)).get("job_removed"):
            return None
        jobs[want.name] = want
        save_jobs(paths, jobs)
        out.repairs.append(f"daily job {want.name} was missing: installed it again")
        return want
    if _argv(have) != _argv(want) or have.requires != want.requires:
        have.steps = want.steps
        have.requires = want.requires
        have.once_per_day_after_success = True
        save_jobs(paths, jobs)
        out.repairs.append(f"daily job {want.name} ran an old command: updated it")
    return have


def _age(stamp: str | None, now: dt.datetime) -> float | None:
    try:
        return (now - dt.datetime.fromisoformat(str(stamp))).total_seconds() / 86400
    except ValueError:
        return None


def check(
    paths: HubPaths,
    want: Job,
    now: dt.datetime | None = None,
    dispatcher: Dispatcher | None = None,
) -> Watch:
    out = Watch()
    now = now or clock.local()
    job = _job(paths, want, out)
    if job is None:
        return out  # you removed it: nothing to watch
    fix = "workgraph agents career presence schedule install"
    if not job.enabled:
        out.problems.append(f"daily job {want.name} is turned off: {fix}")
    try:
        disp = (dispatcher or _dispatcher)(paths)
    except (OSError, RuntimeError) as exc:
        disp = {"installed": False, "loaded": False, "error": str(exc)}
    if not (disp.get("installed") and disp.get("loaded")):
        out.problems.append(
            "the job scheduler is not running, so no daily job runs: "
            "workgraph agents schedule install"
        )
    st = (load_state(paths).get("jobs") or {}).get(want.name) or {}
    since = st.get("last_success")
    age = _age(since, now) if since else None
    if st.get("last_status") == "failed":
        logs = f"workgraph agents schedule logs {want.name}"
        out.problems.append(f"last run of {want.name} failed: {logs}")
    if since and age is not None and age >= STALE_DAYS:
        out.problems.append(
            f"no successful run of {want.name} since {str(since)[:10]} "
            f"({int(age)} days): workgraph agents schedule status"
        )
    for line in out.repairs:
        repair.log(paths, {"op": "watch", "detail": line})
    if out.repairs:
        repair.record_repairs(paths, out.repairs)
    return out

# SPDX-License-Identifier: Apache-2.0
"""Is the scheduler, and every interval job, still running?

A job that fails leaves a row in the history; a job that stops running
leaves nothing, so the checks that read failures cannot see it. Two facts
are read from the history instead:

* **stopped**: an interval job (``every`` minutes, no ``at`` time) had no
  run after its deadline (last run's end + ``max(2 x every, STOP_MIN)``
  minutes), while ``SIBLINGS`` or more interval runs of other jobs of its
  lane started after it, spread over at least that same limit. Interval
  runs ("every N min") come from regular ticks with the lane free, so this
  is hours of ticks without the job. A catch-up tick after wake (the job's
  turn comes minutes later) and a dark wake (the tick is cut short) are not
  "stopped", and a sleeping Mac starts nothing. Model jobs and quiet-hours
  jobs are left out: they wait without a row. Manual runs are not ticks.
* **silent**: no job at all started for ``SILENT_MIN`` minutes, although an
  interval job of at most ``SILENT_EVERY_MAX`` minutes exists and the Mac
  has been awake that long (its last wake or boot). Told only at a session
  start, which proves the Mac is awake now; the dispatcher cannot report
  its own silence.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterator

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.health.evidence import Run
from workgraph.agents.schedule.model import DAYS, Job

STOP_MIN = 120  # minutes; shorter gaps are a long run of a sibling job
SIBLINGS = 2  # other interval runs after the deadline that prove ticks ran
SILENT_MIN = 180  # minutes with no start at all while awake
SILENT_EVERY_MAX = 60  # only interval jobs this often make silence a fault
LOOK_BACK = dt.timedelta(hours=26)
_SEC = re.compile(r"sec = (\d+)")
BACK = re.compile(r", back at \d\d-\d\d \d\d:\d\d$")  # stopped(): the job ran again


def _watched(job: Job) -> bool:
    return (
        job.enabled
        and job.every_minutes > 0
        and not job.at
        and not job.models
        and not job.quiet_hours
    )


_EVERY = re.compile(r"^every (\d+) min")


def _every(run: Run, job: Job) -> int:
    """The interval in force at ``run``: its reason says it ("every 1440
    min" before a job went hourly); else the job's interval now."""
    m = _EVERY.match(run.reason)
    return int(m[1]) if m else job.every_minutes


def _gaps(
    runs: list[Run], jobs: dict[str, Job], day: dt.date | None, open_only: bool
) -> Iterator[tuple[str, Job, Run, list[dt.datetime], dt.datetime | None]]:
    """(name, job, last run, sibling starts after the deadline, next own
    start) for the first stop of each watched job."""
    ticks = [r for r in runs if r.reason != "manual"]
    for name, job in sorted(jobs.items()):
        if not _watched(job):
            continue
        mine = sorted((r for r in ticks if r.job == name), key=lambda r: r.start)
        if not mine:
            continue  # not set up yet, or older than the history read
        lane = [
            r.start
            for r in ticks
            if r.job != name
            and r.reason.startswith("every ")
            and r.job in jobs
            and jobs[r.job].lane == job.lane
        ]
        for i, last in enumerate(mine):
            nxt = mine[i + 1].start if i + 1 < len(mine) else None
            if open_only and nxt is not None:
                continue
            limit = dt.timedelta(minutes=max(2 * _every(last, job), STOP_MIN))
            deadline = last.finish + limit
            late = sorted(t for t in lane if t > deadline and (nxt is None or t < nxt))
            if day is not None:
                late = [t for t in late if t.date() == day]
            if len(late) >= SIBLINGS and late[-1] - late[0] >= limit:
                yield name, job, last, late, nxt
                break  # one stop per job


def stopped(
    runs: list[Run],
    jobs: dict[str, Job],
    day: dt.date | None = None,
    open_only: bool = False,
) -> list[str]:
    """One line per interval job that stopped running (on ``day`` if given:
    the ticks that prove it started that day; ``open_only``: not running
    again yet)."""
    return [line for line, _ in stops(runs, jobs, day, open_only)]


def stops(
    runs: list[Run],
    jobs: dict[str, Job],
    day: dt.date | None = None,
    open_only: bool = False,
) -> list[tuple[str, dt.datetime | None]]:
    """``stopped`` lines with when the job ran again (None: not yet)."""
    out = []
    for name, job, last, late, nxt in _gaps(runs, jobs, day, open_only):
        back = f", back at {nxt:%m-%d %H:%M}" if nxt else ""
        out.append(
            (
                f"{name} stopped running (every {job.every_minutes} min): no run "
                f"after {last.start:%m-%d %H:%M} while {len(late)} other job "
                f"run(s) started, the last at {late[-1]:%m-%d %H:%M}{back}",
                nxt,
            )
        )
    return out


def silent(
    runs: list[Run],
    jobs: dict[str, Job],
    now: dt.datetime,
    awake: dt.datetime | None,
) -> str:
    """The scheduler started nothing for ``SILENT_MIN`` minutes while the Mac
    was awake (``awake``: when it last woke or booted; None: unknown, say
    nothing)."""
    if awake is None or now - awake < dt.timedelta(minutes=SILENT_MIN):
        return ""  # just woke: the first tick may still be on its way
    if not any(
        j.enabled and 0 < j.every_minutes <= SILENT_EVERY_MAX for j in jobs.values()
    ):
        return ""
    ticks = [r.start for r in runs if r.reason != "manual"]
    if not ticks:
        return ""  # nothing to compare with (new setup, or history unreadable)
    last = max(ticks)
    if now - last < dt.timedelta(minutes=SILENT_MIN):
        return ""
    return (
        f"the scheduler started no job since {last:%m-%d %H:%M} "
        "(`workgraph agents schedule status`)"
    )


# ------------------------------------------------------------- never ran
NEVER_FACTOR = 2  # no run within this many intervals of being set up


def interval(job: Job) -> dt.timedelta | None:
    """The longest wait between two of the job's slots; None for a job that
    only runs on an event or a file change."""
    if job.every_minutes and not job.at:
        return dt.timedelta(minutes=job.every_minutes)
    if not job.at:
        return None
    days = sorted({DAYS.index(d) for d in job.days} or range(7))
    gaps = [(b - a) % 7 or 7 for a, b in zip(days, [*days[1:], days[0]], strict=True)]
    return dt.timedelta(days=max(gaps))


def never_ran(
    jobs: dict[str, Job],
    state: dict[str, dict[str, object]],
    first_seen: dict[str, dt.datetime],
    now: dt.datetime,
) -> list[tuple[str, dt.datetime, dt.timedelta]]:
    """(name, set up, interval) of each enabled job with no run at all
    ``NEVER_FACTOR`` intervals after health first saw it set up. A disabled
    job is never one (it waits for the developer on purpose)."""
    out = []
    for name, job in sorted(jobs.items()):
        every = interval(job)
        seen = first_seen.get(name)
        if not job.enabled or every is None or seen is None:
            continue
        if (state.get(name) or {}).get("last_start"):
            continue
        if now - seen >= NEVER_FACTOR * every:
            out.append((name, seen, every))
    return out


def awake_since() -> dt.datetime | None:
    """When the Mac last woke or booted (macOS ``kern.waketime`` /
    ``kern.boottime``); None elsewhere or when unknown."""
    import subprocess

    found = []
    for key in ("kern.waketime", "kern.boottime"):
        try:
            out = subprocess.run(
                ["/usr/sbin/sysctl", "-n", key],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        m = _SEC.search(out)
        if m and int(m[1]) > 0:
            found.append(clock.local_at(int(m[1])))
    return max(found) if found else None


def session_lines(paths: HubPaths, now: dt.datetime | None = None) -> list[str]:
    """Short lines for the session-start block; a session starting means
    the Mac is awake, so ``silent`` may be told here."""
    from workgraph.agents.health.evidence import load_runs
    from workgraph.agents.schedule.model import load_jobs

    now = now or clock.local()
    jobs = load_jobs(paths)
    if not jobs:
        return []
    runs = load_runs(paths, now - LOOK_BACK)
    quiet = silent(runs, jobs, now, awake_since())
    if quiet:
        return [quiet]
    names = [g[0] for g in _gaps(runs, jobs, None, open_only=True)]
    if not names:
        return []
    return [
        f"{len(names)} interval job(s) stopped running: {', '.join(names)} "
        "(`workgraph agents schedule status NAME`)"
    ]

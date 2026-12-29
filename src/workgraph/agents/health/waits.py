# SPDX-License-Identifier: Apache-2.0
"""Scheduler facts per day: lock waits, jobs that never ran, and runs held
back for the network while the network was in fact up.

Jobs run one at a time under one lock. A job due at a slot that starts late
waited for whatever held the lock between its slot and its start.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from workgraph.agents.health.evidence import Block, Run
from workgraph.agents.schedule.model import DAYS, Job

WAIT_MIN = dt.timedelta(minutes=45)  # shorter waits are normal
ONLINE_NEAR = dt.timedelta(minutes=3)  # a network job ran this close by


@dataclass
class Wait:
    job: str
    due: dt.datetime
    started: dt.datetime
    blocker: str
    held_from: dt.datetime
    held_to: dt.datetime
    awake_s: float = 0.0  # the blocker's run time while the Mac was awake

    @property
    def length(self) -> dt.timedelta:
        wall = min(self.held_to, self.started) - max(self.held_from, self.due)
        # time asleep inside the window is not a wait for the lock
        return min(wall, dt.timedelta(seconds=self.awake_s)) if self.awake_s else wall

    def text(self) -> str:
        return (
            f"{self.job} waited {span(self.length)} behind {self.blocker} "
            f"({max(self.held_from, self.due):%H:%M}-{self.held_to:%H:%M}; "
            f"due {self.due:%H:%M}, started {self.started:%H:%M})"
        )


def span(d: dt.timedelta) -> str:
    mins = int(d.total_seconds() // 60)
    return f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{mins} min"


def _due(run: Run, job: Job | None, runs: list[Run]) -> dt.datetime | None:
    """The slot this run was late for: the earliest ``at`` slot of its day
    after the job's previous real attempt."""
    if job is None or not job.at or not run.reason.startswith("slot "):
        return None
    if "caught up" in run.reason:  # a missed day caught up in model hours
        return None
    prev = max(
        (
            r.start
            for r in runs
            if r.job == run.job and r.status != "deferred" and r.start < run.start
        ),
        default=None,
    )
    for t in sorted(job.at):
        hh, mm = (int(x) for x in t.split(":"))
        slot = run.start.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot <= run.start and (prev is None or slot > prev):
            return slot
    return None


def lock_waits(runs: list[Run], jobs: dict[str, Job]) -> list[Wait]:
    """Runs that started ``WAIT_MIN`` or more late because another job held
    the lock; the longest blocker of each run."""
    out = []
    ran = [r for r in runs if r.status != "deferred"]
    first: dict[str, dt.datetime] = {}
    for r in runs:  # a deferred row also shows the job existed
        first[r.job] = min(first.get(r.job, r.start), r.start)
    for r in ran:
        if r.start == first[r.job]:
            # the job's first row in the history read: its slots before it
            # may predate the job (adopted 2026-12-15 22:58, first run 23:08
            # "caught up" 09:00), so no lock wait can be told from it
            continue
        due = _due(r, jobs.get(r.job), runs)
        if due is None:
            continue
        best: Wait | None = None
        for b in ran:
            if b.job == r.job or b.start >= r.start or b.finish <= due:
                continue
            w = Wait(r.job, due, r.start, b.job, b.start, b.finish, b.seconds)
            if w.length >= WAIT_MIN and (best is None or w.length > best.length):
                best = w
        if best:
            out.append(best)
    return out


def _slot_day(job: Job, day: dt.date) -> bool:
    return bool(job.at) and (not job.days or DAYS[day.weekday()] in job.days)


LATE = dt.timedelta(hours=2)  # a job this long after it could run is missed


def _awake(on_day: list[Run], slot: dt.datetime, now: dt.datetime) -> dt.datetime:
    """When a job first really ran after ``slot``. A deferred run is no proof:
    a sleeping Mac wakes for seconds, offline, all night (2026-12-29: held at
    00:08..06:32, first run at 08:22). None ran yet: ``now``."""
    ran = (r.start for r in on_day if r.start >= slot and r.status != "deferred")
    return min(ran, default=now)


def never_ran(
    runs: list[Run],
    jobs: dict[str, Job],
    day: dt.date,
    now: dt.datetime,
    office: bool,
    skip: tuple[str, ...] = (),
) -> list[str]:
    """Enabled jobs with a slot on ``day`` that never ran that day while the
    Mac was on (any job ran after the first slot)."""
    out = []
    on_day = [r for r in runs if r.start.date() == day]
    for name, job in sorted(jobs.items()):
        if name in skip or not job.enabled or not _slot_day(job, day):
            continue
        if not any(r.job == name and r.start.date() <= day for r in runs):
            continue  # set up after this day
        if job.models and not office:
            continue  # model jobs wait for an office day
        first = min(job.at)
        hh, mm = (int(x) for x in first.split(":"))
        slot = dt.datetime.combine(day, dt.time(hh, mm))
        if now < slot + LATE:
            continue  # not late yet
        if not any(r.start >= slot for r in on_day):
            continue  # the Mac was off or asleep after the slot
        if day == now.date() and now < _awake(on_day, slot, now) + LATE:
            continue  # just back: the jobs that waited still run one by one
        mine = [r for r in on_day if r.job == name]
        if any(r.status != "deferred" for r in mine):
            continue
        reasons = {d for r in mine for d in r.deferred}
        if any(d.startswith("host:") for d in reasons):
            continue  # waits for a host you reach only sometimes (VPN)
        if mine:
            why = "; ".join(sorted(reasons))[:160]
            out.append(f"{name} was held back all day ({why})")
        else:
            out.append(f"{name} never ran (slot {first})")
    return out


def _network(reasons: list[str]) -> bool:
    """Held for the internet itself; a ``host:`` check (often behind a VPN)
    can fail while the internet works, so it does not count."""
    # "no default route" is the route table itself: offline at that moment.
    # "(it failed for that)" is the runner's OFFLINE_BLOCKER: the step itself
    # failed on the network and no public host answered, so the Mac was
    # offline then, even if another job got through a minute later (a DNS
    # outage right after wake, 2026-12-17 06:50, a skill-sync job).
    return any(
        d.startswith("network")
        and "no default route" not in d
        and "no DNS answer" not in d
        and "(it failed for that)" not in d
        for d in reasons
    )


def held_while_online(
    runs: list[Run], blocks: list[Block], jobs: dict[str, Job], day: dt.date
) -> list[str]:
    """Deferrals for the network while, within ``ONLINE_NEAR``, a job that
    needs the network ran or a log shows a push."""
    needs_net = {n for n, j in jobs.items() if "network" in j.requires}
    online = [
        r.start
        for r in runs
        if r.job in needs_net
        and r.status in ("ok", "review", "incomplete")
        and r.start.date() == day
    ]
    online += [b.at for b in blocks if b.at.date() == day and "pushed)" in b.body]
    out = []
    for r in runs:
        if r.start.date() != day or r.status != "deferred":
            continue
        if not _network(r.deferred):
            continue
        near = [t for t in online if abs(t - r.start) <= ONLINE_NEAR]
        if near:
            out.append(
                f"{r.job} held back at {r.start:%H:%M} ({r.deferred[0][:60]}) "
                f"while the network worked at {min(near):%H:%M}"
            )
    return out

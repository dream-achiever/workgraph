# SPDX-License-Identifier: Apache-2.0
"""Phase 1: did each daily feature produce its real result on each day?

One :class:`Cell` per feature and day: ``pass``, ``fail``, ``skip`` (not
due: weekend, a work-from-home day, the Mac off) or ``pending`` (today, not
over yet). A cell's ``why`` says what was found; ``notes`` add evidence.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from workgraph.agents.context import HubPaths
from workgraph.agents.health import liveness, waits
from workgraph.agents.health.evidence import Block, Run
from workgraph.agents.hub import feature_hooks
from workgraph.agents.schedule.model import Job

FEATURES = (
    "study-pack",
    "job-leads",
    "site-index",
    "career-coding",
    "career-presence",
    "scheduler",
)
LEADS_SOURCE_ERRORS_MAX = 3  # failing sources tolerated on one day's list
WRITER_BUSY = "a pack is being written in the background"
_READ = re.compile(r"^(?:\[[\d:]+\] )?site \S+: read (\d+),", re.M)
_WROTE_STAMP = re.compile(r"^\[(\d\d:\d\d:\d\d)\]", re.M)


@dataclass
class Cell:
    feature: str
    day: dt.date
    status: str  # pass | fail | skip | pending
    why: str = ""
    notes: list[str] = field(default_factory=list)
    back: dt.datetime | None = None  # ``why`` is over since (a stopped job back)
    by_run: bool = False  # the run's own issue covers it (an incomplete run)


@dataclass
class Ctx:
    paths: HubPaths
    now: dt.datetime
    runs: list[Run]
    blocks: list[Block]
    jobs: dict[str, Job]
    office: Callable[[dt.date], str]  # "" = office day, else why not
    close: dt.time | None  # model hours end (None: any time)
    gate: dict[str, list[str]]  # pack dir name -> failed gate checks
    waits: list[waits.Wait] = field(default_factory=list)

    def runs_on(self, day: dt.date, job: str = "") -> list[Run]:
        return [
            r for r in self.runs if r.start.date() == day and (not job or r.job == job)
        ]

    def blocks_on(self, day: dt.date, job: str = "") -> list[Block]:
        return [
            b for b in self.blocks if b.at.date() == day and (not job or b.job == job)
        ]

    def first_run(self, job: str) -> dt.date | None:
        """The first day the job appears in the history read (``None``:
        never): days before it were before the job was set up."""
        return min((r.start.date() for r in self.runs if r.job == job), default=None)

    def mac_on(self, day: dt.date) -> bool:
        return bool(self.runs_on(day)) or bool(self.blocks_on(day))


def _hhmm(t: dt.datetime) -> str:
    return f"{t:%H:%M}"


def _failed_runs(ctx: Ctx, day: dt.date, job: str) -> list[str]:
    return [
        f"{job} failed at {_hhmm(r.start)} (exit {r.exit})"
        for r in ctx.runs_on(day, job)
        if r.status == "failed"
    ]


# ---------------------------------------------------------------- study pack
def _pack_dir(paths: HubPaths, day: dt.date) -> Path | None:
    folder = paths.agents_dir / "study" / "packs"
    found = sorted(folder.glob(f"{day.isoformat()}-*/pack.json"))
    return found[-1].parent if found else None


def _wrote_at(ctx: Ctx, day: dt.date) -> dt.datetime | None:
    """When the writer logged ``<day>: wrote`` (its last stamp before it)."""
    for b in ctx.blocks:
        if b.job != "generate":
            continue
        head, sep, _ = b.body.partition(f"{day.isoformat()}: wrote ")
        if not sep:
            continue
        stamps = _WROTE_STAMP.findall(head)
        if stamps:
            t = dt.time.fromisoformat(stamps[-1])
            at = dt.datetime.combine(b.at.date(), t)
            return at if at >= b.at else at + dt.timedelta(days=1)
    return None


def _why_no_pack(ctx: Ctx, day: dt.date) -> list[str]:
    notes = []
    busy = [b for b in ctx.blocks_on(day, "study") if WRITER_BUSY in b.body]
    for b in busy[:1]:
        m = re.search(r"\[(\d\d:\d\d):\d\d\] " + WRITER_BUSY, b.body)
        notes.append(
            f"the writer was busy at {m[1] if m else _hhmm(b.at)}: "
            "another pack was being written (a rebuild held it)"
        )
    for r in ctx.runs_on(day, "office-queue"):
        blk = [b for b in ctx.blocks_on(day, "office-queue") if b.at == r.end]
        rebuild = any("study rebuild" in b.body for b in blk)
        if rebuild or r.exit == 124:  # 124: timed out before it printed a line
            what = "ran `study rebuild`" if rebuild else "held the lock"
            notes.append(
                f"office-queue {what} {_hhmm(r.start)}-{_hhmm(r.finish)} "
                f"(exit {r.exit}{': timed out' if r.exit == 124 else ''})"
            )
    notes += [
        w.text() for w in ctx.waits if w.job == "study" and w.started.date() == day
    ]
    if ctx.close:
        notes.append(f"model hours closed at {ctx.close:%H:%M} with no pack written")
    return notes


def study_pack(ctx: Ctx, day: dt.date) -> Cell:
    off = ctx.office(day)
    if off:
        return Cell("study-pack", day, "skip", off)
    pack = _pack_dir(ctx.paths, day)
    closed = ctx.close is None or ctx.now.time() >= ctx.close
    if pack is None:
        if day == ctx.now.date() and not closed:
            return Cell("study-pack", day, "pending", "not written yet")
        return Cell("study-pack", day, "fail", "no pack", _why_no_pack(ctx, day))
    bad = ctx.gate.get(pack.name, [])
    if bad:
        return Cell("study-pack", day, "fail", "gate failed: " + ", ".join(bad))
    wrote = _wrote_at(ctx, day)
    if wrote and ctx.close and wrote.time() > ctx.close and wrote.date() == day:
        return Cell(
            "study-pack",
            day,
            "fail",
            f"finished {_hhmm(wrote)}, after model hours closed {ctx.close:%H:%M}",
        )
    return Cell("study-pack", day, "pass", "pack written, gate passed")


# ----------------------------------------------------------------- job leads
def job_leads(ctx: Ctx, day: dt.date) -> Cell:
    leads_dir = feature_hooks.load("career.leads.config").leads_dir
    from workgraph.agents.hub.study_config import read_obj

    # a model job: not due on a weekend or work-from-home day (ADR-0089); the
    # 2026-12-04 and 12-07 "missing" lists were WFH days the logs record
    off = ctx.office(day)
    folder = leads_dir(ctx.paths)
    if day.weekday() >= 5 or (off and not (folder / f"{day}.md").is_file()):
        return Cell("job-leads", day, "skip", off)
    fails = _failed_runs(ctx, day, "career-leads")
    if not (folder / f"{day.isoformat()}.md").is_file():
        closed = ctx.close is None or ctx.now.time() >= ctx.close
        if day == ctx.now.date() and not closed:
            return Cell("job-leads", day, "pending", "not made yet", fails)
        return Cell("job-leads", day, "fail", "no leads list", fails)
    status = read_obj(folder / f"{day.isoformat()}.json").get("status") or {}
    errors = sorted(k for k, v in status.items() if str(v).startswith("error"))
    # a board that answers 404/410 for the whole board is its own issue
    # (boards-not-found, you decide each one); it does not fail the list too
    # (2026-12-20..22: 10 gone boards made every day's list "fail")
    boards = feature_hooks.load("career.leads.boards")
    gone = [
        k for k in errors if boards.is_board(k) and boards.gone_code(str(status[k]))
    ]
    errors = [k for k in errors if k not in gone]
    if len(errors) > LEADS_SOURCE_ERRORS_MAX:
        return Cell(
            "job-leads",
            day,
            "fail",
            f"{len(errors)} sources failed (limit {LEADS_SOURCE_ERRORS_MAX}): "
            + ", ".join(errors[:6]),
            fails,
        )
    why = "list made" + (f"; {len(errors)} source(s) failed" if errors else "")
    if gone:
        why += f"; {len(gone)} board(s) not found (issue boards-not-found)"
    return Cell("job-leads", day, "pass", why, fails)


# ---------------------------------------------------------------- site index
def site_index(ctx: Ctx, day: dt.date) -> Cell:
    if day == ctx.now.date():
        since = ctx.now - dt.timedelta(hours=24)
        blocks = [b for b in ctx.blocks if b.at >= since]
        runs = [r for r in ctx.runs if r.start >= since and r.job == "study-sites"]
    else:
        blocks, runs = ctx.blocks_on(day), ctx.runs_on(day, "study-sites")
    online = [r for r in runs if r.status != "deferred"]
    read = sum(int(n) for b in blocks for n in _READ.findall(b.body))
    if read:
        return Cell("site-index", day, "pass", f"{read} pages read")
    if not online:
        return Cell("site-index", day, "skip", "offline or the Mac was off")
    if not any(r.end for r in online):  # older runs kept no log to count from
        return Cell("site-index", day, "skip", "no log kept for these runs")
    return Cell(
        "site-index", day, "fail", f"0 pages read in {len(online)} online run(s)"
    )


# ----------------------------------------------------------- career jobs
def daily_job(ctx: Ctx, day: dt.date, job: str) -> Cell:
    first = ctx.first_run(job)
    if first is None or day < first:
        return Cell(job, day, "skip", "not set up yet")
    mine = ctx.runs_on(day, job)
    good = [r for r in mine if r.status in ("ok", "review")]
    half = [r for r in mine if r.status == "incomplete" and r.contract]
    if half and not good:  # ran, but left a declared output broken (ADR-0104)
        b = half[-1].contract[0]
        return Cell(job, day, "fail", f"{b.get('cause')}: {b.get('path')}", by_run=True)
    if good:
        return Cell(job, day, "pass", f"ran at {_hhmm(good[0].start)}")
    fails = _failed_runs(ctx, day, job)
    if not ctx.mac_on(day):
        return Cell(job, day, "skip", "the Mac was off")
    if day == ctx.now.date() and not fails:
        return Cell(job, day, "pending", "not run yet")
    if fails:
        return Cell(job, day, "fail", fails[-1], fails)
    held = sorted({d for r in mine for d in r.deferred})
    if held and all(d.startswith("model-hours") for d in held) and ctx.office(day):
        # a model job on a day with no model hours is not due, as the pack is
        # (career-coding on Sat 2026-12-26 was an open defect)
        return Cell(job, day, "skip", ctx.office(day))
    why = "held back: " + "; ".join(held)[:120] if held else "never ran"
    return Cell(job, day, "fail", why)


# ----------------------------------------------------------------- scheduler
OWN_ROWS = ("study", "career-leads", "career-coding", "career-presence")


def scheduler(ctx: Ctx, day: dt.date) -> Cell:
    if not ctx.mac_on(day):
        return Cell("scheduler", day, "skip", "the Mac was off")
    notes = [w.text() for w in ctx.waits if w.started.date() == day]
    notes += waits.never_ran(
        ctx.runs, ctx.jobs, day, ctx.now, not ctx.office(day), OWN_ROWS
    )
    notes += waits.held_while_online(ctx.runs, ctx.blocks, ctx.jobs, day)
    stops = liveness.stops(ctx.runs, ctx.jobs, day)
    notes += [line for line, _ in stops]
    if notes:
        back = dict(stops).get(notes[0])  # the first note is a job back now
        return Cell("scheduler", day, "fail", notes[0], notes, back=back)
    return Cell("scheduler", day, "pass", "no long waits or misses")


def run_all(ctx: Ctx, days: list[dt.date]) -> list[Cell]:
    ctx.waits = waits.lock_waits(ctx.runs, ctx.jobs)
    cells = []
    for day in days:
        cells += [
            study_pack(ctx, day),
            job_leads(ctx, day),
            site_index(ctx, day),
            daily_job(ctx, day, "career-coding"),
            daily_job(ctx, day, "career-presence"),
            scheduler(ctx, day),
        ]
    return cells

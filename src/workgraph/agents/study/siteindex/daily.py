"""Site index progress per day, with the root cause of a short day.

``study site status`` showed totals only: a day that read 400 pages instead
of 6,000 looked the same as a good one, and finding out why meant reading
the scheduler history, the job log and ``pmset`` by hand (2026-12-15: the
index ran about once an hour because another job held the queue, and the
Mac was offline 9 hours). This module puts it in one table, built only from
what is already on disk, so it also works for days before it existed:

- each site's index: pages read, failed (by kind) and healed by a retry,
  by the day they were last read (``pages.fetched``);
- the scheduler history: the job's runs (ok, killed at the time limit,
  held back offline) and the hours with no run, told apart as offline,
  held up by other jobs, or the Mac asleep;
- the job log: why each site's slice stopped, sites that were unreachable,
  sign-ins that timed out, the daily page limit.

Each cause says who fixes it: ``auto`` (workgraph repairs it on its own,
24x7) or ``you`` (the one step only the person can do, with the exact
setting or command). No model and no network.
"""

from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from workgraph import clock
from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store

JOB = "study-sites"  # siteindex_run.JOB (not imported: that module is heavy)
DAYS = 7  # days shown by default
EVERY_MIN = 10  # siteindex_run.JOB_EVERY
GAP_MIN = 20  # minutes with no run after the last one ended that count as idle
IDLE_MIN_H = 0.5  # idle hours below this are not a cause
SHORT_SHARE = 0.5  # a day under half the median of the days before is short
HELD_SHARE = 0.5  # other jobs ran this share of an idle stretch: they held it

_SITE = re.compile(
    r"^site (\S+): read (\d+), skipped (\d+), failed (\d+)[^(;]*(?:\(([^)]*)\))?",
    re.M,
)
_UNREACHABLE = re.compile(r"^site (\S+): unreachable;", re.M)
_SIGNIN_TIMEOUT = re.compile(r"^site (\S+): auto sign-in: timeout", re.M)

# who fixes each run-level cause, and how
FIX: dict[str, tuple[str, str]] = {
    "offline": (
        "auto",
        "runs wait for the internet and start again on the next network change",
    ),
    "asleep": (
        "you",
        "the Mac slept or was off; runs start again on wake by themselves. To "
        "index while on mains power: System Settings > Battery > Options > "
        "Prevent automatic sleeping on power adapter when the display is off",
    ),
    "held": (
        "auto",
        "the site index runs in its own schedule lane (lane 'sites'); "
        "`workgraph agents sync` keeps the installed job in step with the code",
    ),
    "killed": (
        "auto",
        "the next run goes on where it stopped, and each part (crawl, doctor, "
        "sign-in) checks the time left; if most runs still stop, the step "
        "that ran long is in ~/Library/Logs/workgraph/jobs/study-sites.log",
    ),
    "failed": (
        "auto",
        "the scheduler retries the job; the error is in "
        "~/Library/Logs/workgraph/jobs/study-sites.log",
    ),
    "limit": (
        "you",
        "the daily page limit was reached: raise it with `workgraph agents "
        "study config --site-pages-per-day N` (0 = no limit)",
    ),
    "unreachable": (
        "auto",
        "an unreachable site is tried again next run, and rests 1-16 days "
        "after 3 failed days; the daily alive check drops dead ones "
        "(never during a network outage; sites it left out by a network "
        "error are re-checked hourly)",
    ),
    "signin": (
        "auto",
        "your session is checked again on a later run; a site you are not "
        "signed in to waits in `workgraph agents study site signin --queue`",
    ),
}


@dataclass
class Day:
    """One day of the site index (all sites, or one when ``host`` is set)."""

    day: str
    read: int = 0
    failed: dict[str, int] = field(default_factory=dict)
    healed: int = 0
    runs: Counter[str] = field(default_factory=Counter)  # ok killed failed offline
    run_hours: float = 0.0
    idle: dict[str, float] = field(default_factory=dict)  # offline held asleep
    held_by: dict[str, float] = field(default_factory=dict)  # job -> hours
    stops: Counter[str] = field(default_factory=Counter)  # slice stop reasons
    slices: int = 0
    unreachable: set[str] = field(default_factory=set)
    signin_timeouts: set[str] = field(default_factory=set)
    limit: bool = False
    short: bool = False  # far under the days before (``SHORT_SHARE``)

    @property
    def failed_total(self) -> int:
        return sum(self.failed.values())


# ------------------------------------------------------------------ pages
READ_WAIT_S = 2.0  # a read waits this long for an index another job writes


def _counts(paths: HubPaths, h: str, since: str) -> list[Any]:
    """One site's (day, status, retry, n) rows from ``since`` on, kept in
    ``plan_cache`` until its index changes (the ``status`` table before this
    one reads the same 1,300 indexes)."""
    from workgraph.agents.study.siteindex import plan_cache

    key = plan_cache.key_of(("daily",), "days")
    got = plan_cache.rows(paths, h, "days", key, lambda: _count_days(paths, h))
    return [r for r in got if str(r[0]) >= since]


def _count_days(paths: HubPaths, h: str) -> list[Any]:
    """Every day of :func:`_counts`, read only: no schema write
    and a short wait. ``store.connect`` ran its schema script on every index
    and waited 30 s on each one the other site job was writing, so this
    report alone ran a ``study-sites`` step past 900 s (2026-12-16 16:14)."""

    p = store.db_path(paths, h)
    if not p.is_file():
        return []
    con = _state.connect(p, readonly=True, timeout_s=READ_WAIT_S)
    try:
        return [
            list(r)
            for r in con.execute(
                "SELECT substr(fetched,1,10), status, via='retry', COUNT(*) "
                "FROM pages WHERE fetched>'' GROUP BY 1, 2, 3"
            )
        ]
    finally:
        con.close()


def _pages(
    paths: HubPaths, since: str, host: str, late: Callable[[], bool] = lambda: False
) -> dict[str, Day]:
    """Pages read, failed and healed per day, from every site's index;
    TimeoutError once ``late()`` (half the sites would read as a bad day)."""
    from workgraph.agents.study.siteindex.query import NOT_FAILED

    out: dict[str, Day] = {}
    for h in store.hosts(paths):
        if host and host not in h:
            continue
        if late():
            raise TimeoutError("progress per day: out of time")
        try:
            rows = _counts(paths, h, since)
        except Exception:  # c) one unreadable index never hides the others
            from workgraph import report

            report.exception(
                "study-sites",
                "count pages per day",
                handled=report.Handled.ISOLATE,
                site=h,
            )
            continue
        for day, status, retry, n in rows:
            d = out.setdefault(day, Day(day))
            if status == "ok":
                d.read += n
                d.healed += n if retry else 0
            elif status not in NOT_FAILED:
                d.failed[status] = d.failed.get(status, 0) + n
    return out


# ------------------------------------------------------------------- runs
def _overlap(a: dt.datetime, b: dt.datetime, c: dt.datetime, d: dt.datetime) -> float:
    return max(0.0, (min(b, d) - max(a, c)).total_seconds())


def _idle(d: Day, runs: list[Any], start: dt.datetime, end: dt.datetime) -> None:
    """Hours of the day with no site run, told apart: offline (the job was
    held back for no network), held (other jobs ran meanwhile) or asleep
    (nothing ran at all: the Mac slept or was off)."""
    mine = [r for r in runs if r.job == JOB and r.status != "deferred"]
    busy = sorted((r.start, r.finish + dt.timedelta(minutes=GAP_MIN)) for r in mine)
    gaps: list[tuple[dt.datetime, dt.datetime]] = []
    at = start
    for a, b in busy:
        if b <= at:
            continue
        if a > at and (a - at).total_seconds() >= 60:
            gaps.append((at, min(a, end)))
        at = max(at, b)
        if at >= end:
            break
    if at < end:
        gaps.append((at, end))
    offline = [
        r.start
        for r in runs
        if r.job == JOB
        and r.status == "deferred"
        and any("network" in x for x in r.deferred)
    ]
    others = [r for r in runs if r.job != JOB and r.status != "deferred"]
    for a, b in gaps:
        if b <= a:
            continue
        hours = (b - a).total_seconds() / 3600
        if any(a <= t < b for t in offline):
            kind = "offline"
        else:
            used = {r.job: _overlap(a, b, r.start, r.finish) / 3600 for r in others}
            used = {j: h for j, h in used.items() if h > 0}
            # a few seconds of jobs on a dark wake is a sleeping Mac, not a
            # busy queue: held only when other jobs filled most of the stretch
            held = sum(used.values()) >= HELD_SHARE * hours
            kind = "held" if held else "asleep"
            for j, h in used.items() if held else ():
                d.held_by[j] = d.held_by.get(j, 0.0) + h
        d.idle[kind] = d.idle.get(kind, 0.0) + hours


def _runs(
    paths: HubPaths, days: dict[str, Day], first: dt.date, now: dt.datetime
) -> None:
    from workgraph.agents.health import evidence

    since = dt.datetime.combine(first - dt.timedelta(days=1), dt.time())
    try:
        runs = evidence.load_runs(paths, since)
    except Exception:  # c) no history: pages still show; recorded
        from workgraph import report

        report.exception("study-sites", "read the job history")
        return
    if not runs:
        return
    known = min(r.start for r in runs).date()  # older history was trimmed
    for r in runs:
        d = days.get(r.start.date().isoformat())
        if d is None or r.job != JOB:
            continue
        if r.status == "deferred":
            d.runs["offline"] += 1
            continue
        killed = "timed out" in r.tail or r.remedy == "timed-out"
        d.runs["ok" if r.status == "ok" else "killed" if killed else "failed"] += 1
        d.run_hours += r.seconds / 3600
    for key, d in days.items():
        start = dt.datetime.combine(dt.date.fromisoformat(key), dt.time())
        end = min(start + dt.timedelta(days=1), now)
        if end > start and start.date() > known:
            _idle(d, runs, start, end)


def _log(paths: HubPaths, days: dict[str, Day], first: dt.date, host: str) -> None:
    """Why each site's slice stopped, from the job's own log."""
    from workgraph.agents.health import evidence

    path = evidence.job_log_dir(paths) / f"{JOB}.log"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    since = dt.datetime.combine(first, dt.time())
    for b in evidence.parse_job_log(JOB, text):
        d = days.get(b.at.date().isoformat())
        if d is None or b.at < since:
            continue
        if "daily limit" in b.body:
            d.limit = True
        for m in _SITE.finditer(b.body):
            if host and host not in m[1]:
                continue
            d.slices += 1
            if m[5]:
                d.stops[m[5].strip()] += 1
        d.unreachable |= {h for h in _UNREACHABLE.findall(b.body) if host in h}
        d.signin_timeouts |= {h for h in _SIGNIN_TIMEOUT.findall(b.body) if host in h}


def days(
    paths: HubPaths,
    n: int = DAYS,
    host: str = "",
    now: dt.datetime | None = None,
    late: Callable[[], bool] = lambda: False,
) -> list[Day]:
    """The last ``n`` days (today last); ``host``: only sites whose name
    contains it (the run causes then stay the whole job's). ``late``: a
    scheduled run's time check (``_pages``)."""
    now = now or clock.local()
    first = now.date() - dt.timedelta(days=max(1, n) - 1)
    keys = [(first + dt.timedelta(days=i)).isoformat() for i in range(max(1, n))]
    got = _pages(paths, keys[0], host.lower(), late)
    out = {k: got.get(k) or Day(k) for k in keys}
    _runs(paths, out, first, now)
    _log(paths, out, first, host.lower())
    rows = [out[k] for k in keys]
    for i, d in enumerate(rows):
        before = [r.read for r in rows[:i] if r.read]
        if len(before) >= 2 and d.day != now.date().isoformat():
            d.short = d.read < SHORT_SHARE * statistics.median(before)
    return rows


# ----------------------------------------------------------------- causes
def causes(d: Day) -> list[tuple[str, str]]:
    """``(key, text)`` per cause of the day, biggest first; keys index
    ``FIX`` or a page failure kind (``cli_site.CAUSE_FIX``)."""
    out: list[tuple[float, str, str]] = []
    for kind in ("offline", "held", "asleep"):
        h = d.idle.get(kind, 0.0)
        if h < IDLE_MIN_H:
            continue
        text = {
            "offline": f"offline {h:.1f} h",
            "held": f"waited for other jobs {h:.1f} h",
            "asleep": f"Mac asleep or off {h:.1f} h",
        }[kind]
        if kind == "held" and d.held_by:
            top = max(d.held_by.items(), key=lambda kv: kv[1])
            text += f" (most: {top[0]} {top[1] * 60:.0f} min)"
        out.append((h * 100, kind, text))
    if d.runs["killed"]:
        out.append(
            (
                d.runs["killed"] * 20,
                "killed",
                f"{d.runs['killed']} run(s) stopped at the time limit",
            )
        )
    if d.runs["failed"]:
        out.append(
            (d.runs["failed"] * 20, "failed", f"{d.runs['failed']} run(s) failed")
        )
    if d.limit:
        out.append((1000, "limit", "daily page limit reached"))
    if d.unreachable:
        out.append(
            (
                len(d.unreachable),
                "unreachable",
                f"{len(d.unreachable)} site(s) unreachable",
            )
        )
    if d.signin_timeouts:
        out.append(
            (
                len(d.signin_timeouts),
                "signin",
                f"auto sign-in timed out on {len(d.signin_timeouts)} site(s)",
            )
        )
    for kind, n in d.failed.items():
        out.append((n / 10, kind, f"{kind} {n}"))
    out.sort(key=lambda x: -x[0])
    return [(k, t) for _, k, t in out]


JOB_WIDE = frozenset({"offline", "held", "asleep", "killed", "failed", "limit"})


def _fix(key: str) -> tuple[str, str]:
    if key in FIX:
        return FIX[key]
    from workgraph.agents.study.core import upcall

    CAUSE_FIX = upcall.module("workgraph.agents.study.commands.cli_site").CAUSE_FIX

    return ("auto", CAUSE_FIX.get(key, "not retried; see `site status HOST`"))


def _runs_cell(d: Day) -> str:
    r = d.runs
    return f"{r['ok']}/{r['killed'] + r['failed']}/{r['offline']}"


def lines(rows: list[Day], host: str = "") -> list[str]:
    """The per-day table, then what fixes each cause seen in it."""
    title = f"Per day{' for ' + host if host else ''}"
    out = [
        f"{title} (a page counts on the day it was last read; healed = a "
        "failed page read on retry)",
        f"{'day':10} {'read':>5} {'failed':>6} {'healed':>6} "
        f"{'runs ok/bad/off':>15} {'run h':>5}  why fewer / what went wrong",
    ]
    if host:  # one site: its own slices, not the whole job's runs
        out[1] = (
            f"{'day':10} {'read':>5} {'failed':>6} {'healed':>6} {'slices':>6}"
            "  what went wrong"
        )
    seen: dict[str, None] = {}
    for d in rows:
        why = causes(d)
        if host:  # one site: its own failures, not the Mac's hours or the job
            why = [(k, t) for k, t in why if k not in JOB_WIDE]
        seen.update(dict.fromkeys(k for k, _ in why))
        mark = " (short day)" if d.short and not host else ""
        text = "; ".join(t for _, t in why[:4]) or "-"
        cells = f"{d.slices:>6}" if host else f"{_runs_cell(d):>15} {d.run_hours:>5.1f}"
        out.append(
            f"{d.day:10} {d.read:>5} {d.failed_total:>6} {d.healed:>6} "
            f"{cells}  {text}{mark}"
        )
    stops: Counter[str] = Counter()
    for d in rows:
        stops.update(d.stops)
    if stops:
        out.append(
            "how site slices ended: "
            + ", ".join(f"{k} {v}" for k, v in stops.most_common(5))
        )
    if seen:
        out.append("what fixes each cause (auto = workgraph repairs it by itself):")
        for key in seen:
            who, how = _fix(key)
            out.append(f"  {key:11} {who:4}  {how}")
    return out


def summary(rows: list[Day]) -> dict[str, Any]:
    """Numbers for a report or a test: the last day and the days before."""
    last = rows[-1] if rows else Day("")
    return {
        "day": last.day,
        "read": last.read,
        "failed": last.failed_total,
        "healed": last.healed,
        "short_days": [d.day for d in rows if d.short],
        "causes": [k for k, _ in causes(last)],
    }

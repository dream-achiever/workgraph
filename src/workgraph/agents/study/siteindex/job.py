# SPDX-License-Identifier: Apache-2.0
"""The study-sites scheduled job: one run of crawl, sources, doctor, sign-in and
upkeep within the scheduler's time limit.

Split out of :mod:`workgraph.agents.study.siteindex_run` (ADR-0105): it reads
that module's names at call time (``_base.X``), so a patch of
``siteindex_run.X`` reaches this code too."""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import budget
from workgraph.agents.study.siteindex import run as _base


def job(
    paths: HubPaths,
    online: bool,
    account: str = "",
    log: _base.Log = lambda m: None,
    today: dt.date | None = None,
    post: Callable[..., int] | None = None,
    cfg: Any = None,
    signin_step: Callable[..., dict[str, Any]] | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """One run of the `study-sites` job: the next sites (signed in first),
    a local model reviews more sites, sign-in to waiting sites when
    ``cfg.site_signin_job`` is on (``siteindex_signin_job``), then the daily
    sign-in reminder."""
    today = today or clock.today()
    if not online:
        return {}
    out: dict[str, Any] = {}
    cap = _base.PAGES_PER_DAY if cfg is None else int(cfg.site_pages_per_day)
    # no count limit on goal pages (default): the daily page cap does not stop
    # the run; off-goal pages stay bounded per site and run (crawl.crawl)
    unlimited = cfg is not None and not getattr(cfg, "site_goal_limits", True)
    if unlimited or cap <= 0 or _base._read_today(paths, today.isoformat()) < cap:
        awake = _base._keep_awake(paths, cfg, log)
        from workgraph.agents.study.siteindex import heal as siteindex_heal

        # the hourly healer shortens the crawl's share after runs were killed
        minutes = siteindex_heal.crawl_minutes(paths, _base.JOB_MINUTES)
        if minutes < _base.JOB_MINUTES:
            log(f"site index: crawl share {minutes:g} min (runs were killed lately)")
        out = _base.run(
            paths,
            account=account,
            max_sites=_base.JOB_SITES,
            pages=_base.JOB_PAGES,
            minutes=minutes,
            log=log,
            today=today,
            skip_done=True,
            goal_unlimited=unlimited,
            **kw,
        )
        if awake and out.get("stopped") == "offline":
            from workgraph.agents.study.siteindex import awake as siteindex_awake

            siteindex_awake.release(paths)  # offline: the Mac may sleep
    else:
        out = {"stopped": "daily limit"}
    if late := _late(paths, "review", REVIEW_SECONDS):
        log(f"site review waits for the next run: {late}")
        out["review"] = {"judged": 0, "stopped": f"next run: {late}"}
    else:
        with budget.timed(paths, "review"):
            out["review"] = _base.review_step(paths, log)
    if cfg is not None and getattr(cfg, "site_signin_advice", True):
        out["advice"] = _base.advice_step(paths, cfg, today, log)
    offline = out.get("stopped") == "offline"  # no site can be sampled
    if cfg is not None and getattr(cfg, "site_sources_auto", False) and not offline:
        if late := _late(paths, "sources", SOURCES_SECONDS):
            log(f"site sources wait for the next run: {late}")
            out["sources"] = {"stopped": "time"}
        else:
            with budget.timed(paths, "sources"):
                out["sources"] = _base.sources_step(paths, cfg, today, log)
    if cfg is not None and getattr(cfg, "site_doctor", True):
        out["doctor"] = _base.doctor_step(
            paths, cfg, today, log, _base._doctor_deadline()
        )
    left = _base._left()
    if (
        cfg is not None
        and out.get("stopped") != "offline"
        and left is not None
        and (left < _base.SIGNIN_SECONDS + _base.STOP_MARGIN)
    ):
        # below zero after a sleep: the Mac slept through the run (-1598s, 12-15)
        why = f"{left:.0f}s left of this run" if left > 0 else "the run's time is up"
        log(f"site sign-in waits for the next run: {why}")
    elif cfg is not None and out.get("stopped") != "offline":
        from workgraph.agents.study.siteindex import signin_job as sjob

        try:  # a browser problem never fails the index job
            out["signin"] = (signin_step or sjob.step)(paths, cfg, today, log)
        except (OSError, ValueError) as exc:
            log(f"site sign-in skipped: {type(exc).__name__}: {exc}")
    waiting = (out.get("signin") or {}).get("waiting") or []
    if late := _late(paths, "remind", REMIND_SECONDS):
        log(f"site sign-in reminder waits for the next run: {late}")
        out["remind"] = 0
    else:
        with budget.timed(paths, "remind"):
            out["remind"] = _base.remind(paths, today, post, log, list(waiting))
    if cfg is not None:  # last: in the time the other steps left over
        out["verdicts"] = verdicts_step(
            paths, cfg, today, bool((out.get("sources") or {}).get("approved")), log
        )
    return out


# floors of the post-crawl steps; each waits for the next run when the time
# left is under its longest recent run (``siteindex_budget``, 2026-12-23:
# 8 runs killed at 900 s in these steps on 2026-12-22, in model hours)
REVIEW_SECONDS = 30.0
SOURCES_SECONDS = 30.0
REMIND_SECONDS = 15.0
VERDICTS_SECONDS = 45.0  # 28 s for 1,328 sites at the scheduler's priority


def _late(paths: HubPaths, step: str, floor: float) -> str:
    return budget.late(paths, step, floor, _base._left(), _base.STOP_MARGIN)


def _keep_awake(paths: HubPaths, cfg: Any, log: _base.Log) -> bool:
    """``site_keep_awake``: no idle sleep while runs keep coming
    (``siteindex_awake``); never fails the job."""
    if cfg is None or not getattr(cfg, "site_keep_awake", False):
        return False
    from workgraph.agents.study.siteindex import awake as siteindex_awake

    got = siteindex_awake.hold(paths)
    if got == "started":
        log("site index: Mac kept from idle sleep while pages wait (caffeinate)")
    return got in ("started", "kept")


def sources_step(
    paths: HubPaths, cfg: Any, today: dt.date, log: _base.Log = lambda m: None
) -> dict[str, Any]:
    """``site_sources_auto``: approve the next suggested sites on up to ten of
    their own pages (``admit``), or by meaning while no goal is set; approved
    ones are crawled from the next run (``extra_sites``). Never fails the job."""
    from workgraph.agents.study.siteindex import admit, frontier, goal_fit, sources

    # the doctor's and sign-in's shares stay free (``_doctor_deadline``): one
    # embedding call on a busy model server once waited past the scheduler's
    # limit (2026-12-18 15:30, killed at 900 s); by hand: no limit
    deadline = _base._sources_deadline()

    def stop() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    try:
        goals = frontier.for_run(paths, cfg, today)
        if goals:
            if deadline is not None:  # a sample starts only with its full time
                deadline = min(deadline, time.monotonic() + admit.STEP_SECONDS)
                deadline -= admit.MINUTES * 60
            got = sources.auto_decide(
                paths, None, today, limit=admit.PER_RUN, stop=stop,
                own=lambda row: admit.sample(row, goals, today),
            )  # fmt: skip
        else:
            judge = goal_fit.judge(paths, cfg, deadline=deadline)
            got = sources.auto_decide(paths, judge, today, stop=stop)
    except (OSError, ValueError) as exc:
        log(f"site sources skipped: {type(exc).__name__}: {exc}")
        return {"error": str(exc)[:200]}
    if got["approved"] or got["rejected"]:
        log(f"site sources: {got['approved']} approved, {got['rejected']} rejected")
    if stop():
        log("site sources: the rest wait for the next run (time is up)")
    return got


def verdicts_step(
    paths: HubPaths,
    cfg: Any,
    today: dt.date,
    again: bool = False,
    log: _base.Log = lambda m: None,
) -> int:
    """Save each site's verdict (``verdicts.daily``) once a day, and ``again``
    when a site joined in this run. It changes no site; without a goal no page
    has a score to judge by. Never fails the job."""
    from workgraph.agents.study.siteindex import frontier, verdicts

    if _late(paths, "verdicts", VERDICTS_SECONDS):
        return 0  # the next run with time to spare saves them
    try:
        if not frontier.for_run(paths, cfg, today):
            return 0
        start = time.monotonic()
        n = verdicts.daily(paths, today.isoformat(), again)
        if n:
            budget.record(paths, "verdicts", time.monotonic() - start)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log(f"site verdicts skipped: {type(exc).__name__}: {exc}")
        return 0
    return n


def _sources_deadline() -> float | None:
    """``time.monotonic()`` by which the sources step stops, leaving the
    doctor and sign-in steps their time; None when run by hand (no limit)."""
    left = _base._left()
    if left is None:
        return None
    return time.monotonic() + max(
        0.0, left - _base.DOCTOR_SECONDS - _base.SIGNIN_SECONDS - _base.STOP_MARGIN
    )


def _doctor_deadline() -> float | None:
    """``time.monotonic()`` by which the doctor stops, leaving the sign-in
    step its time; None when run by hand (no limit)."""
    left = _base._left()
    if left is None:
        return None
    return time.monotonic() + max(0.0, left - _base.SIGNIN_SECONDS - _base.STOP_MARGIN)


def doctor_step(
    paths: HubPaths,
    cfg: Any,
    today: dt.date,
    log: _base.Log = lambda m: None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """``site_doctor``: the daily site doctor (``siteindex_doctor``): status
    report, failures that do not heal queued again, junk and off-goal pages
    out of search. Never fails the job. ``deadline``: the doctor's audit
    stops there and goes on next run."""
    from workgraph.agents.study.siteindex import doctor

    try:
        if deadline is None:
            state = doctor.run(paths, cfg, today, log)
        else:
            state = doctor.run(paths, cfg, today, log, deadline=deadline)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log(f"site doctor skipped: {type(exc).__name__}: {exc}")
        return {"error": str(exc)[:200]}
    return {"day": state.get("day"), "stuck": len(state.get("stuck") or [])}


def advice_step(
    paths: HubPaths, cfg: Any, today: dt.date, log: _base.Log = lambda m: None
) -> dict[str, Any]:
    """``site_signin_advice``: is each sign-in queue site and each site you
    are signed in to worth a login for your goal (``siteindex_signin_advice``).
    Its share is ``RUN_SECONDS``, taken only when the doctor and sign-in keep
    theirs; never fails the job."""
    from workgraph.agents.study.siteindex import signin_advice as advice

    left = _base._left()
    if left is not None and left < (
        advice.RUN_SECONDS
        + _base.DOCTOR_SECONDS
        + _base.SIGNIN_SECONDS
        + _base.STOP_MARGIN
    ):
        return {"stopped": "time"}
    deadline = time.monotonic() + advice.RUN_SECONDS if left is not None else None
    try:
        return advice.daily(paths, cfg, today, log, deadline=deadline)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log(f"sign-in advice skipped: {type(exc).__name__}: {exc}")
        return {"error": str(exc)[:200]}


def schedule_job() -> Any:
    """The `study-sites` job: every ``JOB_EVERY`` minutes with network, on
    wake and login. Only the site review uses a local model, and it waits
    for the model hours on its own (``HoursGate``)."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=_base.JOB,
        steps=[
            Step(
                ["workgraph", "agents", "study", "site", "index", "--scheduled"],
                # the run, review, the doctor's slice, then sign-in to
                # waiting sites (siteindex_signin_job); each part sees the
                # time left (schedule.deadline) and stops before this limit
                int(_base.JOB_MINUTES * 60)
                + 120
                + _base.DOCTOR_SECONDS
                + _base.SIGNIN_SECONDS,
            )
        ],
        every_minutes=_base.JOB_EVERY,
        # network-change: the run starts again as soon as the internet is back
        on=["wake", "login", "network-change"],
        requires=["network"],
        notify="failure",
        writes=["~/.agents/study/siteindex"],
        # its own lane: it runs around the clock while online, not only in
        # the gaps between model jobs (study-repair, up to 50 min, held it to
        # about one run an hour and 445 pages a day on 2026-12-15)
        lane="sites",
    )


def alive_job() -> Any:
    """Hourly, 24x7: once a day visit every bookmarked website; dead, parked,
    insecure, 404 and malware/phishing ones leave the index list (and their
    indexed pages are swept by the next index run), renamed ones are followed
    (``siteindex_alive``). The command runs a full check only when the last
    one is ``ALIVE_EVERY_DAYS`` old, so a day the Mac slept through catches up
    the next day it is on; the other hours it re-checks sites a network error
    left out and sites waiting on a second check (``--heal``), so a check run
    during an outage is undone within the hour. Before that, ``study site
    heal`` repairs the index from its last day of runs (``siteindex_heal``).
    No model runs."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=_base.ALIVE_JOB,
        steps=[
            # first, and never failing: repair the index from the last day of
            # its runs (killed runs, page families a server always fails)
            Step(
                ["workgraph", "agents", "study", "site", "heal", "--scheduled"],
                _base.HEAL_SECONDS,
            ),
            Step(
                ["workgraph", "agents", "study", "site", "alive", "--scheduled"],
                75 * 60,  # ~2,000 sites took 24 min, plus the archive lookups
            ),
        ],
        every_minutes=_base.ALIVE_EVERY_MINUTES,
        requires=["network"],
        notify="failure",
        writes=["~/.agents/study/siteindex/alive.json"],
    )

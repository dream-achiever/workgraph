# SPDX-License-Identifier: Apache-2.0
"""Run the site index: by hand (``study site index``) or a slice on every
scheduled study run (ADR-0077 §39).

Each run takes the next sites in value order (most bookmarked, whole-site
bookmarks, important folders), sends your browser's sign-in to a site only
when you are signed in to it there, checks the account once per site when
``site_account`` is set, reads a few pages per site from its saved queue,
and turns new cheatsheet entries and interview questions into recall cards.
A scheduled run touches ``SITES_PER_TICK`` sites for at most
``TICK_SECONDS``; at ``PAGES_PER_DAY`` it stops for the day.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from workgraph import clock, featurelog
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.learnsites import sites
from workgraph.agents.study.siteindex import (
    crawl,
    planner,
    practice,
    run_goal,
    signin,
    store,
)
from workgraph.agents.study.siteindex import signin_queue as squeue
from workgraph.agents.study.siteindex.http import page as fetch
from workgraph.state import write_text_atomic
from workgraph.wiring import moved_names as _moved_names

Log = Callable[[str], None]
SITES_PER_TICK = 2
PAGES_PER_TICK = 12
TICK_SECONDS = 90.0
# the `study-sites` job (every JOB_EVERY minutes, network only)
JOB = "study-sites"
JOB_EVERY = 10  # near-continuous while online; a run takes JOB_MINUTES
JOB_SITES = 6
JOB_PAGES = 10
SIGNIN_SECONDS = 240  # auto sign-in: 3 sites x 60 s, plus opening pages
DOCTOR_SECONDS = 180  # the daily site doctor's share; its audit goes on next run
STOP_MARGIN = 30  # seconds kept free before the scheduler's time limit
UPKEEP_SECONDS = 120  # goal upkeep + recall/STAR cards after the crawl
LIST_SECONDS = 30  # sites-to-index.txt rewritten after the run
JOB_MINUTES = 6.0
PLAN_SECONDS = 60.0  # planning time given back to the crawl, at most
MIN_SITE_S = 60.0  # do not start another site with less time than this left
# a never-indexed site's first pass, at the front of each scheduled run: the
# 204 stale sites went first and runs read 1-3 sites, so 958 sites waited
# with no turn at all (2026-12-23)
NEW_SLOT_S = 90.0
NEW_SLOT_TRIES = 3  # never-indexed sites put first; the first that reads uses the slot
PAGES_PER_DAY = 2000  # every bookmarked site gets a first pass in about 10 days


def _nothing() -> None:
    pass


def _read_today(paths: HubPaths, day: str) -> int:
    n = 0
    for h in store.hosts(paths):
        with store.connect(paths, h, create=False) as con:
            n += con.execute(
                "SELECT COUNT(*) FROM pages WHERE fetched=? AND status='ok'", (day,)
            ).fetchone()[0]
    return n


def _ran_today(paths: HubPaths, host: str, day: str) -> bool:
    if store.folder(paths, host).name not in store.hosts(paths):
        return False
    with store.connect(paths, host, create=False) as con:
        last = store.get_meta(con, "last_run") or {}
        gate = store.get_meta(con, "signin") or {}
    if gate.get("day") == day and gate.get("state") in ("needs", "skip"):
        return True  # checked today: still waiting for your sign-in
    if last.get("stopped") == crawl.OUT_OF_TIME and not _tried(last):
        return False  # the run's time ran out before it tried a page
    # one slice per site per day: the next ticks move on to other sites
    return bool(last.get("day") == day)


def _relevant() -> float:
    from workgraph.agents.study.siteindex.score import RELEVANT

    return RELEVANT


def _more_goal(paths: HubPaths, host: str, day: dt.date) -> bool:
    """The site's run today stopped for time with goal pages still queued:
    with no count limit on goal pages it gets another turn the same day.
    Other stops (every goal page read, off-goal budget, bot blocks in a row,
    unreachable) wait for tomorrow, as before."""
    try:
        with store.connect(paths, host, create=False) as con:
            last = store.get_meta(con, "last_run") or {}
            if last.get("day") != day.isoformat():
                return False
            if last.get("stopped") != crawl.OUT_OF_TIME:
                return False
            return bool(
                con.execute(
                    "SELECT 1 FROM queue WHERE prio>=? LIMIT 1", (_relevant(),)
                ).fetchone()
            )
    except sqlite3.Error:
        return False


def _tried(last: dict[str, Any]) -> bool:
    """The site's slice tried pages: read, failed, walled or archived ones.

    A site whose every page failed (a bot check on each) and ran out of time
    still had its turn: before, it led every run of the day and used up each
    run's time (glassdoor.com, 2026-12-15: 4 runs, 1 page read). Its pages are
    retried by the crawl's own 1/7/30-day schedule."""
    keys = ("read", "failed", "walls", "archived")
    return any(int(last.get(k) or 0) for k in keys)


def _mark_unreachable(paths: HubPaths, s: dict[str, Any], today: dt.date) -> None:
    """Remember a site failed today, so a new bookmark stops leading runs,
    and on how many days in a row (``_resting``)."""
    with contextlib.suppress(Exception), store.connect(paths, s["host"]) as con:
        last = str(store.get_meta(con, "unreachable") or "")
        run = store.get_meta(con, "unreachable_days") or 0
        if last != today.isoformat():
            run = int(run) + 1 if last else 1
        store.set_meta(con, "unreachable", today.isoformat())
        store.set_meta(con, "unreachable_days", int(run))


def _reached(paths: HubPaths, s: dict[str, Any], got: dict[str, Any]) -> None:
    """A site that gave a page is reachable again: its run of failed days ends."""
    if not got.get("read"):
        return
    with contextlib.suppress(Exception), store.connect(paths, s["host"]) as con:
        if store.get_meta(con, "unreachable_days"):
            store.set_meta(con, "unreachable_days", 0)


UNREACHABLE_REST = 3  # failed days in a row before a site rests


def _resting(paths: HubPaths, s: dict[str, Any], today: dt.date) -> bool:
    """A site unreachable ``UNREACHABLE_REST`` or more days in a row (no DNS
    name, a parked domain) waits 1, 2, 4 .. 16 days before the next try, so
    it stops costing every day's run until the daily alive check drops it
    (tutorials.jenkov.com, 2026-12-11)."""
    if store.folder(paths, s["host"]).name not in store.hosts(paths):
        return False
    try:
        with store.connect(paths, s["host"], create=False) as con:
            n = int(store.get_meta(con, "unreachable_days") or 0)
            last = dt.date.fromisoformat(str(store.get_meta(con, "unreachable"))[:10])
    except (ValueError, sqlite3.Error, OSError):  # a) never run, or no failure kept
        return False
    except Exception:  # c) anything else: not resting, recorded
        from workgraph import report

        report.exception(
            "study-sites", "read a site's unreachable days", site=s["host"]
        )
        return False
    if n < UNREACHABLE_REST:
        return False
    wait: int = 2 ** min(n - UNREACHABLE_REST, 4)
    return bool((today - last).days < wait)


def _unreachable_today(paths: HubPaths, s: dict[str, Any], today: dt.date) -> bool:
    if store.folder(paths, s["host"]).name not in store.hosts(paths):
        return False
    try:
        with store.connect(paths, s["host"], create=False) as con:
            return bool(store.get_meta(con, "unreachable") == today.isoformat())
    except (sqlite3.Error, OSError):  # a) an unreadable index is the crawl's problem
        return False
    except Exception:  # c) anything else: recorded
        from workgraph import report

        report.exception("study-sites", "read a site's unreachable day", site=s["host"])
        return False


def _site_error(
    paths: HubPaths, s: dict[str, Any], exc: BaseException, today: dt.date, log: Log
) -> str:
    """Log one site's failure with where it happened and move on: an
    ``[Errno 9] Bad file descriptor`` on one site stopped 155 scheduled runs
    (2026-12-05..08) with no line to fix."""
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)
    where = (
        f"{Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}"
        if frames
        else "?"
    )
    msg = f"{type(exc).__name__}: {exc} at {where}"
    with contextlib.suppress(Exception):
        log(f"site {s['host']}: failed ({msg}); on to the next site")
        log("".join(traceback.format_exception(exc)).rstrip())
    _mark_unreachable(paths, s, today)
    return msg


def rebuild(paths: HubPaths, only: str) -> list[str]:
    """Drop the indexes of the hosts containing ``only`` (re-read next run)."""
    gone = []
    for h in store.hosts(paths):
        if only and only.lower() in h:
            for f in store.folder(paths, h).glob("graph.db*"):
                f.unlink()
            gone.append(h)
    return gone


@featurelog.feature("crawl")
def run(
    paths: HubPaths,
    account: str = "",
    only: str = "",
    max_sites: int = 5,
    pages: int = 40,
    minutes: float = 10.0,
    log: Log = lambda m: None,
    home: Path | None = None,
    get: Fetch | None = None,
    is_signed: Callable[[Path, str], bool] | None = None,
    today: dt.date | None = None,
    pause: float = crawl.PAUSE_S,
    skip_done: bool = False,
    signin_first: bool = True,
    online: Callable[[], bool] | None = None,
    goal_unlimited: bool = False,
    parallel: int | None = None,
) -> dict[str, Any]:
    """Index the next sites; per-site counts. When the internet drops, the
    run waits for it (until its time is up) and goes on where it stopped;
    ``out["stopped"] == "offline"`` when it never came back.

    ``goal_unlimited``: no count limit on goal pages (``crawl.crawl``), and a
    site that ran out of time today with goal pages left runs again, after
    every site that has not had its turn today (``_more_goal``).

    ``parallel``: sites read at the same time (default: config
    ``site_parallel_sites`` when the run reads the web itself, else 1 = one
    after the other). One thread per site, never two on one site; each
    site's requests stay ``pause`` apart (``siteindex_turns``)."""
    from workgraph.agents.study.siteindex import outage
    from workgraph.agents.study.siteindex import turns as siteindex_turns

    today = today or clock.today()
    home = home or Path.home()
    is_signed = is_signed or (lambda h, host: signin.signed_in(h, host))
    deadline = time.monotonic() + minutes * 60
    renderer = None
    between_sites: Callable[[], None] = _nothing
    browser = contextlib.ExitStack()
    goals, use_model = _goals(paths, today, log)
    live: Callable[[str], dict[str, str]] | None = None
    lanes = 1
    if get is None:  # signed-in indexing reads the study Chrome's session
        from workgraph.agents.study import config as cfgmod
        from workgraph.agents.study.siteindex import autosignin as auto
        from workgraph.agents.study.siteindex import headless
        from workgraph.agents.study.siteindex import render as siteindex_render

        cfg = cfgmod.load(paths)
        lanes = int(getattr(cfg, "site_parallel_sites", 1) or 1)
        # no browser up front: a headless one starts only when a page or a
        # study-profile session needs it, and closes when the run ends (§39.6)
        on = headless.OnDemand(paths, cfg.site_browser, cfg.site_profile, log)
        browser.callback(on.close)
        headless.close_orphan(log=log)  # an ended run's hidden Chrome blocks yours
        between_sites = on.close  # open only while a site needs it

        def _live(host: str) -> dict[str, str]:
            if not cfg.site_profile:  # no study profile: no session to read
                return {}
            # the browser serves one thread at a time (sites read at once)
            with renderer.lock if renderer is not None else contextlib.nullcontext():
                return auto.live_cookies(host, start=on.up)

        live = _live

        # JavaScript-built pages (course platforms) are read in that browser
        renderer = siteindex_render.for_run(paths, cfg, log, start=on.up)
    if parallel is not None:
        lanes = parallel
    lanes = max(1, min(6, lanes))
    with browser:
        from workgraph.agents.study.siteindex import (
            blocklist as siteindex_blocklist,
        )
        from workgraph.agents.study.siteindex import (
            discard as siteindex_discard,
        )

        # malware/phishing hosts: lists re-read at most daily (cheap otherwise)
        siteindex_blocklist.refresh(paths, log=log)
        # self-repair: a skipped or left-out site's old index must not keep
        # answering (dead, 404, broken certificate, malware/phishing)
        if line := siteindex_discard.summary(siteindex_discard.sweep(paths)):
            log(f"skipped or left-out sites: {line}")
        every = crawl.candidates(paths)
        # a product/AI company site with no engineering post left: its old
        # index (product, pricing, docs pages) goes too
        if line := siteindex_discard.summary(
            siteindex_discard.company_leftovers(paths, every)
        ):
            log(f"company sites without posts: {line}")
        chosen = [s for s in every if only.lower() in s["host"]]
        planning = time.monotonic()
        chosen, gctx = _plan(paths, goals, chosen, log)
        # planning is not reading: a slow plan (every site changed) must not
        # use up the crawl's share; the scheduler's limit still holds below
        deadline += min(PLAN_SECONDS, time.monotonic() - planning)
        chosen = _new_bookmarks_first(paths, chosen, today, log)
        if skip_done and len(chosen) > 1:
            chosen = _first_pass_slot(paths, chosen, log)
        slot_used = False
        out: dict[str, Any] = {"sites": {}, "cards": 0, "waiting": [], "skipped": []}
        picked = signin.choices(paths) if signin_first else {}
        from workgraph.agents.study.core import site_pause

        # paused today (HTTP 429, or the daily health check found it down):
        # the daily pack's site sync already waits; the index waits too
        held = site_pause.paused(paths, today) if skip_done else set()
        if paused_now := [s["host"] for s in chosen if s["host"] in held]:
            log(f"site index: {len(paused_now)} paused site(s) wait: {paused_now[:5]}")
        again: list[dict[str, Any]] = []  # ran out of time today, goal pages left

        def order() -> Any:
            for site in chosen:
                yield site, False
            for site in again:  # filled during the first pass
                yield site, True

        turns = siteindex_turns.Turns(lanes > 1)
        if renderer is not None and turns.on:
            renderer.outside = turns.outside  # browser waits let the lock go
        pool = ThreadPoolExecutor(lanes, "site") if turns.on else None
        running: dict[Future[dict[str, Any]], dict[str, Any]] = {}

        def started() -> int:
            return len(out["sites"]) + sum(
                1 for j in running.values() if j["s"]["host"] not in out["sites"]
            )

        def close_between() -> None:
            if not running:  # another site may be using the browser
                between_sites()

        def prepare(s: dict[str, Any], second: bool) -> dict[str, Any] | None:
            """Everything before a site's crawl (sign-in gate, fetchers); None
            when the site waits. Runs on the main thread."""
            nonlocal slot_used
            if picked.get(s["host"]) == "skip":  # as gate, before any session
                out["skipped"].append(s["host"])  # read (that may need a browser)
                return None
            if (
                skip_done
                and not second
                and not s.get("fresh")  # a new bookmark is read today
                and _ran_today(paths, s["host"], today.isoformat())
            ):
                if goal_unlimited and _more_goal(paths, s["host"], today):
                    again.append(s)
                return None
            signed = s["url"].startswith("https://") and is_signed(home, s["host"])
            base = get or fetch
            space = turns.spaced(pause)  # one site's requests, pause apart
            base = space(base)
            g = (
                sites.signed_fetch({"url": s["url"]}, log, base=base, live=live)
                if signed and get is None
                else base
            )
            if signed and account:
                with store.connect(paths, s["host"]) as con:
                    checked = store.get_meta(con, "account")
                if not checked or checked == "other":  # signed in again?
                    got = signin.check(paths, s, account, g, log)
                    log(f"site {s['host']}: account check: {got}")
            if signin_first:
                state = signin.gate(
                    paths, s, bool(signed), base, g, account, today.isoformat()
                )
                if state in ("needs", "skip"):
                    out["waiting" if state == "needs" else "skipped"].append(s["host"])
                    return None  # signed in first: a site with sign-in waits for you
                signed = state == "signed"
                if not signed:
                    g = base
            else:
                with store.connect(paths, s["host"]) as con:
                    store.set_meta(
                        con,
                        "signin",
                        {"signed": bool(signed), "day": today.isoformat()},
                    )
            left = max(0.1, (deadline - time.monotonic()) / 60)
            if s.get("slot") and not slot_used:
                slot_used = True  # the sites after it get the rest
                left = min(left, NEW_SLOT_S / 60)
            if renderer is not None:
                g = renderer.wrap(s, g)
            cond = _conditional(s, g, renderer) if get is None and not signed else None
            if cond is not None:
                cond = space(cond)
            n = planner.pages_for(s, pages)
            if n != pages:
                log(
                    f"site {s['host']}: {n} pages this run "
                    f"(yield x{s.get('page_factor')})"
                )
            return {
                "s": s,
                "g": g,
                "cond": cond,
                "n": n,
                "left": left,
                "signed": signed,
            }

        def crawl_site(job: dict[str, Any]) -> dict[str, Any]:
            return crawl.crawl(
                paths,
                job["s"],
                max_pages=job["n"],
                minutes=job["left"],
                get=job["g"],
                signed=bool(job["signed"]),
                log=log,
                pause=pause,
                today=today,
                goals=goals,
                cond=job["cond"],
                boost=gctx.boost,
                thin=gctx.thin,
                sem=gctx.sem,
                goal_unlimited=goal_unlimited,
            )

        def worker(job: dict[str, Any]) -> dict[str, Any]:
            with turns.held():  # lets go only while waiting on the network
                return crawl_site(job)

        def finish(job: dict[str, Any], got: dict[str, Any]) -> bool:
            """A site's crawl ended: the steps after it (main thread). True
            when the internet came back and the site is read again."""
            s, signed = job["s"], job["signed"]
            out["sites"][s["host"]] = got
            if got.get("stopped") != outage.STOPPED:
                _reached(paths, s, got)
            else:
                probe = online or outage.internet_up
                if probe():  # only this site is unreachable: on to the next
                    log(f"site {s['host']}: unreachable; the next run tries again")
                    _mark_unreachable(paths, s, today)
                else:
                    log("site index: the internet is down; waiting for it")
                    with turns.away():
                        back = outage.wait_online(deadline, probe)
                    if not back:
                        out["stopped"] = "offline"
                        log("site index: still offline; the next run goes on from here")
                    else:
                        log("site index: the internet is back; going on")
                        job["left"] = max(0.1, (deadline - time.monotonic()) / 60)
                        return True
            close_between()
            run_goal.after_site(paths, s["host"], goals, gctx, log)
            if signed and squeue.after_crawl(
                paths, s["host"], out["sites"][s["host"]], today.isoformat()
            ):
                log(f"site {s['host']}: session expired; now in the sign-in queue")
            border = out["sites"][s["host"]].pop("border", [])
            if use_model and border:
                from workgraph.agents.study.siteindex import score_model as sm

                moved, why = sm.rerank(paths, s["host"], goals, border)
                log(
                    f"site {s['host']}: model rated {moved} borderline pages"
                    + (f" ({why})" if why else "")
                )
            with store.connect(paths, s["host"]) as con:  # public first: judge now
                gate = store.get_meta(con, "signin") or {}
                store.set_meta(
                    con, "signin", gate | {"public": signin.public_verdict(con)}
                )
                _remember_renders(con, renderer, s["host"], log)
            return False

        def failed(s: dict[str, Any], exc: OSError) -> None:
            # one site's failure never stops the run
            out["sites"].setdefault(s["host"], {})["error"] = _site_error(
                paths, s, exc, today, log
            )
            with contextlib.suppress(Exception):
                close_between()

        def launch(job: dict[str, Any]) -> None:
            if pool is None:  # one site after the other, as before
                try:
                    again_now = finish(job, crawl_site(job))
                except OSError as exc:
                    failed(job["s"], exc)
                    return
                if again_now:
                    launch(job)
                return
            ctx = contextvars.copy_context()  # feature spans nest under this run
            running[pool.submit(ctx.run, worker, job)] = job

        def wait_one() -> None:
            with turns.away():
                done, _ = wait(list(running), return_when=FIRST_COMPLETED)
            for fut in done:
                job = running.pop(fut)
                try:
                    again_now = finish(job, fut.result())
                except OSError as exc:
                    failed(job["s"], exc)
                    continue
                if again_now:
                    launch(job)

        try:
            with turns.held():
                for s, second in order():
                    if s["host"] in held:
                        continue
                    while pool is not None and len(running) >= lanes:
                        wait_one()  # a lane is free before the checks below
                    if out.get("stopped") == "offline":
                        break
                    if started() >= max_sites or time.monotonic() >= deadline:
                        break
                    if started() and deadline - time.monotonic() < MIN_SITE_S:
                        log(
                            f"site index: under {MIN_SITE_S:.0f} s left; "
                            "the next run goes on"
                        )
                        break  # a site started now scores its queue and reads nothing
                    if (
                        skip_done
                        and s.get("fresh")
                        and _unreachable_today(paths, s, today)
                    ):
                        continue  # a new bookmark that failed today: not every run
                    if skip_done and _resting(paths, s, today):
                        continue  # unreachable for days: tried again after a rest
                    if s.get("slot") and slot_used:
                        continue  # one first pass a run; it keeps its planned place
                    if s["host"] in {j["s"]["host"] for j in running.values()}:
                        continue  # never two threads on one site
                    try:
                        job = prepare(s, second)
                    except OSError as exc:
                        failed(s, exc)
                        continue
                    if job is not None:
                        launch(job)
                while running:
                    wait_one()
        finally:
            if pool is not None:
                pool.shutdown(wait=True)
    from workgraph import featurelog
    from workgraph.agents.study.siteindex import budget

    out["cards"] = 0
    if late := _upkeep_late(paths):
        # the crawl used the run's time: upkeep and cards are resumable and
        # go on next run (study-sites killed at 900 s in them, 2026-12-17)
        log(f"site upkeep and cards wait for the next run: {late}")
        out["upkeep"] = "next run"
    else:
        with budget.timed(paths, "upkeep"):  # its real time sets the next guard
            with featurelog.span("goal-upkeep"):
                try:  # daily and weekly upkeep of the goal crawl never fails a run
                    out["goal"] = run_goal.finish(paths, goals, gctx, today, log)
                except Exception as exc:
                    _report.exception("study-sites", "run", exc)
                    log(f"site goal upkeep skipped: {type(exc).__name__}: {exc}")
            with featurelog.span("cards"):
                out["cards"] = practice.cards(paths, day=today)
                try:  # postmortems -> STAR cards for behavioural rounds (§39.6)
                    from workgraph.agents.study.siteindex import star as siteindex_star

                    out["cards"] += siteindex_star.cards(paths, day=today)
                except (OSError, ValueError) as exc:
                    log(f"site STAR cards skipped: {exc}")
    if out["cards"]:
        log(f"site index: {out['cards']} new recall cards (deck {practice.DECK})")
    from workgraph.agents.study.siteindex import list as siteindex_list

    if late := budget.late(paths, "list", LIST_SECONDS, _left(), STOP_MARGIN):
        log(f"site list waits for the next run: {late}")
    else:
        with budget.timed(paths, "list"):
            siteindex_list.refresh(paths)  # sites-to-index.txt follows every run
    return out


def _remember_renders(con: Any, renderer: Any, host: str, log: Log) -> None:
    """Store this run's render counts for ``host`` in its index (learned
    render-first sites, ``siteindex_render.remember``); say so once a site
    becomes one."""
    take = getattr(renderer, "take", None)
    if take is None:
        return
    from workgraph.agents.study.siteindex import render as siteindex_render

    counts = take(host)
    if not counts:
        return
    was = siteindex_render.learned_from(
        store.get_meta(con, siteindex_render.LEARN_META)
    )
    now = siteindex_render.learned_from(siteindex_render.remember(con, counts))
    if now and not was:
        log(
            f"site {host}: its pages are built by JavaScript; "
            "rendered first from now on"
        )


def _first_pass_slot(
    paths: HubPaths, chosen: list[dict[str, Any]], log: Log
) -> list[dict[str, Any]]:
    """The first ``NEW_SLOT_TRIES`` never-indexed sites of the plan go
    first, marked ``slot``: the first of them that is read gets
    ``NEW_SLOT_S`` (its first pass), the others are passed over this run.
    Indexed sites keep their order after them. Unchanged when the run
    already starts with a never-indexed site or none is left."""
    have = set(store.hosts(paths))

    def fresh(s: dict[str, Any]) -> bool:
        return store.folder(paths, s["host"]).name not in have

    new = [s for s in chosen if fresh(s)][:NEW_SLOT_TRIES]
    if not new or fresh(chosen[0]):
        return chosen
    for s in new:
        s["slot"] = True
    log(f"site index: first pass for a site not indexed yet: {new[0]['host']}")
    picked = {id(s) for s in new}
    return new + [s for s in chosen if id(s) not in picked]


def _new_bookmarks_first(
    paths: HubPaths, chosen: list[dict[str, Any]], today: dt.date, log: Log
) -> list[dict[str, Any]]:
    """Sites of new, unread bookmarks first (``siteindex_newmarks``); the
    planned order when that fails."""
    from workgraph.agents.study.siteindex import newmarks as siteindex_newmarks

    try:
        out = siteindex_newmarks.first(paths, chosen, today)
    except (OSError, ValueError) as exc:
        log(f"site new bookmarks skipped: {exc}")
        return chosen
    if new := [s["host"] for s in out if s.get("fresh")]:
        log(f"site index: new bookmarks first: {', '.join(new[:5])}")
    return out


def _plan(
    paths: HubPaths, goals: list[Any], chosen: list[dict[str, Any]], log: Log
) -> tuple[list[dict[str, Any]], run_goal.Ctx]:
    """Sites in gap order and the goal context (``siteindex_run_goal``); the
    bookmark order and no context when there are no goals or it fails."""
    from workgraph.agents.study import config as cfgmod

    if not goals:
        return chosen, run_goal.Ctx()
    try:
        return run_goal.prepare(paths, cfgmod.load(paths), goals, chosen, log)
    except Exception as exc:
        _report.exception("study-sites", "_plan", exc)
        log(f"site plan skipped: {type(exc).__name__}: {exc}")
        return chosen, run_goal.Ctx()


def _goals(paths: HubPaths, today: dt.date, log: Log) -> tuple[list[Any], bool]:
    """This run's goals (``site_goal_crawl``) and whether a local model may
    rate borderline pages; a broken config means the classic crawl."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import frontier

    try:
        cfg = cfgmod.load(paths)
        goals = frontier.for_run(paths, cfg, today)
    except (OSError, ValueError) as exc:
        log(f"site goals skipped: {exc}")
        return [], False
    if goals:
        log(
            "site goals: "
            + ", ".join(f"{g.name} ({len(g.topics)} topics)" for g in goals)
        )
    return goals, bool(goals) and cfg.site_goal_model


def _conditional(site: dict[str, Any], g: Fetch, renderer: Any) -> Any:
    """Conditional GET for a public site; a page that needs the browser is
    rendered through ``g`` instead (``siteindex_render``)."""
    from workgraph.agents.study.siteindex import http, render

    if renderer is not None and (
        render.known(site["host"], renderer.extra)
        or (hasattr(renderer, "first") and renderer.first(site["host"]))
    ):
        return None  # always rendered (or learned): no plain download to compare

    def cond(url: str, etag: str, modified: str) -> http.Got:
        try:
            got = http.get(url, etag, modified)
        except OSError as exc:
            if renderer is None or not http.cert_error(exc):
                raise
            return http.Got(g(url), "", "")  # the browser reads it
        if (
            got.body is not None
            and renderer is not None
            and render.needs_render(got.body)
        ):
            got.body = g(url)
        return got

    return cond


def tick(
    paths: HubPaths,
    online: bool,
    account: str = "",
    log: Log = lambda m: None,
    today: dt.date | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """The scheduled slice; nothing without network (``refs_online``)."""
    today = today or clock.today()
    if not online:
        return {}
    if _read_today(paths, today.isoformat()) >= PAGES_PER_DAY:
        return {"stopped": "daily limit"}
    return run(
        paths,
        account=account,
        max_sites=SITES_PER_TICK,
        pages=PAGES_PER_TICK,
        minutes=TICK_SECONDS / 60,
        log=log,
        today=today,
        skip_done=True,
        **kw,
    )


def reminder_path(paths: HubPaths) -> Path:
    return store.root(paths) / "reminded.json"


def reminder_held(paths: HubPaths, now: dt.datetime) -> str:
    """Why the sign-in reminder waits now ("" = it may go out): the office
    hours you are in (``siteindex_signin_job.at_work``)."""
    from workgraph.agents.study.siteindex import signin_job as sjob

    return sjob.at_work(paths, now)


def remind(
    paths: HubPaths,
    today: dt.date,
    post: Callable[..., int] | None = None,
    log: Log = lambda m: None,
    waiting: list[str] | None = None,
    now: dt.datetime | None = None,
) -> int:
    """Once a day: a notification naming how many sites wait for your
    sign-in, and the command that opens them; clicking it opens the first
    sign-in pages (``squeue.OPEN_LINK``). ``waiting``: more sites the sign-in
    job could not sign in to (it never opens a window by itself). Returns how
    many wait.

    Never in office hours (``models hours``, office or work-from-home day):
    you cannot sign in then, and a morning reminder used up the day's one,
    so none came in the evening. It goes out with the first run after."""
    import json
    import time

    # the sign-in queue, most worth it first; a scheduled run stops reading
    # it before its time limit and sends the reminder on the next run
    # (killed at 900 s inside this scan, 2026-12-25 16:08)
    left = _left()
    end = None if left is None else time.monotonic() + left - STOP_MARGIN
    rows, complete = squeue.queue_until(paths, end)
    if not complete:
        log(
            "site sign-in reminder: time ran out while reading the sign-in "
            "queue; the next run sends it"
        )
        return 0
    hosts = [r["host"] for r in rows]
    extra = [h for h in dict.fromkeys(waiting or []) if h not in hosts]
    hosts += extra
    if not hosts:
        return 0
    p = reminder_path(paths)
    try:
        last = json.loads(p.read_text(encoding="utf-8")).get("day")
    except (OSError, ValueError, AttributeError):
        last = None
    if last == today.isoformat():
        return len(hosts)
    work = reminder_held(paths, now or clock.local())
    if work:
        log(
            f"site index: {len(hosts)} sites wait for your sign-in; "
            f"the reminder waits for the end of {work}"
        )
        return len(hosts)
    if post is None:
        from workgraph.agents.study import notifier

        def post(items: list[tuple[str, str]]) -> int:
            return notifier.post(paths, items, click=squeue.OPEN_LINK)

    shown = ", ".join(hosts[:4]) + (" ..." if len(hosts) > 4 else "")
    if extra:
        n = len(hosts)
        title = f"{n} site{'s wait' if n != 1 else ' waits'} for your sign-in"
        body = f"{shown}. Run: {squeue.COMMAND}"
    else:
        title, body = squeue.message(rows)
    post([(title, f"{body} (click to open the first {squeue.OPEN_N} sign-in pages)")])
    log(f"site index: {len(hosts)} sites wait for your sign-in ({shown})")
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps({"day": today.isoformat(), "waiting": len(hosts)}))
    return len(hosts)


def _left() -> float | None:
    """Seconds before the scheduler stops this run; None when run by hand."""
    from workgraph.agents.schedule import deadline

    return deadline.seconds_left()


def _upkeep_late(paths: HubPaths | None = None) -> str:
    """Why the post-crawl upkeep waits for the next run: the scheduler's
    time left is under what upkeep and cards need (``UPKEEP_SECONDS``, or
    longer when recent runs took longer: ``siteindex_budget``) plus the
    sign-in share; '' when it has time or the run was typed by hand."""
    left = _left()
    if paths is not None:
        from workgraph.agents.study.siteindex import budget

        return budget.late(
            paths, "upkeep", UPKEEP_SECONDS, left, SIGNIN_SECONDS + STOP_MARGIN
        )
    if left is None or left >= UPKEEP_SECONDS + SIGNIN_SECONDS + STOP_MARGIN:
        return ""
    return f"{max(0.0, left):.0f}s left of this run"


JUDGE_PER_RUN = 45  # sites a local model judges per job run (3 batches)


def review_step(paths: HubPaths, log: Log = lambda m: None) -> dict[str, Any]:
    """A local model judges the next sites the review rules cannot decide;
    with new verdicts the list and review-not-helpful.txt are rewritten (and
    flagged sites removed when ``site_review_remove`` is on). Background runs
    wait for the model hours: the model says no, nothing breaks."""
    from workgraph.agents.study.siteindex import list as siteindex_list
    from workgraph.agents.study.siteindex import review

    done, why = review.judge(paths, limit=JUDGE_PER_RUN)
    if done:
        log(f"site review: a local model judged {done} websites")
        siteindex_list.refresh(paths)
    elif why:
        log(f"site review: {why}")
    return {"judged": done, "stopped": why}


ALIVE_JOB = "study-sites-alive"
ALIVE_EVERY_DAYS = 1  # the command skips until the last check is this old


ALIVE_EVERY_MINUTES = 60  # hourly, around the clock: heal runs between full checks
HEAL_SECONDS = 300  # ``study site heal``: history, a job log tail, a few sites


# The commands moved to workgraph.agents.study.siteindex_job (ADR-0105); their
# old names stay reachable here, loaded on first use, so this module does not
# import it.
__getattr__, __dir__ = _moved_names(
    __name__,
    {
        "_doctor_deadline": "workgraph.agents.study.siteindex_job",
        "_keep_awake": "workgraph.agents.study.siteindex_job",
        "_sources_deadline": "workgraph.agents.study.siteindex_job",
        "advice_step": "workgraph.agents.study.siteindex_job",
        "alive_job": "workgraph.agents.study.siteindex_job",
        "doctor_step": "workgraph.agents.study.siteindex_job",
        "job": "workgraph.agents.study.siteindex_job",
        "schedule_job": "workgraph.agents.study.siteindex_job",
        "sources_step": "workgraph.agents.study.siteindex_job",
    },
)

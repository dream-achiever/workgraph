# SPDX-License-Identifier: Apache-2.0
"""The site loop of one index run (``siteindex_run.run``): every site in
plan order, one after the other or several at once (``siteindex_turns``).

Split out of :mod:`workgraph.agents.study.siteindex.run` (file size limit,
ADR-0105). Module names are read through that module at call time, so a
test that replaces ``siteindex_run.fetch`` or ``siteindex_run.crawl.crawl``
still reaches this loop.
"""

from __future__ import annotations

import contextlib
import contextvars
import sqlite3
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any

# one site's failure, never the run's: the network, or an index another
# writer holds ("database is locked" ended three whole runs, 2026-12-25/26)
SITE_ERRORS = (OSError, sqlite3.OperationalError)


def read(c: Any) -> None:
    """Read the run's sites; ``c`` carries the run's state (``run``'s
    locals of the same names). Fills ``c.out`` in place."""
    from workgraph.agents.study.learnsites import sites
    from workgraph.agents.study.siteindex import (
        crawl,
        outage,
        planner,
        run_goal,
        signin,
        store,
    )
    from workgraph.agents.study.siteindex import run as R
    from workgraph.agents.study.siteindex import signin_queue as squeue
    from workgraph.agents.study.siteindex import turns as siteindex_turns

    paths = c.paths
    out = c.out
    log = c.log
    today = c.today
    home = c.home
    is_signed = c.is_signed
    get = c.get
    live = c.live
    account = c.account
    signin_first = c.signin_first
    deadline = c.deadline
    pause = c.pause
    goals = c.goals
    gctx = c.gctx
    use_model = c.use_model
    pages = c.pages
    online = c.online
    max_sites = c.max_sites
    held = c.held
    picked = c.picked
    again = c.again
    order = c.order
    skip_done = c.skip_done
    goal_unlimited = c.goal_unlimited
    renderer = c.renderer
    between_sites = c.between_sites
    lanes = c.lanes
    slot_used = bool(c.slot_used)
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
            and R._ran_today(paths, s["host"], today.isoformat())
        ):
            if goal_unlimited and R._more_goal(paths, s["host"], today):
                again.append(s)
            return None
        signed = s["url"].startswith("https://") and is_signed(home, s["host"])
        base = get or R._fetch
        space = turns.spaced(pause)  # one site's requests, pause apart
        base = space(base)
        g = (
            sites.signed_fetch({"url": s["url"]}, log, base=base, live=live)
            if signed and get is None
            else base
        )
        # a session is there but cannot be read now (your sign-in window has the
        # profile, or your own Chrome is closed): public pages this time. Read as
        # "signed out" it put the site in the sign-in queue (2027-01-02)
        unread = bool(signed) and get is None and g is base
        if unread:
            signed = False
            log(f"site {s['host']}: your session cannot be read now; public pages")
        if signed and account:
            with store.connect(paths, s["host"]) as con:
                checked = store.get_meta(con, "account")
            if not checked or checked == "other":  # signed in again?
                got = signin.check(
                    paths, s, account, g, log, base if get is None else None
                )
                log(f"site {s['host']}: account check: {got}")
        if unread:
            with store.connect(paths, s["host"]) as con:
                old = (store.get_meta(con, "signin") or {}).get("state")
            if signin_first and old == "needs":
                out["waiting"].append(s["host"])
                return None
        elif signin_first:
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
        left = max(0.1, (deadline - R._now()) / 60)
        if s.get("slot") and not slot_used:
            slot_used = True  # the sites after it get the rest
            left = min(left, R.NEW_SLOT_S / 60)
        if renderer is not None:
            g = renderer.wrap(s, g)
        cond = R._conditional(s, g, renderer) if get is None and not signed else None
        if cond is not None:
            cond = space(cond)
        n = planner.pages_for(s, pages)
        if n != pages:
            log(f"site {s['host']}: {n} pages this run (yield x{s.get('page_factor')})")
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
            R._reached(paths, s, got)
        else:
            probe = online or outage.internet_up
            if probe():  # only this site is unreachable: on to the next
                log(f"site {s['host']}: unreachable; the next run tries again")
                R._mark_unreachable(paths, s, today)
            else:
                log("site index: the internet is down; waiting for it")
                with turns.away():
                    back = outage.wait_online(deadline, probe)
                if not back:
                    out["stopped"] = "offline"
                    log("site index: still offline; the next run goes on from here")
                else:
                    log("site index: the internet is back; going on")
                    job["left"] = max(0.1, (deadline - R._now()) / 60)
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
            store.set_meta(con, "signin", gate | {"public": signin.public_verdict(con)})
            R._remember_renders(con, renderer, s["host"], log)
        return False

    def failed(s: dict[str, Any], exc: Exception) -> None:
        # one site's failure never stops the run
        out["sites"].setdefault(s["host"], {})["error"] = R._site_error(
            paths, s, exc, today, log
        )
        with contextlib.suppress(Exception):
            close_between()

    def launch(job: dict[str, Any]) -> None:
        if pool is None:  # one site after the other, as before
            try:
                again_now = finish(job, crawl_site(job))
            except SITE_ERRORS as exc:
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
            except SITE_ERRORS as exc:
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
                if started() >= max_sites or R._now() >= deadline:
                    break
                if started() and deadline - R._now() < R.MIN_SITE_S:
                    log(
                        f"site index: under {R.MIN_SITE_S:.0f} s left; "
                        "the next run goes on"
                    )
                    break  # a site started now scores its queue and reads nothing
                if (
                    skip_done
                    and s.get("fresh")
                    and R._unreachable_today(paths, s, today)
                ):
                    continue  # a new bookmark that failed today: not every run
                if skip_done and R._resting(paths, s, today):
                    continue  # unreachable for days: tried again after a rest
                if s.get("slot") and slot_used:
                    continue  # one first pass a run; it keeps its planned place
                if s["host"] in {j["s"]["host"] for j in running.values()}:
                    continue  # never two threads on one site
                try:
                    job = prepare(s, second)
                except SITE_ERRORS as exc:
                    failed(s, exc)
                    continue
                if job is not None:
                    launch(job)
            while running:
                wait_one()
    finally:
        if pool is not None:
            pool.shutdown(wait=True)

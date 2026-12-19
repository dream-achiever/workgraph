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
import datetime as dt
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import featurelog
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import siteindex_crawl as crawl
from workgraph.agents.study import siteindex_planner as planner
from workgraph.agents.study import siteindex_practice as practice
from workgraph.agents.study import siteindex_run_goal as run_goal
from workgraph.agents.study import siteindex_signin as signin
from workgraph.agents.study import siteindex_signin_queue as squeue
from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study import sites
from workgraph.agents.study.feeds import Fetch
from workgraph.agents.study.siteindex_http import page as fetch
from workgraph.state import write_text_atomic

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
JOB_MINUTES = 6.0
MIN_SITE_S = 60.0  # do not start another site with less time than this left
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
    from workgraph.agents.study.siteindex_score import RELEVANT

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
) -> dict[str, Any]:
    """Index the next sites; per-site counts. When the internet drops, the
    run waits for it (until its time is up) and goes on where it stopped;
    ``out["stopped"] == "offline"`` when it never came back.

    ``goal_unlimited``: no count limit on goal pages (``crawl.crawl``), and a
    site that ran out of time today with goal pages left runs again, after
    every site that has not had its turn today (``_more_goal``)."""
    from workgraph.agents.study import siteindex_outage as outage

    today = today or dt.date.today()
    home = home or Path.home()
    is_signed = is_signed or (lambda h, host: signin.signed_in(h, host))
    deadline = time.monotonic() + minutes * 60
    renderer = None
    between_sites: Callable[[], None] = _nothing
    browser = contextlib.ExitStack()
    goals, use_model = _goals(paths, today, log)
    live: Callable[[str], dict[str, str]] | None = None
    if get is None:  # signed-in indexing reads the study Chrome's session
        from workgraph.agents.study import config as cfgmod
        from workgraph.agents.study import siteindex_autosignin as auto
        from workgraph.agents.study import siteindex_headless as headless
        from workgraph.agents.study import siteindex_render

        cfg = cfgmod.load(paths)
        # no browser up front: a headless one starts only when a page or a
        # study-profile session needs it, and closes when the run ends (§39.6)
        on = headless.OnDemand(paths, cfg.site_browser, cfg.site_profile, log)
        browser.callback(on.close)
        headless.close_orphan(log=log)  # an ended run's hidden Chrome blocks yours
        between_sites = on.close  # open only while a site needs it

        def _live(host: str) -> dict[str, str]:
            if not cfg.site_profile:  # no study profile: no session to read
                return {}
            return auto.live_cookies(host, start=on.up)

        live = _live

        # JavaScript-built pages (course platforms) are read in that browser
        renderer = siteindex_render.for_run(paths, cfg, log, start=on.up)
    with browser:
        from workgraph.agents.study import siteindex_blocklist, siteindex_discard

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
        chosen, gctx = _plan(paths, goals, chosen, log)
        chosen = _new_bookmarks_first(paths, chosen, today, log)
        out: dict[str, Any] = {"sites": {}, "cards": 0, "waiting": [], "skipped": []}
        picked = signin.choices(paths) if signin_first else {}
        from workgraph.agents.study import site_pause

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

        for s, second in order():
            if s["host"] in held:
                continue
            if len(out["sites"]) >= max_sites or time.monotonic() >= deadline:
                break
            if out["sites"] and deadline - time.monotonic() < MIN_SITE_S:
                log(f"site index: under {MIN_SITE_S:.0f} s left; the next run goes on")
                break  # a site started now scores its queue and reads nothing
            if skip_done and s.get("fresh") and _unreachable_today(paths, s, today):
                continue  # a new bookmark that failed today does not lead every run
            if skip_done and _resting(paths, s, today):
                continue  # unreachable for days: tried again after a rest
            try:
                if picked.get(s["host"]) == "skip":  # as gate, before any session
                    out["skipped"].append(s["host"])  # read (that may need a browser)
                    continue
                if (
                    skip_done
                    and not second
                    and not s.get("fresh")  # a new bookmark is read today
                    and _ran_today(paths, s["host"], today.isoformat())
                ):
                    if goal_unlimited and _more_goal(paths, s["host"], today):
                        again.append(s)
                    continue
                signed = s["url"].startswith("https://") and is_signed(home, s["host"])
                base = get or fetch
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
                        out["waiting" if state == "needs" else "skipped"].append(
                            s["host"]
                        )
                        continue  # signed in first: a site with sign-in waits for you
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
                if renderer is not None:
                    g = renderer.wrap(s, g)
                cond = (
                    _conditional(s, g, renderer) if get is None and not signed else None
                )
                n = planner.pages_for(s, pages)
                if n != pages:
                    log(
                        f"site {s['host']}: {n} pages this run "
                        f"(yield x{s.get('page_factor')})"
                    )
                while True:
                    out["sites"][s["host"]] = crawl.crawl(
                        paths,
                        s,
                        max_pages=n,
                        minutes=left,
                        get=g,
                        signed=bool(signed),
                        log=log,
                        pause=pause,
                        today=today,
                        goals=goals,
                        cond=cond,
                        boost=gctx.boost,
                        thin=gctx.thin,
                        sem=gctx.sem,
                        goal_unlimited=goal_unlimited,
                    )
                    if out["sites"][s["host"]].get("stopped") != outage.STOPPED:
                        _reached(paths, s, out["sites"][s["host"]])
                        break
                    probe = online or outage.internet_up
                    if probe():  # only this site is unreachable: on to the next
                        log(f"site {s['host']}: unreachable; the next run tries again")
                        _mark_unreachable(paths, s, today)
                        break
                    log("site index: the internet is down; waiting for it")
                    if not outage.wait_online(deadline, probe):
                        out["stopped"] = "offline"
                        log("site index: still offline; the next run goes on from here")
                        break
                    log("site index: the internet is back; going on")
                    left = max(0.1, (deadline - time.monotonic()) / 60)
                between_sites()
                run_goal.after_site(paths, s["host"], goals, gctx, log)
                if signed and squeue.after_crawl(
                    paths, s["host"], out["sites"][s["host"]], today.isoformat()
                ):
                    log(f"site {s['host']}: session expired; now in the sign-in queue")
                border = out["sites"][s["host"]].pop("border", [])
                if use_model and border:
                    from workgraph.agents.study import siteindex_score_model as sm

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
                if out.get("stopped") == "offline":
                    break
            except OSError as exc:  # one site's failure never stops the run
                out["sites"].setdefault(s["host"], {})["error"] = _site_error(
                    paths, s, exc, today, log
                )
                with contextlib.suppress(Exception):
                    between_sites()
    from workgraph import featurelog

    out["cards"] = 0
    if late := _upkeep_late():
        # the crawl used the run's time: upkeep and cards are resumable and
        # go on next run (study-sites killed at 900 s in them, 2026-12-17)
        log(f"site upkeep and cards wait for the next run: {late}")
        out["upkeep"] = "next run"
    else:
        with featurelog.span("goal-upkeep"):
            try:  # daily and weekly upkeep of the goal crawl never fails a run
                out["goal"] = run_goal.finish(paths, goals, gctx, today, log)
            except Exception as exc:
                _report.exception("study-sites", "run", exc)
                log(f"site goal upkeep skipped: {type(exc).__name__}: {exc}")
        with featurelog.span("cards"):
            out["cards"] = practice.cards(paths, day=today)
            try:  # postmortems -> STAR cards for behavioural rounds (§39.6)
                from workgraph.agents.study import siteindex_star

                out["cards"] += siteindex_star.cards(paths, day=today)
            except (OSError, ValueError) as exc:
                log(f"site STAR cards skipped: {exc}")
    if out["cards"]:
        log(f"site index: {out['cards']} new recall cards (deck {practice.DECK})")
    from workgraph.agents.study import siteindex_list

    siteindex_list.refresh(paths)  # sites-to-index.txt follows every run
    return out


def _new_bookmarks_first(
    paths: HubPaths, chosen: list[dict[str, Any]], today: dt.date, log: Log
) -> list[dict[str, Any]]:
    """Sites of new, unread bookmarks first (``siteindex_newmarks``); the
    planned order when that fails."""
    from workgraph.agents.study import siteindex_newmarks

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
    from workgraph.agents.study import siteindex_frontier as frontier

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
    from workgraph.agents.study import siteindex_http as http
    from workgraph.agents.study import siteindex_render as render

    if renderer is not None and render.known(site["host"], renderer.extra):
        return None  # always rendered: no plain download to compare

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
    today = today or dt.date.today()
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
    from workgraph.agents.study import siteindex_signin_job as sjob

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

    rows = squeue.queue(paths)  # the sign-in queue, most worth it first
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
    work = reminder_held(paths, now or dt.datetime.now())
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


def job(
    paths: HubPaths,
    online: bool,
    account: str = "",
    log: Log = lambda m: None,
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
    today = today or dt.date.today()
    if not online:
        return {}
    out: dict[str, Any] = {}
    cap = PAGES_PER_DAY if cfg is None else int(cfg.site_pages_per_day)
    # no count limit on goal pages (default): the daily page cap does not stop
    # the run; off-goal pages stay bounded per site and run (crawl.crawl)
    unlimited = cfg is not None and not getattr(cfg, "site_goal_limits", True)
    if unlimited or cap <= 0 or _read_today(paths, today.isoformat()) < cap:
        awake = _keep_awake(paths, cfg, log)
        from workgraph.agents.study import siteindex_heal

        # the hourly healer shortens the crawl's share after runs were killed
        minutes = siteindex_heal.crawl_minutes(paths, JOB_MINUTES)
        if minutes < JOB_MINUTES:
            log(f"site index: crawl share {minutes:g} min (runs were killed lately)")
        out = run(
            paths,
            account=account,
            max_sites=JOB_SITES,
            pages=JOB_PAGES,
            minutes=minutes,
            log=log,
            today=today,
            skip_done=True,
            goal_unlimited=unlimited,
            **kw,
        )
        if awake and out.get("stopped") == "offline":
            from workgraph.agents.study import siteindex_awake

            siteindex_awake.release(paths)  # offline: the Mac may sleep
    else:
        out = {"stopped": "daily limit"}
    out["review"] = review_step(paths, log)
    if cfg is not None and getattr(cfg, "site_signin_advice", True):
        out["advice"] = advice_step(paths, cfg, today, log)
    if cfg is not None and getattr(cfg, "site_sources_auto", False):
        out["sources"] = sources_step(paths, cfg, today, log)
    if cfg is not None and getattr(cfg, "site_doctor", True):
        out["doctor"] = doctor_step(paths, cfg, today, log, _doctor_deadline())
    left = _left()
    if (
        cfg is not None
        and out.get("stopped") != "offline"
        and left is not None
        and (left < SIGNIN_SECONDS + STOP_MARGIN)
    ):
        # below zero after a sleep: the Mac slept through the run (-1598s, 12-15)
        why = f"{left:.0f}s left of this run" if left > 0 else "the run's time is up"
        log(f"site sign-in waits for the next run: {why}")
    elif cfg is not None and out.get("stopped") != "offline":
        from workgraph.agents.study import siteindex_signin_job as sjob

        try:  # a browser problem never fails the index job
            out["signin"] = (signin_step or sjob.step)(paths, cfg, today, log)
        except (OSError, ValueError) as exc:
            log(f"site sign-in skipped: {type(exc).__name__}: {exc}")
    waiting = (out.get("signin") or {}).get("waiting") or []
    out["remind"] = remind(paths, today, post, log, list(waiting))
    return out


def _keep_awake(paths: HubPaths, cfg: Any, log: Log) -> bool:
    """``site_keep_awake``: no idle sleep while runs keep coming
    (``siteindex_awake``); never fails the job."""
    if cfg is None or not getattr(cfg, "site_keep_awake", False):
        return False
    from workgraph.agents.study import siteindex_awake

    got = siteindex_awake.hold(paths)
    if got == "started":
        log("site index: Mac kept from idle sleep while pages wait (caffeinate)")
    return got in ("started", "kept")


def sources_step(
    paths: HubPaths, cfg: Any, today: dt.date, log: Log = lambda m: None
) -> dict[str, Any]:
    """``site_sources_auto``: approve or reject the next suggested sites by
    meaning (``siteindex_sources.auto_decide``); approved ones are crawled
    from the next run (``extra_sites``). Never fails the job."""
    from workgraph.agents.study import goal_fit
    from workgraph.agents.study import siteindex_sources as sources

    # the doctor's and sign-in's shares stay free (``_doctor_deadline``): one
    # embedding call on a busy model server once waited past the scheduler's
    # limit (2026-12-18 15:30, killed at 900 s); by hand: no limit
    deadline = _sources_deadline()

    def stop() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    try:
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


def _left() -> float | None:
    """Seconds before the scheduler stops this run; None when run by hand."""
    from workgraph.agents.schedule import deadline

    return deadline.seconds_left()


def _upkeep_late() -> str:
    """Why the post-crawl upkeep waits for the next run: the scheduler's
    time left is under ``UPKEEP_SECONDS`` plus the sign-in share; '' when
    it has time or the run was typed by hand (no limit)."""
    left = _left()
    if left is None or left >= UPKEEP_SECONDS + SIGNIN_SECONDS + STOP_MARGIN:
        return ""
    return f"{max(0.0, left):.0f}s left of this run"


def _sources_deadline() -> float | None:
    """``time.monotonic()`` by which the sources step stops, leaving the
    doctor and sign-in steps their time; None when run by hand (no limit)."""
    left = _left()
    if left is None:
        return None
    return time.monotonic() + max(
        0.0, left - DOCTOR_SECONDS - SIGNIN_SECONDS - STOP_MARGIN
    )


def _doctor_deadline() -> float | None:
    """``time.monotonic()`` by which the doctor stops, leaving the sign-in
    step its time; None when run by hand (no limit)."""
    left = _left()
    if left is None:
        return None
    return time.monotonic() + max(0.0, left - SIGNIN_SECONDS - STOP_MARGIN)


def doctor_step(
    paths: HubPaths,
    cfg: Any,
    today: dt.date,
    log: Log = lambda m: None,
    deadline: float | None = None,
) -> dict[str, Any]:
    """``site_doctor``: the daily site doctor (``siteindex_doctor``): status
    report, failures that do not heal queued again, junk and off-goal pages
    out of search. Never fails the job. ``deadline``: the doctor's audit
    stops there and goes on next run."""
    from workgraph.agents.study import siteindex_doctor as doctor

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
    paths: HubPaths, cfg: Any, today: dt.date, log: Log = lambda m: None
) -> dict[str, Any]:
    """``site_signin_advice``: is each sign-in queue site and each site you
    are signed in to worth a login for your goal (``siteindex_signin_advice``).
    Its share is ``RUN_SECONDS``, taken only when the doctor and sign-in keep
    theirs; never fails the job."""
    from workgraph.agents.study import siteindex_signin_advice as advice

    left = _left()
    if left is not None and left < (
        advice.RUN_SECONDS + DOCTOR_SECONDS + SIGNIN_SECONDS + STOP_MARGIN
    ):
        return {"stopped": "time"}
    deadline = time.monotonic() + advice.RUN_SECONDS if left is not None else None
    try:
        return advice.daily(paths, cfg, today, log, deadline=deadline)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log(f"sign-in advice skipped: {type(exc).__name__}: {exc}")
        return {"error": str(exc)[:200]}


JUDGE_PER_RUN = 45  # sites a local model judges per job run (3 batches)


def review_step(paths: HubPaths, log: Log = lambda m: None) -> dict[str, Any]:
    """A local model judges the next sites the review rules cannot decide;
    with new verdicts the list and review-not-helpful.txt are rewritten (and
    flagged sites removed when ``site_review_remove`` is on). Background runs
    wait for the model hours: the model says no, nothing breaks."""
    from workgraph.agents.study import siteindex_list
    from workgraph.agents.study import siteindex_review as review

    done, why = review.judge(paths, limit=JUDGE_PER_RUN)
    if done:
        log(f"site review: a local model judged {done} websites")
        siteindex_list.refresh(paths)
    elif why:
        log(f"site review: {why}")
    return {"judged": done, "stopped": why}


def schedule_job() -> Any:
    """The `study-sites` job: every ``JOB_EVERY`` minutes with network, on
    wake and login. Only the site review uses a local model, and it waits
    for the model hours on its own (``HoursGate``)."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[
            Step(
                ["workgraph", "agents", "study", "site", "index", "--scheduled"],
                # the run, review, the doctor's slice, then sign-in to
                # waiting sites (siteindex_signin_job); each part sees the
                # time left (schedule.deadline) and stops before this limit
                int(JOB_MINUTES * 60) + 120 + DOCTOR_SECONDS + SIGNIN_SECONDS,
            )
        ],
        every_minutes=JOB_EVERY,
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


ALIVE_JOB = "study-sites-alive"
ALIVE_EVERY_DAYS = 1  # the command skips until the last check is this old


ALIVE_EVERY_MINUTES = 60  # hourly, around the clock: heal runs between full checks
HEAL_SECONDS = 300  # ``study site heal``: history, a job log tail, a few sites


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
        name=ALIVE_JOB,
        steps=[
            # first, and never failing: repair the index from the last day of
            # its runs (killed runs, page families a server always fails)
            Step(
                ["workgraph", "agents", "study", "site", "heal", "--scheduled"],
                HEAL_SECONDS,
            ),
            Step(
                ["workgraph", "agents", "study", "site", "alive", "--scheduled"],
                75 * 60,  # ~2,000 sites took 24 min, plus the archive lookups
            ),
        ],
        every_minutes=ALIVE_EVERY_MINUTES,
        requires=["network"],
        notify="failure",
        writes=["~/.agents/study/siteindex/alive.json"],
    )

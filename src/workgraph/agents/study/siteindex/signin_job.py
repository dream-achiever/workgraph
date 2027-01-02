"""Sign in from the scheduled site-index job (opt-in: config ``site_signin_job``,
``study site signin --in-job on``).

The sign-in queue (``siteindex_signin_queue``) used to wait for a command.
With this on, each `study-sites` run (in quiet or office hours only the
first part, in the hidden browser: you cannot sign in by hand then):

- checks in the hidden browser (``check_sessions``) whether your session still
  works on up to ``AUTO_PER_RUN`` queued sites not tried today. It clicks
  through Google's sign-in only with ``site_google_auto`` on and in a study
  window you have open, never in the hidden browser: Google sent suspicious
  sign-in alerts for that;
- opens the sign-in page of every queued site (then the sites `study site
  signin` lists, where signing in may unlock more) still not signed in (auto
  sign-in failed, the site is in ``site_noauto``, or auto sign-in cannot
  start) for you, once a day per site, at most ``OPEN_PER_RUN`` per run and
  ``OPEN_PER_DAY`` a day, and
  never while a tab of that site is still open. The next run's sign-in gate
  sees your session and indexes the site signed in.

A job starts a visible study Chrome only when ``site_signin_window`` is
``off-hours`` and it is now off hours (``start_window``: outside office hours
on a working day, office or work-from-home, any time on a weekend or
holiday): while one runs, macOS sends every launch of "Google Chrome" (Dock,
Spotlight, links) to it and your own profiles stay hidden; it closes itself
once you are signed in. Auto sign-in runs in the headless study browser
(closed after). Otherwise sign-in pages open only in a study window you
already have open; else the log names the waiting sites and `study site
signin --open N`.

Never types a password; a site that asks to subscribe, start a trial or pay is
indexed from public pages instead (``public``), as ``study site signin --auto``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import signin_window as window
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

STATE = "signin-job.json"
AUTO_PER_RUN = 3
OPEN_PER_RUN = 3
OPEN_PER_DAY = 6  # sign-in pages opened for you per day, all sites together
TODO_MAX = 20  # public sites where signing in may unlock more (signin.todo)
WAIT_S = 60.0
START_S = 60.0  # starting the study browser and its Google check, before any site
Log = Callable[[str], None]


def state_path(paths: HubPaths) -> Path:
    return store.root(paths) / STATE


def _load(paths: HubPaths) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(state_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(paths: HubPaths, data: dict[str, dict[str, str]]) -> None:
    p = state_path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def _tab_hosts() -> set[str]:
    """Hosts with a tab open in the study Chrome (empty when it is not running)."""
    from workgraph.agents.study.siteindex import autosignin as auto

    cdp = auto.Cdp()
    try:
        if not cdp.alive():
            return set()
        pages = cdp.pages()
    except (OSError, ValueError):
        return set()
    out = set()
    for _, url in pages:
        h = (urllib.parse.urlsplit(url).hostname or "").removeprefix("www.")
        if h:
            out.add(h)
    return out


def _window_open() -> bool:
    """Is a visible study Chrome running (one you opened)? A headless one from
    an index run does not count: it shows you nothing."""
    from workgraph.agents.study.siteindex import autosignin as auto
    from workgraph.agents.study.siteindex.headless import is_headless

    cdp = auto.Cdp()
    try:
        return cdp.alive() and not is_headless(cdp)
    except (OSError, ValueError):
        return False


def start_window(paths: HubPaths, cfg: Any, now: dt.datetime) -> str:
    """ "" when the job may start the study Chrome now to open sign-in pages,
    else why not (config ``site_signin_window``). ``off-hours``: any time on a
    holiday or a day without office hours (weekends); on a working day, in the
    office or working from home, only outside the office hours (``models
    hours``), when you are not at work."""
    if getattr(cfg, "site_signin_window", "never") != "off-hours":
        return "starting it is off (`study site signin --window off-hours`)"
    return at_work(paths, now)


def at_work(paths: HubPaths, now: dt.datetime) -> str:
    """ "" when you are free to sign in (no office hours now: a holiday, a
    day without them, or outside them), else the office hours you are in.
    Office or work-from-home day alike: at work, you cannot sign in."""
    from workgraph.agents.hub import holidays
    from workgraph.agents.hub import model_hours as mhours

    day = now.date()
    if holidays.reason(paths, day):
        return ""
    office = mhours.load_safe(paths)
    if office.any_time or mhours.WEEKDAYS[day.weekday()] not in office.days:
        return ""
    if office.open_at(now):
        return f"office hours ({office.label()})"
    return ""


def _seconds_left() -> float | None:
    from workgraph.agents.study.siteindex import run

    return run._left()


def _stop_margin() -> float:
    from workgraph.agents.study.siteindex import run

    return float(run.STOP_MARGIN)


def _worth_scanning(
    paths: HubPaths, sites: list[dict[str, Any]], queued: list[str]
) -> list[dict[str, Any]]:
    """The candidates ``signin.worth_opening`` can pick: queued, or with an
    index of their own (where a wall or another account shows)."""
    known = set(store.hosts(paths))
    wait = set(queued)
    return [
        s
        for s in sites
        if s["host"] in wait or store.folder(paths, s["host"]).name in known
    ]


HOPELESS_FAILS = 2


def _hopeless(row: dict[str, Any], entry: dict[str, Any]) -> bool:
    """A site with fewer walls than the gate's bar (its public pages are
    enough) where automatic sign-in already failed ``HOPELESS_FAILS`` times:
    not tried or opened again. contextual.ai has no sign-in of its own, only a
    link to its product app, and one page that forwards to a shop; it was
    tried 5 times and opened for the user (2026-12-27)."""
    from workgraph.agents.study.siteindex import signin as si

    return (
        0 < int(row.get("walls") or 0) < si.WALL_MIN
        and row.get("account") != "other"
        and int(entry.get("fails") or 0) >= HOPELESS_FAILS
    )


def with_todo(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    queued: list[str],
    end: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    log: Log = lambda m: None,
) -> list[str]:
    """``queued`` plus the sites listed by `study site signin` where signing
    in may unlock more (``signin.worth_opening``), best first. The job and
    ``signin --auto`` pick from this one list: before, `--auto` read the queue
    only and said "no site waits" while the job named 5 (2026-12-25)."""
    from workgraph.agents.study.siteindex import signin as si

    # only with a reason seen in the index (`worth_opening`, as `--open`).
    # Public sites with no wall (fly.io, techiedelight.com, vladmihalcea.com,
    # 2026-12-16) were opened for a sign-in they never need. A wall or another
    # account is known only for a site with an index, so only those and the
    # queued sites are scanned (415 of 2658, 2026-12-25)
    scan = _worth_scanning(paths, sites, queued)
    scan_end = None if end is None else end - START_S - WAIT_S
    rows = si.todo(
        paths, scan, Path.home(), len(scan), deadline=scan_end, clock=monotonic
    )
    if scan_end is not None and monotonic() >= scan_end:
        log(
            "site sign-in: time ran out while checking which sites need a "
            "sign-in; the rest are checked in the next run"
        )
    state = _load(paths)
    more = [
        r
        for r in rows
        if si.worth_opening(r, queued) and not _hopeless(r, state.get(r["host"], {}))
    ][:TODO_MAX]
    return list(dict.fromkeys([*queued, *(r["host"] for r in more)]))


def on_goal(
    paths: HubPaths,
    hosts: list[str],
    log: Log = lambda m: None,
    *,
    end: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    advisor: Any = None,
) -> list[str]:
    """``hosts`` without the ones the sign-in advice found off your goal on
    firm evidence (``signin_advice.off_goal``): no sign-in is spent there.

    A host the advice has no fresh answer for is judged first (until ``end``):
    the daily advice covers the queue and your signed-in sites only, so the
    sites `with_todo` adds (another account, a wall) went unjudged and a
    bookstore got an automatic sign-in (barnesandnoble.com, 2026-12-26)."""
    from workgraph.agents.study.siteindex import signin_advice as advice

    data = advice.load(paths)
    today = clock.today()
    new = [h for h in hosts if advice.due(data["hosts"].get(h), today)]
    judged = 0
    for h in new:
        if end is not None and monotonic() >= end:
            break
        advisor = advisor or advice.Advisor(paths)
        old = data["hosts"].get(h) or {}
        row = advisor.advise(h) | {"day": today.isoformat(), "todo": True}
        data["hosts"][h] = {
            k: old[k] for k in ("queue", "signed", "asked") if k in old
        } | row
        judged += 1
    if judged:
        advice.save(paths, data)
    off = advice.off_goal(paths)
    left_out = [h for h in hosts if h in off]
    if left_out:
        log(
            f"site sign-in: {len(left_out)} off-goal site(s) left out (sign-in "
            f"advice): {', '.join(left_out[:5])}"
        )
    return [h for h in hosts if h not in off]


# a failed automatic sign-in on one site is tried again after 1, 2, 4 ... 32
# days, not every day: ably.com timed out 7 runs in a row and
# engineering.klarna.com, with no Google button, said no-google 5 times
# (2026-12-25). A failure that is not the site's (Google wants your password,
# the browser closed, nothing could start) does not count.
SITE_FAILS = frozenset({"timeout", "no-google", "new-account", "no-tab"})
RETRY_MAX_DAYS = 32


def auto_due(entry: dict[str, Any], today: dt.date) -> bool:
    """May the job try automatic sign-in on this site today?"""
    return _rested(str(entry.get("auto") or ""), int(entry.get("fails") or 0), today)


def open_due(entry: dict[str, Any], today: dt.date) -> bool:
    """May the job open this site's sign-in page for you today? One you left
    1, 2, 3 ... times rests 1, 2, 4 ... 32 days (workat.tech was opened six
    days in a row, 2027-01-02); `signin --open` still opens it at once."""
    return _rested(str(entry.get("opened") or ""), int(entry.get("opens") or 0), today)


def _rested(last: str, fails: int, today: dt.date) -> bool:
    """Not today, and 1, 2, 4 ... ``RETRY_MAX_DAYS`` days after ``fails``."""
    if last == today.isoformat():
        return False
    fails = min(fails, 16)
    if not fails or not last:
        return True
    try:
        age = (today - dt.date.fromisoformat(last)).days
    except ValueError:
        return True
    return age >= min(1 << (fails - 1), RETRY_MAX_DAYS)


def record_auto(state: dict[str, Any], results: dict[str, str]) -> None:
    """Count site failures per host in ``state`` (``fails``); a sign-in or a
    paid answer clears the count."""
    for h, r in results.items():
        entry = state.setdefault(h, {})
        if r in SITE_FAILS:
            entry["fails"] = int(entry.get("fails") or 0) + 1
        elif r in ("signed", "paid"):
            entry.pop("fails", None)
            entry.pop("opens", None)


def remember(paths: HubPaths, results: dict[str, str], today: dt.date) -> None:
    """Save a `study site signin --auto` run in the job's state, as the job
    saves its own: tried today, failures counted for the back-off, signed
    today. Before, a hand run left no trace, so the job tried the same site
    again within the hour and a site that failed by hand never backed off
    (buffer.com, 2026-12-26)."""
    if not results:
        return
    day = today.isoformat()
    state = _load(paths)
    for h, r in results.items():
        entry = state.setdefault(h, {})
        entry["auto"] = day
        if r == "signed":
            entry["signed"] = day
        elif r == "needs-you":  # its page is open for you now
            entry["opened"] = day
    record_auto(state, results)
    _save(paths, state)


def _run_hidden(
    paths: HubPaths, sites: list[dict[str, Any]], account: str, **kw: Any
) -> dict[str, Any]:
    """Auto sign-in in the headless study browser only, even when you have a
    study window open: while you are away (quiet or office hours) nothing
    shows on your screen."""
    return _run_all_quietly(paths, sites, account, hidden=True, **kw)


def _run_all_quietly(
    paths: HubPaths,
    sites: list[dict[str, Any]],
    account: str,
    hidden: bool = False,
    asked: bool = False,
    **kw: Any,
) -> dict[str, Any]:
    """Auto sign-in from the job without ever starting a visible window: in
    your open study window if there is one, else in the headless study browser,
    closed again at the end. While a visible study Chrome runs, macOS sends
    every launch of Chrome (Dock, Spotlight, links) to it, so a job that left
    one open hid your own profiles. ``asked``: you typed the command, so the
    hidden browser may run for a moment while your own Chrome is closed.
    ``later``: your sign-in window has the profile, nothing was tried."""
    from workgraph.agents.study.siteindex import autosignin as auto
    from workgraph.agents.study.siteindex.headless import OnDemand

    if not hidden and kw.get("google") and _window_open():
        return auto.run_all(paths, sites, account, **kw)
    if window.visible(paths):
        return {"blocked": "your sign-in window is open", "later": True}
    od = OnDemand(
        paths,
        kw.get("browser", "Google Chrome"),
        kw.get("site_profile", ""),
        kw.get("log", lambda m: None),
        yours=(lambda: True) if asked else None,
    )
    kw["google"] = False  # never Google's sign-in from a hidden browser
    try:
        if not od.up():
            return {"blocked": "the headless study browser did not start"}
        return auto.run_all(paths, sites, account, drv=od.cdp, **kw)
    finally:
        od.close()


def check_sessions(
    paths: HubPaths, sites: list[dict[str, Any]], account: str, **kw: Any
) -> dict[str, Any]:
    """`study site signin --auto`, first half: which of ``sites`` still have a
    session that works. Looks only, in the hidden browser; nothing shows on
    your screen and Google is never reached (``core.google``)."""
    return _run_all_quietly(paths, sites, account, hidden=True, asked=True, **kw)


def open_waiting(
    paths: HubPaths,
    cfg: Any,
    sites: list[dict[str, Any]],
    home_page: Callable[[str], str],
    opener: Callable[..., str] | None = None,
) -> dict[str, str]:
    """`study site signin --auto`, second half: the sign-in page of each site
    in a window nobody drives. Host -> ``study``, ``everyday``, ``open`` (it
    waits in your window already) or '' (could not open)."""
    from workgraph.agents.study.siteindex import autosignin as auto

    out: dict[str, str] = {}
    for s in sites:
        if _has_tab(s["host"], window.open_hosts(paths)):
            out[s["host"]] = "open"
            continue
        site = s | {"url": re.sub(r"^http://", "https://", s["url"])}
        out[s["host"]] = (opener or auto.open_for_signin)(
            paths,
            auto.start_page(site, home_page(s["url"]), cfg.site_login or {}),
            home=Path.home(),
            browser=cfg.site_browser,
            site_profile=cfg.site_profile,
            account=cfg.site_account,
        )
    return out


def _has_tab(host: str, tabs: set[str]) -> bool:
    return any(t == host or t.endswith("." + host) for t in tabs)


def _home_page(url: str) -> str:
    from workgraph import report
    from workgraph.agents.study.feeds import fetch

    try:
        return fetch(url).decode("utf-8", errors="replace")
    except report.FETCH_ERRORS:  # a) a home page that does not answer
        return ""
    except Exception:  # c) anything else: recorded
        report.exception("study-signin", "read a home page")
        return ""


def step(
    paths: HubPaths,
    cfg: Any,
    today: dt.date,
    log: Log = lambda m: None,
    *,
    quiet: bool | None = None,
    sites: list[dict[str, Any]] | None = None,
    hosts: list[str] | None = None,
    auto_run: Callable[..., dict[str, Any]] | None = None,
    opener: Callable[..., str] | None = None,
    tabs: Callable[[], set[str]] = _tab_hosts,
    home_page: Callable[[str], str] = _home_page,
    window_open: Callable[[], bool] = _window_open,
    closer: Callable[[HubPaths], Any] | None = None,
    now: dt.datetime | None = None,
    seconds_left: Callable[[], float | None] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """One job run's sign-in work; what it did. After opening a page in the
    study window, ``closer`` (default: the real watcher, unless ``opener`` is
    a stand-in) closes that browser once you are signed in.

    Each part checks the scheduler's time left (``seconds_left``, None = typed
    by hand: no limit): the scan of sites stops in time for one automatic
    sign-in, automatic sign-in takes only the sites that fit, and pages are
    opened only while time is left. The scan stopped nowhere before: on
    2026-12-24/25 it ran past the 900 s limit four times."""
    from workgraph.agents.study.siteindex import autosignin as auto
    from workgraph.agents.study.siteindex import signin as si

    if not getattr(cfg, "site_signin_job", False):
        return {}
    left = (seconds_left or _seconds_left)()
    end = None if left is None else monotonic() + left - _stop_margin()
    when = now or clock.local()
    if quiet is None:
        quiet = cfg.in_quiet(when)
    # you cannot sign in by hand in quiet hours or at work (office hours,
    # office or work-from-home day): the automatic sign-in, which needs
    # nobody, still runs in the hidden browser; pages for you wait
    away = "quiet hours" if quiet else at_work(paths, when)
    if hosts is None:
        from workgraph.agents.study.siteindex import signin_queue as squeue

        # bounded like the scan below: it reads every index
        hosts = [r["host"] for r in squeue.queue_until(paths, end, monotonic)[0]]
    if sites is None:
        from workgraph.agents.study.siteindex import crawl

        sites = crawl.candidates(paths)
        hosts = with_todo(paths, sites, hosts, end, monotonic, log)
    # judging new sites leaves time for one automatic sign-in
    judge_end = None if end is None else end - START_S - WAIT_S
    hosts = on_goal(paths, hosts, log, end=judge_end, monotonic=monotonic)
    picked = si.choices(paths)
    by_host = {s["host"]: s for s in sites}
    todo = [
        by_host[h]
        for h in hosts
        if h in by_host and picked.get(h) not in ("skip", "public")
    ]
    if not todo:
        return {}
    day = today.isoformat()
    state = _load(paths)
    out: dict[str, Any] = {"auto": {}, "opened": []}

    want = [
        s
        for s in todo
        if not auto.no_auto(s["host"], cfg.site_noauto)
        and auto_due(state.get(s["host"], {}), today)
    ][:AUTO_PER_RUN]
    if want and cfg.site_account and end is not None:
        fit = max(0, int((end - monotonic() - START_S) // WAIT_S))
        if fit < len(want):  # the rest stay untried today: the next run has them
            if not fit:
                log(
                    "site sign-in: automatic sign-in waits for the next run: "
                    f"{max(0.0, end - monotonic()):.0f}s left of this run, it "
                    f"needs ~{START_S + WAIT_S:.0f}s"
                )
            want = want[:fit]
    if want and cfg.site_account:
        run = auto_run or (_run_hidden if away else _run_all_quietly)
        got = run(
            paths,
            want,
            cfg.site_account,
            browser=cfg.site_browser,
            wait_s=WAIT_S,
            site_profile=cfg.site_profile,
            noauto=cfg.site_noauto,
            login=cfg.site_login,
            log=log,
            fetch_home=home_page,
            google=bool(getattr(cfg, "site_google_auto", False)),
        )
        if got.get("blocked"):
            log(f"site sign-in: automatic sign-in cannot start: {got['blocked']}")
            out["blocked"] = got["blocked"]
        for s in want if not got.get("later") else ():
            state.setdefault(s["host"], {})["auto"] = day
        out["auto"] = dict(got.get("sites") or {})
        record_auto(state, out["auto"])
        paid = [h for h, r in out["auto"].items() if r == "paid"]
        if paid:  # never subscribe or pay: public pages only (`--undo HOST`)
            si.choose_many(paths, paid, "public")

    for h, r in out["auto"].items():
        if r == "signed":  # the queue drops it at the next index run's gate
            state.setdefault(h, {})["signed"] = day
    done = {h for h, r in out["auto"].items() if r in ("signed", "paid")}
    done |= {h for h, v in state.items() if v.get("signed") == day}
    open_now = tabs() | window.open_hosts(paths)
    opened_today = sum(1 for v in state.values() if v.get("opened") == day)
    why_not = start_window(paths, cfg, when)
    if away or (why_not and not window_open() and not window.visible(paths)):
        # start a visible study Chrome only when you allowed it for now: while
        # it runs, every launch of Chrome goes to it and your own profiles stay
        # hidden (it closes itself once you are signed in)
        waiting = [s["host"] for s in todo if s["host"] not in done]
        if away:
            out["stopped"] = away
        if waiting:
            out["waiting"] = waiting
            after = f" after {away}" if away else ""
            log(
                f"site sign-in: {len(waiting)} site(s) wait for you to sign in"
                f"{after} ({', '.join(waiting[:5])}): `workgraph agents study "
                f"site signin --open {min(len(waiting), OPEN_PER_RUN)}`"
            )
        _save(paths, state)
        return out
    for s in todo:
        if len(out["opened"]) >= OPEN_PER_RUN or opened_today >= OPEN_PER_DAY:
            break
        if end is not None and monotonic() >= end:
            log("site sign-in: pages to open wait for the next run (time is up)")
            break
        h = s["host"]
        if h in done or not open_due(state.get(h, {}), today):
            continue
        if _has_tab(h, open_now):
            continue  # you are signing in there already
        url = auto.start_page(s, home_page(s["url"]), cfg.site_login or {})
        where = (opener or auto.open_for_signin)(
            paths,
            url,
            home=Path.home(),
            browser=cfg.site_browser,
            site_profile=cfg.site_profile,
            account=cfg.site_account,
        )
        if where:
            entry = state.setdefault(h, {})
            entry["opened"] = day
            entry["opens"] = int(entry.get("opens") or 0) + 1  # type: ignore[assignment]
            out["opened"].append(h)
            opened_today += 1
            log(f"site {h}: opened {url} for you to sign in ({where} profile)")
            if where == "study":
                if closer is None and opener is None:
                    from workgraph.agents.study.siteindex import signin_close as sc

                    closer = sc.start
                if closer is not None:
                    closer(paths)
    _save(paths, state)
    return out

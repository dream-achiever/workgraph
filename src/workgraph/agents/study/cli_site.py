# SPDX-License-Identifier: Apache-2.0
"""``study site``: every bookmarked website indexed like a repo (ADR-0077 §39)."""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parsers(s: Any) -> None:
    p = s.add_parser(
        "site",
        help="Your bookmarked websites indexed like a repo: offerings, "
        "courses, questions, cheatsheets, search, sign-in",
    )
    sub = p.add_subparsers(dest="site_command")
    ca = sub.add_parser("candidates", help="Websites to index, most valuable first")
    ca.add_argument("--limit", type=int, default=30)
    ca.add_argument("--json", action="store_true")
    from workgraph.agents.study import cli_site_alive

    cli_site_alive.add_parser(sub)
    from workgraph.agents.study import cli_site_review

    cli_site_review.add_parser(sub)
    from workgraph.agents.study import cli_site_advise

    cli_site_advise.add_parser(sub)
    from workgraph.agents.study import cli_site_render

    cli_site_render.add_parser(sub)
    from workgraph.agents.study import cli_site_retry

    cli_site_retry.add_parser(sub)
    from workgraph.agents.study import cli_site_doctor

    cli_site_doctor.add_parser(sub)
    from workgraph.agents.study import cli_site_heal

    cli_site_heal.add_parser(sub)
    from workgraph.agents.study import cli_site_watch

    cli_site_watch.add_parser(sub)
    from workgraph.agents.study import cli_site_goal

    cli_site_goal.add_parser(sub)
    ix = sub.add_parser("index", help="Read the next pages of the next sites now")
    ix.add_argument("host", nargs="?", default="", help="only hosts containing this")
    ix.add_argument("--sites", type=int, default=3)
    ix.add_argument("--pages", type=int, default=40, help="pages per site")
    ix.add_argument("--minutes", type=float, default=10.0)
    ix.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    ix.add_argument(
        "--any-signin",
        action="store_true",
        help="also index sites that offer sign-in while you are not signed in",
    )
    ix.add_argument(
        "--rebuild",
        action="store_true",
        help="start the matching sites' indexes again from scratch",
    )
    ix.add_argument(
        "--no-signin",
        action="store_true",
        help="public pages only, even where you are signed in",
    )
    st = sub.add_parser(
        "status", help="Every index: progress, pages, queue, sign-in, graph size"
    )
    st.add_argument(
        "host", nargs="?", default="", help="only sites whose name contains this"
    )
    st.add_argument(
        "--blogs",
        action="store_true",
        help="only AI blogs and engineering blogs, with each group's progress "
        "and Medium company blogs one by one",
    )
    st.add_argument(
        "--days",
        type=int,
        default=7,
        help="progress per day for the last N days, with the root cause of "
        "each short day and what fixes it (0 = leave it out; default 7)",
    )
    st.add_argument(
        "--no-audit",
        action="store_true",
        help="leave out what the audits found (site doctor, random audit)",
    )
    of = sub.add_parser("offers", help="What one site offers (its map)")
    of.add_argument("host")
    of.add_argument("--json", action="store_true")
    ex = sub.add_parser("explore", help="Search your websites; passages with links")
    ex.add_argument("query")
    ex.add_argument("--host", default="")
    ex.add_argument("-k", type=int, default=8)
    ex.add_argument(
        "--goal", default="", help="only pages relevant to this goal (* = any goal)"
    )
    ex.add_argument("--json", action="store_true")
    pa = sub.add_parser("path", help="Learning path from one page/topic to another")
    pa.add_argument("host")
    pa.add_argument("start")
    pa.add_argument("end")
    xp = sub.add_parser("explain", help="One topic across all your websites")
    xp.add_argument("topic")
    si = sub.add_parser("signin", help="Sites where signing in unlocks more")
    si.add_argument(
        "--open", type=int, default=0, help="open the top N in your browser to sign in"
    )
    si.add_argument("--limit", type=int, default=20)
    si.add_argument(
        "--reopen",
        action="store_true",
        help="with --open: sites opened in the last 14 days keep their place",
    )
    si.add_argument(
        "--queue",
        action="store_true",
        help="the sites waiting for your sign-in, most pages unlocked first",
    )
    si.add_argument(
        "--check",
        action="store_true",
        help="check now which sites you are signed in to",
    )
    si.add_argument(
        "--public",
        default="",
        metavar="HOST",
        help="index HOST without signing in (no account there)",
    )
    si.add_argument(
        "--skip",
        default="",
        metavar="HOST",
        help="never index HOST; its indexed pages go to the Trash",
    )
    si.add_argument(
        "--skip-from",
        default="",
        metavar="FILE",
        help="never index the hosts in FILE (first word of each line; # comments; "
        "kept sites are left alone); their indexed pages go to the Trash",
    )
    si.add_argument(
        "--signin",
        default="",
        metavar="HOST",
        help="always wait for your sign-in on HOST (default: public first)",
    )
    si.add_argument(
        "--undo",
        default="",
        metavar="HOST",
        help="forget the public/skip/signin choice for HOST (back to public first)",
    )
    si.add_argument(
        "--auto",
        nargs="?",
        const="*",
        default="",
        metavar="HOST",
        help="sign in for you with Continue with Google (all waiting sites, or HOST)",
    )
    si.add_argument(
        "--allow-new",
        action="store_true",
        help="with --auto: also create an account where you have none yet",
    )
    si.add_argument("--wait", type=float, default=60.0, help="seconds per site")
    si.add_argument(
        "--in-job",
        choices=["on", "off"],
        help="on: the scheduled index run signs in to waiting sites itself and "
        "opens the sign-in page of the rest for you (outside quiet hours)",
    )
    si.add_argument(
        "--window",
        choices=["never", "off-hours"],
        help="off-hours: that run may also start the study Chrome to open "
        "sign-in pages: outside office hours on working days (office or "
        "WFH), any time on weekends and holidays (never: only into a study "
        "window you opened, the default)",
    )
    si.add_argument(
        "--no-auto",
        default="",
        metavar="SITE",
        help="never sign in to SITE automatically (host or name part, e.g. amazon)",
    )
    si.add_argument(
        "--allow-auto", default="", metavar="SITE", help="undo --no-auto for SITE"
    )
    si.add_argument(
        "--login-page",
        nargs=2,
        metavar=("HOST", "URL"),
        help="sign in to HOST at URL (e.g. its learner, not recruiter, login)",
    )
    si.add_argument(
        "--setup",
        action="store_true",
        help="once: sign in to Google in workgraph's study browser profile",
    )
    si.add_argument(
        "--done",
        action="store_true",
        help="close workgraph's study browser now (it also closes by itself "
        "once you are signed in or close its tabs)",
    )
    si.add_argument(  # the background watcher started after a sign-in page opens
        "--close-when-done", action="store_true", help=argparse.SUPPRESS
    )
    ac = sub.add_parser("account", help="The account you use on learning sites")
    ac.add_argument("email", nargs="?", default="")
    ac.add_argument("--clear", action="store_true")
    pf = sub.add_parser(
        "profile", help="The browser profile study signs in and indexes with"
    )
    pf.add_argument("name", nargs="?", default="", help="profile name, folder or email")
    pf.add_argument("--clear", action="store_true")
    sub.add_parser("today", help="Next lessons and a problem from your websites")
    sub.add_parser("week", help="This week's courses, lists and cheatsheets")
    pr = sub.add_parser("problems", help="Problems from your websites' lists")
    pr.add_argument("--limit", type=int, default=25)
    cd = sub.add_parser("cards", help="Cards from cheatsheets and questions now")
    cd.add_argument("--max", type=int, default=40)
    ic = sub.add_parser(
        "incidents",
        help="Postmortems from your websites as STAR outlines (behavioural rounds)",
    )
    ic.add_argument(
        "--cards", action="store_true", help="also add their STAR cards now"
    )
    ic.add_argument(
        "--pair",
        action="store_true",
        help="pair your own incident stories with postmortems of the same kind",
    )
    ic.add_argument("--json", action="store_true")
    dn = sub.add_parser("done", help="Mark a lesson or problem done")
    dn.add_argument("url")


def _site(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    cmd = args.site_command or "status"
    return {
        "candidates": _candidates,
        "index": _index,
        "status": _status,
        "offers": _offers,
        "explore": _explore,
        "path": _path,
        "explain": _explain,
        "signin": _signin,
        "account": _account,
        "profile": _profile,
        "today": _today,
        "week": _week,
        "problems": _problems,
        "cards": _cards,
        "done": _done,
        "alive": _alive,
        "review": _review,
        "advise": _advise,
        "render": _render,
        "retry": _retry,
        "doctor": _doctor,
        "heal": _heal,
        "watch": _watch,
        "incidents": _incidents,
        **dict.fromkeys(_goal_cmds(), _goal),
    }[cmd](args, paths, cfg)


def _incidents(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study import siteindex_star as star

    if args.pair:
        from workgraph.agents.study import siteindex_star_pair as pairmod

        pairs = pairmod.for_paths(paths)
        if args.json:
            print(json.dumps(pairs, indent=2))
        else:
            from workgraph.agents.study import siteindex_sources as sources

            on = "eng-blogs" in sources.load(paths)["packs"]
            print("\n".join(pairmod.lines(pairs, pack_on=on)))
        return 0
    found = star.incidents(paths)
    if args.json:
        print(json.dumps(found, indent=2))
    else:
        print("\n".join(star.lines(found)))
    if args.cards:
        print(f"{star.cards(paths)} new STAR cards (deck sites)")
    return 0


def _goal_cmds() -> tuple[str, ...]:
    from workgraph.agents.study import cli_site_goal

    return cli_site_goal.COMMANDS


def _goal(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_goal

    return cli_site_goal.run(args, paths, cfg)


def _render(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_render

    return cli_site_render.run(args, paths, cfg)


def _retry(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_retry

    return cli_site_retry.run(args, paths, cfg)


def _doctor(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_doctor

    return cli_site_doctor.run(args, paths, cfg)


def _heal(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_heal

    return cli_site_heal.run(args, paths, cfg)


def _watch(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_watch

    return cli_site_watch.run(args, paths, cfg)


def _review(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_review

    return cli_site_review.run(args, paths, cfg)


def _advise(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_advise

    return cli_site_advise.run(args, paths, cfg)


def _alive(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli_site_alive

    return cli_site_alive.run(args, paths, cfg)


def _candidates(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study import siteindex_crawl as crawl

    rows = crawl.candidates(paths)
    if args.json:
        print(json.dumps(rows[: args.limit], indent=1))
        return 0
    if not rows:
        print("no bookmarked websites yet: workgraph agents study bookmarks scan")
        return 0
    print(
        f"{len(rows)} websites from your bookmarks "
        f"({sum(1 for r in rows if r['home'])} bookmarked as a whole site)"
    )
    print(f"{'site':32} {'bkm':>4} {'whole':>5} {'budget':>6}  home")
    for r in rows[: args.limit]:
        print(
            f"{r['host'][:32]:32} {r['bookmarks']:>4} "
            f"{'yes' if r['whole'] else 'no':>5} "
            f"{r['budget']:>6}  {'yes' if r['home'] else ''}"
        )
    return 0


def _index(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_run

    if args.rebuild:
        if not args.host:
            raise ValueError("--rebuild needs a host (it starts that index again)")
        for h in siteindex_run.rebuild(paths, args.host):
            print(f"rebuilding {h}")
    if args.scheduled:
        if not cfg.site_index:
            return 0
        siteindex_run.job(paths, cfg.refs_online, cfg.site_account, log=print, cfg=cfg)
        return 0
    out = siteindex_run.run(
        paths,
        account="" if args.no_signin else cfg.site_account,
        only=args.host,
        max_sites=args.sites,
        pages=args.pages,
        minutes=args.minutes,
        log=print,
        is_signed=(lambda h, host: False) if args.no_signin else None,
        signin_first=not args.any_signin,
    )
    if not out["sites"]:
        print("no website matched" + (f" {args.host!r}" if args.host else ""))
        return 1
    print('next: workgraph agents study site offers <host>  |  site explore "<topic>"')
    return 0


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as gm
    from workgraph.agents.study import siteindex_left_out as lo
    from workgraph.agents.study import siteindex_query as q

    rows = q.status(paths)
    if getattr(args, "blogs", False):
        return _status_blogs(rows, (getattr(args, "host", "") or "").lower(), paths)
    pending = _not_started(paths, {r["host"] for r in rows})
    left = lo.left_out(paths, {r["host"] for r in rows} | set(pending), rows)
    if not rows and not pending and not left:
        print("no website indexed yet: workgraph agents study site index")
        return 0
    goals = frontier.for_run(paths, cfg)
    warn = gm.warning(paths, cfg.site_goal_crawl, None) if not goals else ""
    if warn:
        print(f"! {warn}\n")
    else:
        print(f"goals: {', '.join(g.name for g in goals)}\n")
    want = (getattr(args, "host", "") or "").lower()
    if want:
        rows = [r for r in rows if want in r["host"].lower()]
        pending = [h for h in pending if want in h.lower()]
        left = [(h, why) for h, why in left if want in h.lower()]
        if not rows and not pending and not left:
            print(f"no indexed website matches {want!r}")
            return 1
    # full host names, never cut: the column fits the longest one (30 to 50
    # wide); a rare longer name pushes only its own row to the right
    w = max([30, *(len(r["host"]) for r in rows), *map(len, pending)])
    w = min(50, max([w, *(len(h) for h, _ in left)]))
    dash = (
        f"{'-':>5} {'-':>5} {'-':>4} {'-':>7} {'-':>4} {'-':>4} {'-':>6} "
        f"{'-':>6} {'-':>6}"
    )
    print(
        f"{'site':{w}} {'done':>15} {'pages':>5} {'queue':>5} {'fail':>4} "
        f"{'refused':>7} {'wall':>4} {'gone':>4} {'nodes':>6} {'edges':>6} "
        f"{'signed':>6}  last"
    )
    for r in rows:
        print(
            f"{r['host']:{w}} {_bar(r['progress']):>15} "
            f"{r.get('indexed', r['ok']):>5} "
            f"{r['queued']:>5} {r.get('fixable', r['failed']):>4} "
            f"{r.get('refused', 0):>7} {r['signin']:>4} "
            f"{r['gone']:>4} {r['nodes']:>6} {r['edges']:>6} "
            f"{r['signed']:>6}  {r['last']}"
        )
    for h in pending:
        print(f"{h:{w}} {_bar(0.0):>15} {dash}  not started")
    for h, why in left:
        print(f"{h:{w}} {'-':>15} {dash}  {why}")
    _status_total(rows)
    if not want:
        _blog_summary(rows, paths)
    if pending:
        print(
            f"{len(pending)} more sites not started yet (listed in the order "
            "the indexer reaches them): workgraph agents study site index HOST "
            "starts one now"
        )
    if left:
        kinds: dict[str, int] = {}
        for _, why in left:
            k = why.split(":")[0]
            kinds[k] = kinds.get(k, 0) + 1
        top = sorted(kinds.items(), key=lambda x: -x[1])
        why_all = ", ".join(f"{k} {n}" for k, n in top)
        print(f"{len(left)} sites left out ({why_all}): the reason is on each row")
    print(
        f"{len(rows) + len(pending) + len(left)} websites in all: {len(rows)} "
        f"indexed, {len(pending)} not started, {len(left)} left out"
    )
    if want:
        for r in rows:
            _status_causes(r)
    if not getattr(args, "no_audit", False):
        _status_audit(paths, [r["host"] for r in rows] if want else [])
    _status_days(paths, int(getattr(args, "days", 7) or 0), want)
    return 0


def _status_audit(paths: HubPaths, hosts: list[str]) -> None:
    """What the audits found (``siteindex_status_audit``): for all sites, or
    for each indexed site of ``status HOST``. Status never fails on it."""
    from workgraph.agents.study import siteindex_status_audit as sa

    try:
        got = sa.load(paths)
        out = (
            [x for h in hosts for x in sa.host_lines(got, h)]
            if hosts
            else sa.lines(got)
        )
    except Exception as exc:  # the totals above still stand
        report.exception("study-sites", "_status_audit", exc)
        print(f"\naudit: not available ({type(exc).__name__}: {exc})")
        return
    print("\n".join(out))


def _status_days(paths: HubPaths, n: int, want: str) -> None:
    """Progress per day and why a day fell short (``siteindex_daily``)."""
    if n <= 0:
        return
    from workgraph.agents.study import siteindex_daily as daily

    try:
        rows = daily.days(paths, n, host=want)
    except Exception as exc:  # the totals above still stand
        report.exception("study-sites", "_status_days", exc)
        print(f"\nper day: not available ({type(exc).__name__}: {exc})")
        return
    print()
    print("\n".join(daily.lines(rows, host=want)))


def _blog_line(name: str, t: dict[str, Any]) -> str:
    return (
        f"{name}: {_bar(t['progress'])}  {t['sites']} sites "
        f"({t['finished']} with nothing left), {t['ok']} pages read, "
        f"{t['queued']} waiting, {t['failed']} failed"
    )


def _blog_groups(
    rows: list[dict[str, Any]], paths: HubPaths
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    from workgraph.agents.study import siteindex_blog_status as bs

    try:
        pubs = bs.publications(paths)
    except Exception:  # status still shows the sites themselves
        report.exception("study-sites", "_blog_groups")
        pubs = []
    return bs.split(rows), pubs


def _blog_summary(rows: list[dict[str, Any]], paths: HubPaths) -> None:
    """Two lines under the totals: AI and engineering blogs as groups."""
    from workgraph.agents.study import siteindex_blog_status as bs

    groups, pubs = _blog_groups(rows, paths)
    groups["engineering"] = groups["engineering"] + pubs
    print()
    for g, name in bs.GROUPS.items():
        print(_blog_line(name, bs.total(groups[g])))
    print("each blog: workgraph agents study site status --blogs")


def _status_blogs(rows: list[dict[str, Any]], want: str, paths: HubPaths) -> int:
    """Only the blogs: AI blogs, engineering blogs, Medium company blogs."""
    from workgraph.agents.study import siteindex_blog_status as bs

    groups, pubs = _blog_groups(rows, paths)
    if want:
        groups = {g: [r for r in v if want in r["host"]] for g, v in groups.items()}
        pubs = [r for r in pubs if want in r["host"]]
    if not any(groups.values()) and not pubs:
        print("no blog indexed yet" + (f" matches {want!r}" if want else ""))
        return 1 if want else 0
    every = [r for v in groups.values() for r in v] + pubs
    w = min(50, max([30, *(len(r["host"]) for r in every)]))
    head = (
        f"{'site':{w}} {'done':>15} {'pages':>5} {'queue':>5} {'fail':>4} "
        f"{'refused':>7}  last"
    )
    sections = [
        (bs.GROUPS["ai"], groups["ai"]),
        (bs.GROUPS["engineering"], groups["engineering"]),
    ]
    if pubs:
        sections.append(("Company blogs on Medium", pubs))
    for name, rs in sections:
        if not rs:
            continue
        print(f"{_blog_line(name, bs.total(rs))}\n{head}")
        for r in sorted(rs, key=lambda r: (r["progress"], -r["ok"])):
            print(
                f"{r['host']:{w}} {_bar(r['progress']):>15} "
                f"{r.get('indexed', r['ok']):>5} "
                f"{r['queued']:>5} {r.get('fixable', r['failed']):>4} "
                f"{r.get('refused', 0):>7}  "
                f"{r.get('last', '') or ('not read yet' if not r['ok'] else '')}"
            )
        print()
    eng = bs.total(groups["engineering"] + pubs)
    print(_blog_line("All engineering blogs (incl. Medium)", eng))
    print(
        "least done first; one blog's failures: workgraph agents study site status HOST"
    )
    return 0


def _not_started(paths: HubPaths, indexed: set[str]) -> list[str]:
    """Websites the indexer will read that have no index yet, in its order.
    Status must not fail when the list cannot be built, so it is then empty."""
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_signin as si

    try:
        hosts = [str(s["host"]) for s in crawl.candidates(paths)]
    except Exception:  # c) status still shows the indexed sites: record it
        report.exception("study-sites", "list sites not started")
        return []
    skip = {h for h, c in si.choices(paths).items() if c == "skip"}
    return [h for h in dict.fromkeys(hosts) if h not in indexed and h not in skip]


# what repairs each failure cause (siteindex_outage, siteindex_crawl)
CAUSE_FIX = {
    "blocked": "a bot block: read again from the site's feed or the Internet "
    "Archive every 7 days (4 times, then monthly for goal pages)",
    "short": "an empty answer: read again after 1, 7, 30 days (through the "
    "study browser when the page is built by JavaScript)",
    "network": "offline or unreachable: read again after 1, 7, 30 days",
    "tls": "a certificate Python refuses: read again through the study browser",
    "premium": "behind a paywall: read again after you sign in",
}


# pages a site refuses after every fix (``siteindex_query.refused``)
REFUSED_NOTE = (
    "still read again (blocked: weekly from the feed or the Internet Archive, "
    "4 times, then monthly for goal pages; short/network: after 7 and 30 "
    "days, then monthly for goal pages; other pages given up)"
)


def _joined(counts: dict[str, int]) -> str:
    return ", ".join(
        f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])
    )


def _status_causes(r: dict[str, Any]) -> None:
    """One site's failures by cause, with what repairs each."""
    gave = r.get("refused_causes") or {}
    print(f"\n{r['host']}: {r.get('fixable', r['failed'])} failed")
    for cause, n in sorted(r.get("causes", {}).items(), key=lambda kv: -kv[1]):
        if n - gave.get(cause, 0):
            fix = CAUSE_FIX.get(cause, "not retried")
            print(f"  {cause:9} {n - gave.get(cause, 0):>5}  {fix}")
    if gave:
        print(
            f"  site refuses after every fix: {r.get('refused', 0)} ({_joined(gave)})"
        )
        print(f"    {REFUSED_NOTE}")
    print(
        f"  healed by a retry in the last 7 days: {r.get('healed', 0)}; "
        f"queued for a retry now: {r.get('retrying', 0)}"
    )
    out = r.get("outcomes") or {}
    if out:
        print("  not failures: " + ", ".join(f"{k} {v}" for k, v in out.items()))


def _bar(share: float, width: int = 10) -> str:
    """'████░░░░░░  40%': how much of a site's known pages are handled."""
    full = min(width, max(0, round(share * width)))
    return "█" * full + "░" * (width - full) + f" {round(share * 100):>3}%"


def _status_total(rows: list[dict[str, Any]]) -> None:
    pages = sum(r.get("indexed", r["ok"]) for r in rows)
    offgoal = sum(r.get("offgoal", 0) for r in rows)
    queued = sum(r["queued"] for r in rows)
    failed = sum(r.get("fixable", r["failed"]) for r in rows)
    finished = sum(1 for r in rows if r["queued"] == 0)
    causes: dict[str, int] = {}
    gave: dict[str, int] = {}
    outcomes: dict[str, int] = {}
    for r in rows:
        refused = r.get("refused_causes") or {}
        for k, v in refused.items():
            gave[k] = gave.get(k, 0) + v
        for k, v in (r.get("causes") or {}).items():
            if v - refused.get(k, 0):
                causes[k] = causes.get(k, 0) + v - refused.get(k, 0)
        for k, v in (r.get("outcomes") or {}).items():
            outcomes[k] = outcomes.get(k, 0) + v
    top = sorted(causes.items(), key=lambda kv: -kv[1])
    why = ", ".join(f"{k} {v}" for k, v in top)
    healed = sum(r.get("healed", 0) for r in rows)
    retrying = sum(r.get("retrying", 0) for r in rows)
    print(
        f"\n{len(rows)} sites, {finished} with nothing left to read; "
        f"{pages} pages indexed, {queued} waiting, {failed} failed"
        + (f" ({why})" if why else "")
        + (
            f"\n{offgoal} pages read fit no goal of the latest version: "
            "kept out of the index (back if the goal changes, or with "
            "`study site mark URL useful`)"
            if offgoal
            else ""
        )
        + (
            f"\nsite refuses after every fix: {sum(gave.values())} ({_joined(gave)}); "
            + REFUSED_NOTE
            if gave
            else ""
        )
        + f"\nhealed by a retry in the last 7 days: {healed}"
        f"; queued for a retry now: {retrying}"
        + (
            "; not failures: " + ", ".join(f"{k} {v}" for k, v in outcomes.items())
            if outcomes
            else ""
        )
        + "\ndone = pages handled / (handled + waiting); "
        "the queue grows as new links are found\n"
        "one site's failures and what repairs them: "
        "workgraph agents study site status HOST"
    )


def _offers(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_query as q

    o = q.offers(paths, args.host)
    if args.json:
        print(json.dumps(o, indent=1, default=str))
        return 0
    off = o.get("offerings") or {}
    sign = o.get("signin") or {}
    print(
        f"{o['host']}: {o['pages'].get('ok', 0)} pages indexed, {o['queued']} queued, "
        f"{'signed in' if sign.get('signed') else 'public pages only'}"
        + _public_note(sign)
        + (f", account {o['account']}" if o.get("account") else "")
    )
    print(
        "offers: "
        + (", ".join(f"{k} {v}" for k, v in (off.get("kinds") or {}).items()) or "-")
    )
    items = off.get("items") or {}
    if items:
        print("holds:  " + ", ".join(f"{k} {v}" for k, v in items.items()))
    for kind, rows in (off.get("entry") or {}).items():
        if rows:
            print(
                f"  {kind}: "
                + "; ".join(f"{r['title'][:50]} <{r['url']}>" for r in rows[:2])
            )
    if o.get("core"):
        print("core topics: " + ", ".join(t for t, _ in o["core"][:15]))
    for c in (o.get("clusters") or [])[:5]:
        print(f"  cluster {c['label']}: {', '.join(c['topics'][:8])}")
    for c in (o.get("courses") or [])[:8]:
        print(f"  {c['kind']}: {c['title'][:60]} ({c['lessons']} items) <{c['url']}>")
    return 0


def _explore(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_query as q

    goal = getattr(args, "goal", "") or ("*" if cfg.goal_only else "")
    rows = q.explore(paths, args.query, args.host, args.k * (4 if goal else 1))
    if goal:
        from workgraph.agents.study import siteindex_coverage as cov

        rows = cov.rank(paths, rows, goal)[: args.k]
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    if not rows:
        print("nothing found in your indexed websites")
        return 1
    for r in rows:
        flags = " (archived copy)" if r.get("archived") else ""
        if "goal_score" in r:
            flags += f" (goal {r['goal_score']:.2f})"
        print(
            f"## {r['title'] or r['url']}  [{r['kind']}, {r['tier']}]"
            f"{flags}\n{r['url']}"
        )
        if r.get("in"):
            print(f"   in: {r['in']['title'][:70]}")
        if r.get("next"):
            print(f"   next: {r['next']['title'][:70]} <{r['next']['url']}>")
        print(f"   {r['snip']}\n")
    return 0


def _path(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_query as q

    rows = q.path(paths, args.host, args.start, args.end)
    if not rows:
        print("no path found between those in that site's index")
        return 1
    for i, r in enumerate(rows, 1):
        print(f"{i:>2}. [{r['kind']}] {r['title'][:70]} {r['url']}")
    return 0


def _explain(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_query as q

    o = q.explain(paths, args.topic, goal_only=cfg.goal_only)
    if not o["pages"] and not o["questions"] and not o["cheats"]:
        print(f"{args.topic!r} is not in your indexed websites yet")
        return 1
    print(
        f"{o['topic']}: on "
        + (", ".join(f"{h} ({n})" for h, n in o["sites"].items()) or "-")
    )
    for p in o["pages"]:
        print(f"  [{p['tier']}] {p['title'][:70]} ({p['kind']}) {p['url']}")
    for x in o["questions"]:
        print(f"  Q: {x['text'][:100]}  <{x['url']}>")
    for x in o["cheats"]:
        print(f"  cheat: {x['text'][:40]} = {x['back'][:80]}")
    return 0


def _public_note(sign: dict[str, Any]) -> str:
    v = sign.get("public") or {}
    if sign.get("signed") or v.get("enough") is None:
        return ""
    if v["enough"]:
        walls, tried = v.get("walls", 0), v.get("ok", 0) + v.get("walls", 0)
        return f" (public is enough: {walls} of {tried} pages behind sign-in)"
    return f" ({v.get('walls', 0)} pages behind sign-in: sign in to read them)"


_CLOSES = (
    "the study browser closes by itself once you are signed in (or when you "
    "close its tabs); close it now: `workgraph agents study site signin --done`"
)


def _signin(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_run, sites
    from workgraph.agents.study import siteindex_signin as si

    if getattr(args, "close_when_done", False):
        from workgraph.agents.study import siteindex_signin_close as sclose

        print(f"study browser watcher: {sclose.serve(paths)}")
        return 0
    if getattr(args, "done", False):
        from workgraph.agents.study import siteindex_signin_close as sclose

        print(
            "closed workgraph's study browser"
            if sclose.quit_now()
            else "workgraph's study browser is not open"
        )
        return 0
    if getattr(args, "in_job", None):
        cfg.site_signin_job = args.in_job == "on"
        cfgmod.save(paths, cfg)
        print(f"sign in from the scheduled index run: {args.in_job}")
        return 0
    if getattr(args, "window", None):
        from workgraph.agents.study import siteindex_signin_job as sjob

        cfg.site_signin_window = args.window
        cfgmod.save(paths, cfg)
        print(f"start the study browser for sign-in: {args.window}")
        if not cfg.site_signin_job:
            print("note: the scheduled run signs in only with `--in-job on`")
        import datetime as dt

        why = sjob.start_window(paths, cfg, dt.datetime.now())
        print("now: " + ("allowed" if not why else f"not now ({why})"))
        return 0
    if getattr(args, "queue", False):
        from workgraph.agents.study import siteindex_signin_queue as squeue

        print("\n".join(squeue.lines(squeue.queue(paths))))
        return 0
    if args.skip_from:
        from workgraph.agents.study import siteindex_list

        try:
            hosts = si.hosts_in(Path(args.skip_from).expanduser())
        except OSError as exc:
            print(f"cannot read {args.skip_from}: {exc}")
            return 1
        from workgraph.agents.study import siteindex_discard, siteindex_review

        siteindex_review.remember_kept(
            paths, siteindex_review.kept_in(Path(args.skip_from).expanduser())
        )
        keep = siteindex_review.kept(paths)  # sites you kept are never removed
        held = [h for h in hosts if h in keep]
        hosts = [h for h in hosts if h not in keep]
        gone = si.choose_many(paths, hosts, "skip")
        siteindex_list.refresh(paths)
        print(f"{len(hosts)} websites will never be indexed (undo one: --undo HOST)")
        if held:
            print(f"left alone, you kept them: {', '.join(held)}")
        if line := siteindex_discard.summary(gone):
            print(line)
        return 0
    for host, choice in (
        (args.public, "public"),
        (args.skip, "skip"),
        (args.signin, "signin"),
        (args.undo, ""),
    ):
        if host:
            from workgraph.agents.study import siteindex_list

            gone = si.choose(paths, host.lower().removeprefix("www."), choice)
            if host is args.undo:  # brought back: never removed automatically again
                from workgraph.agents.study import siteindex_review

                siteindex_review.remember_kept(paths, [host])
            print(f"{host}: " + (choice or "choice removed"))
            from workgraph.agents.study import siteindex_discard

            if line := siteindex_discard.summary(gone):
                print(line)
            siteindex_list.refresh(paths)
            return 0
    if args.no_auto or args.allow_auto:
        want = (args.no_auto or args.allow_auto).strip().lower().removeprefix("www.")
        rest = [p for p in cfg.site_noauto if p != want]
        cfg.site_noauto = sorted([*rest, want]) if args.no_auto else rest
        cfgmod.save(paths, cfg)
        print(f"no auto sign-in: {', '.join(cfg.site_noauto) or '(none)'}")
        return 0
    if args.login_page:
        host, url = args.login_page
        if not url.startswith("https://"):
            raise ValueError("the sign-in page must be an https:// URL")
        cfg.site_login[host.lower().removeprefix("www.")] = url
        cfgmod.save(paths, cfg)
        print(f"{host}: sign in at {url}")
        return 0
    if args.setup:
        from workgraph.agents.study import siteindex_autosignin as auto

        ok = auto.setup(paths, cfg.site_browser, cfg.site_profile)
        if ok:
            from workgraph.agents.study import siteindex_signin_close as sclose

            sclose.start(paths)
            print(_CLOSES)
        print(
            "opened Google sign-in in workgraph's study browser profile; sign in as "
            f"{cfg.site_account or 'your site account'}, then run "
            "`workgraph agents study site signin --auto`"
            if ok
            else f"could not open {cfg.site_browser}"
        )
        return 0 if ok else 2
    if args.auto:
        return _auto_signin(args, paths, cfg)
    if args.check:
        out = siteindex_run.run(
            paths,
            account=cfg.site_account,
            max_sites=args.limit,
            pages=0,
            minutes=10,
            log=lambda m: None,
        )
        signed = [h for h in out["sites"]]
        print(
            f"checked {len(signed) + len(out['waiting']) + len(out['skipped'])} sites: "
            f"{len(signed)} ready (signed in or no sign-in), "
            f"{len(out['waiting'])} wait for your sign-in"
        )
    waiting = si.waiting(paths)
    candidates = crawl.candidates(paths)
    for host, got in si.recheck_other(
        paths,
        candidates,
        cfg.site_account,
        Path.home(),
        lambda s: sites.signed_fetch({"url": s["url"]}, lambda m: None),
    ).items():
        if got != "other":
            print(f"{host}: your sign-in is seen now (account check: {got})")
    rows = si.todo(paths, candidates, Path.home(), args.limit)
    rows.sort(key=lambda r: (r["host"] not in waiting, -r["value"]))
    if not rows and not waiting:
        print("you are signed in to every site where it matters")
        return 0
    import datetime as dt

    today = dt.date.today().isoformat()
    recent = si.opened_recently(paths, today)

    def seen(r: dict[str, Any]) -> str:
        return f"  (opened {recent[r['host']]})" if r["host"] in recent else ""

    must = [r for r in rows if r["host"] in waiting]
    maybe = [
        r for r in rows if r["host"] not in waiting and si.worth_opening(r, waiting)
    ]
    nowall = [r for r in rows if r not in must and r not in maybe]
    if must or maybe or waiting:
        print(
            "Sign in to these in your browser (your own account; workgraph never "
            "sees a password). Public first: a site waits for sign-in only when "
            "its public pages miss content behind sign-in."
        )
    else:  # only sites with no wall are left: nothing for you to do (2026-12-16)
        print("you are signed in to every site where it matters")
    if must:
        print(f"Wait for your sign-in ({len(waiting)}; not indexed until you sign in):")
        for r in must:
            print(f"  {r['host']:32} <{r['url']}>{seen(r)}")
    if maybe:
        print("Indexed from public pages; signing in may unlock more:")
        for r in maybe:
            print(f"  {r['host']:32} {r['why']}  <{r['url']}>{seen(r)}")
    if nowall:
        print(
            f"No page behind a sign-in seen ({len(nowall)}; --open leaves them, "
            "sign in yourself if you like): " + ", ".join(r["host"] for r in nowall)
        )
    rows = must + maybe
    from workgraph.agents.study import siteindex_autosignin as auto

    if args.open and not getattr(args, "reopen", False):
        # sites not opened lately go first; one opened lately is still on the
        # list only because you are still not signed in, so it opens after them
        fresh = [r for r in rows if r["host"] not in recent]
        again = [r for r in rows if r["host"] in recent]
        rows = fresh + again
        left = max(0, args.open - len(fresh))
        if again and left:
            print(
                f"still not signed in, opened again ({min(left, len(again))}): "
                + ", ".join(r["host"] for r in again[:left])
            )
        elif again:
            print(
                f"opened in the last {si.OPENED_DAYS} days, after these "
                f"({len(again)}): {', '.join(r['host'] for r in again)} "
                "(first: --reopen)"
            )
    in_study = False
    done: list[str] = []
    for r in rows[: max(0, args.open)]:
        where = auto.open_for_signin(
            paths,
            r["url"],
            home=Path.home(),
            browser=cfg.site_browser,
            site_profile=cfg.site_profile,
            account=cfg.site_account,
        )
        in_study = in_study or where == "study"
        if where:
            done.append(r["host"])
        print(
            f"opened {r['url']} ({where} profile)"
            if where
            else f"could not open {r['url']}"
        )
    si.mark_opened(paths, done, today)
    if in_study:
        from workgraph.agents.study import siteindex_signin_close as sclose

        sclose.start(paths)
        print(_CLOSES)
    print(
        "no account on a site? `study site signin --public <host>`; "
        "not wanted: `--skip <host>`"
    )
    if not cfg.site_account:
        print("tip: `study site account <email>` checks each site shows your account")
    return 0


def open_from_link(paths: HubPaths, cfg: cfgmod.StudyConfig, n: int) -> int:
    """The sign-in reminder was clicked: exactly `study site signin --open N`,
    summed up in one line (the notifier app shows it as a banner)."""
    import io
    import urllib.parse

    p = argparse.ArgumentParser()
    add_parsers(p.add_subparsers(dest="command"))
    args = p.parse_args(["site", "signin", "--open", str(max(0, n))])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = _signin(args, paths, cfg)
    text = buf.getvalue()
    hosts = [
        urllib.parse.urlsplit(line.split()[1]).hostname or line.split()[1]
        for line in text.splitlines()
        if line.startswith("opened ") and len(line.split()) > 1
    ]
    if hosts:
        print(f"{len(hosts)} opened: {', '.join(hosts)}. Sign in there.")
    elif "signed in to every site" in text:
        print("you are signed in to every site where it matters")
    else:
        print("nothing opened: run `workgraph agents study site signin --open 3`")
    return code


def _auto_signin(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study import siteindex_autosignin as auto
    from workgraph.agents.study import siteindex_crawl as crawl
    from workgraph.agents.study import siteindex_signin as si
    from workgraph.agents.study import siteindex_signin_queue as squeue

    want = args.auto.lower().removeprefix("www.")
    waiting = set(si.waiting(paths)) | set(squeue.worth(paths))
    sites = [
        s
        for s in crawl.candidates(paths)
        if (want in s["host"] if want != "*" else s["host"] in waiting)
    ][: args.limit]
    manual = [s["host"] for s in sites if auto.no_auto(s["host"], cfg.site_noauto)]
    sites = [s for s in sites if s["host"] not in manual]
    for h in manual:
        print(f"  {h:30} no auto sign-in (your choice): sign in yourself")
    if not sites:
        print("no site waits for auto sign-in")
        return 0

    def home_page(url: str) -> str:
        from workgraph.agents.study.feeds import fetch

        try:
            return fetch(url).decode("utf-8", errors="replace")
        except report.FETCH_ERRORS:  # a) a home page that does not answer
            return ""
        except Exception:  # c) anything else: record it
            report.exception("study-sites", "read a home page for sign-in")
            return ""

    out = auto.run_all(
        paths,
        sites,
        cfg.site_account,
        browser=cfg.site_browser,
        allow_new=args.allow_new,
        wait_s=args.wait,
        site_profile=cfg.site_profile,
        noauto=cfg.site_noauto,
        login=cfg.site_login,
        log=print,
        fetch_home=home_page,
    )
    from workgraph.agents.study import siteindex_signin_close as sclose

    # run_all may have opened a visible study Chrome: close it once you are done
    # (it would otherwise catch every Dock click on Chrome); no-op when none runs
    if sclose.start(paths):
        print(_CLOSES)
    if out.get("blocked"):
        print(f"auto sign-in cannot start: {out['blocked']}")
        return 2
    got = out["sites"]
    if not got:
        return 0
    ok = [h for h, r in got.items() if r == "signed"]
    print(f"signed in to {len(ok)} of {len(got)} sites (study browser profile)")
    hints = {
        "needs-you": "Google asks for a password or code: sign in once yourself",
        "new-account": "no account yet: rerun with --allow-new, or --public HOST",
        "paid": "asks to subscribe, start a trial or pay: workgraph never does; "
        "indexed from public pages (--public HOST)",
        "no-google": "no Continue with Google button: sign in yourself",
        "timeout": "did not finish in time: rerun with a longer --wait",
        "no-tab": "could not open the site",
        "closed": "the study browser closed during sign-in: rerun the same command",
    }
    for h, r in got.items():
        if r != "signed":
            print(f"  {h:30} {r:12} {hints.get(r, '')}")
    paid = [h for h, r in got.items() if r == "paid"]
    if paid:  # never asked again: public pages only (`--undo HOST` reverts)
        si.choose_many(paths, paid, "public")
    if ok:
        print("next index run reads these signed in: `study site index`")
    return 0


def _account(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    if args.clear:
        cfg.site_account = ""
    elif args.email:
        if "@" not in args.email:
            raise ValueError("give an email address")
        cfg.site_account = args.email.strip()
    else:
        print(f"site account: {cfg.site_account or '(not set)'}")
        return 0
    cfgmod.save(paths, cfg)
    print(
        "site account "
        + (
            "cleared"
            if args.clear
            else "saved in your study config (compared on this Mac only, never sent)"
        )
    )
    return 0


def _profile(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_autosignin as auto

    if args.clear or args.name:
        cfg.site_profile = "" if args.clear else args.name.strip()
        cfgmod.save(paths, cfg)
    study = auto.study_profile(paths, cfg.site_profile)
    if study:
        print(f"site profile: {cfg.site_profile}")
        print(
            f"  uses workgraph's study {cfg.site_browser} ({study}): sign-in, "
            "re-sign-in, auto sign-in and signed-in indexing"
        )
        return 0
    known = auto.profiles(Path.home(), cfg.site_browser)
    folder = auto.profile_for(
        Path.home(), cfg.site_browser, cfg.site_profile, cfg.site_account
    )
    print(f"site profile: {cfg.site_profile or '(not set: the site account profile)'}")
    if folder:
        name, email = known.get(folder, ("", ""))
        print(
            f"  uses {cfg.site_browser} {folder} "
            f"({name or '?'}, {email or 'no Google'})"
        )
        return 0
    print(f"  {cfg.site_browser} has no such profile yet; known:")
    for f, (name, email) in sorted(known.items()):
        print(f"    {f:12} {name:28} {email}")
    print(
        "  (a new profile shows up once Chrome saves it: open it once, or quit Chrome)"
    )
    return 0 if args.name or args.clear else 1


def _today(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_practice as pr

    t = pr.today(paths)
    if not any(t.values()):
        print("nothing yet: index some websites first (study site index)")
        return 0
    for r in t["lessons"]:
        print(
            f"lesson {r['n']}/{r['of']} of {r['course'][:50]} ({r['host']}): "
            f"{r['lesson'][:60]} <{r['url']}>"
        )
    for r in t["problems"]:
        print(f"problem: {r['title'][:70]} <{r['url']}>")
    print("mark done: workgraph agents study site done <url>")
    return 0


def _week(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_practice as pr

    rows = pr.week(paths)
    if not rows:
        print("no course, list or cheatsheet indexed yet")
        return 0
    for r in rows:
        print(
            f"{r['host']}: {r['what']} {r['title'][:60]} "
            f"({r['left']} left) <{r['url']}>"
        )
    return 0


def _problems(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study import siteindex_practice as pr

    for r in pr.problems(paths, args.limit):
        d = f" [{r['difficulty']}]" if r.get("difficulty") else ""
        print(f"{r['host']}: {r['title'][:70]}{d} <{r['url']}>")
    return 0


def _cards(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_practice as pr

    n = pr.cards(paths, args.max)
    print(f"{n} new recall cards in deck '{pr.DECK}' (reviewed by `study review`)")
    return 0


def _done(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_practice as pr

    pr.mark_done(paths, args.url)
    print("marked done")
    return 0


HANDLERS = {"site": _site}

# SPDX-License-Identifier: Apache-2.0
"""``study history``, ``study target`` and ``study readiness`` (ADR-0077 §33-34)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.browser import history
from workgraph.agents.study.pack import targets

KINDS = ("read", "leetcode", "problem", "video", "job")


def add_parsers(s: Any) -> None:
    h = s.add_parser(
        "history",
        help="Learn from your browser history: recall what you read (opt-in, local)",
    )
    sub = h.add_subparsers(dest="history_command", required=True)
    on = sub.add_parser("on", help="Turn it on for one or more browser profiles")
    on.add_argument(
        "--profile",
        action="append",
        default=[],
        metavar="EMAIL_OR_FOLDER",
        help="profile to read (repeat for more; default: every profile)",
    )
    on.add_argument(
        "--deny",
        action="append",
        default=[],
        metavar="HOST",
        help="never keep pages of this host (e.g. your employer's domain)",
    )
    sub.add_parser("off", help="Stop reading history (kept data stays until forget)")
    sub.add_parser("profiles", help="Browser profiles found on this Mac")
    sub.add_parser("sync", help="Read new visits now")
    sub.add_parser(
        "rebuild", help="Read the browser's whole history again with today's rules"
    )
    ex = sub.add_parser(
        "explain", help="Per site: what your history rules keep and drop, and why"
    )
    ex.add_argument("-n", type=int, default=25, help="sites (default 25)")
    ex.add_argument("--json", action="store_true")
    im = sub.add_parser(
        "import",
        help="Add older history from a Google Takeout export (Chrome keeps ~90 days)",
    )
    im.add_argument("file", help="takeout-*.zip or its Chrome/History.json")
    sh = sub.add_parser("show", help="What was kept, newest first")
    sh.add_argument("--kind", choices=[*KINDS, "search"])
    sh.add_argument("-n", type=int, default=15)
    rc = sub.add_parser("recall", help="Write recall cards for recent reading now")
    rc.add_argument("-n", type=int, default=3, help="pages (default 3)")
    tx = sub.add_parser(
        "texts", help="Keep private copies of pages you read: they back the answers"
    )
    tx.add_argument("-n", type=int, default=20, help="pages at most (default 20)")
    sub.add_parser("forget", help="Delete everything kept from history")

    t = s.add_parser("target", help="Companies you interview with: rounds, date, plan")
    ts = t.add_subparsers(dest="target_command", required=True)
    a = ts.add_parser("add", help="Add or replace a target company")
    a.add_argument("company")
    a.add_argument("--role", default="", help="job title (guesses the rounds)")
    a.add_argument("--date", default="", help="interview day, YYYY-MM-DD")
    a.add_argument(
        "--rounds",
        default="",
        help=f"comma list from {','.join(targets.ROUNDS)} (default: from the role)",
    )
    ts.add_parser("list", help="Targets: yours, career jobs, applied in history")
    rm = ts.add_parser("remove", help="Remove a target you added")
    rm.add_argument("company")
    jd = ts.add_parser("jd", help="Read the job posting: skills and rounds it asks")
    jd.add_argument("company")
    jd.add_argument("--url", default="", help="posting URL (default: the target's)")
    jd.add_argument("--apply", action="store_true", help="add its rounds")
    pl = ts.add_parser("plan", help="Day-by-day plan up to the interview")
    pl.add_argument(
        "company",
        nargs="?",
        default=argparse.SUPPRESS,
        help="default: the active target",
    )
    pl.add_argument("--company", default=None, help="same as COMPANY")
    pl.add_argument("--days", type=int, default=14)
    gt = ts.add_parser("gate", help="Go / no-go a week before the interview")
    gt.add_argument(
        "company",
        nargs="?",
        default=argparse.SUPPRESS,
        help="default: the active target",
    )
    gt.add_argument("--company", default=None, help="same as COMPANY")

    r = s.add_parser("readiness", help="Per interview round: ready, close or gap")
    r.add_argument(
        "company",
        nargs="?",
        default=argparse.SUPPRESS,
        help="that target's rounds (default: active)",
    )
    r.add_argument("--company", default=None, help="same as COMPANY")
    r.add_argument("--rounds", default="", help="comma list instead of a target's")
    r.add_argument("--json", action="store_true")
    s.add_parser("practice", help="The one graded answer to give today (weakest round)")
    ld = s.add_parser(
        "ladder", help="Foundation -> intermediate -> expert: where each role stands"
    )
    ld.add_argument("--json", action="store_true")
    gt = s.add_parser(
        "gate",
        help="Is each daily pack correct, grounded and on goal? (8 checks, streak)",
    )
    gt.add_argument("--days", type=int, default=7, help="packs to show (default 7)")
    se = s.add_parser(
        "session", help="Daily 25 minutes: recall, DSA plan, mock, story (one command)"
    )
    se.add_argument("--plan", action="store_true", help="show the steps, run nothing")


def _history(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.commands import cli

    cmd = args.history_command
    hc = history.config(paths)
    if cmd == "profiles":
        for browser, name, who in history.profiles(Path.home()):
            print(f"{browser:9} {name:12} {who or '-'}")
        return 0
    if cmd == "on":
        if args.profile and not history.files(Path.home(), args.profile):
            raise ValueError(
                f"no browser profile {args.profile}; see `study history profiles`"
            )
        hc.update(enabled=True, profiles=args.profile or hc["profiles"])
        hc["deny"] = sorted({*hc["deny"], *(d.lower() for d in args.deny)})
        history.save_config(paths, hc)
        print(
            f"history on: profiles {', '.join(hc['profiles']) or 'all'}; "
            f"deny {', '.join(hc['deny']) or '-'}"
        )
        out = history.sync(paths, log=cli._log)
        print(json.dumps(out))
        return 0
    if cmd == "off":
        hc["enabled"] = False
        history.save_config(paths, hc)
        print("history off (kept pages stay; `study history forget` deletes them)")
        return 0
    if cmd == "forget":
        shutil.rmtree(history.folder(paths), ignore_errors=True)
        print(f"deleted {history.folder(paths)}; history is off")
        return 0
    if not hc["enabled"]:
        raise ValueError("history is off; turn it on: study history on --profile EMAIL")
    if cmd == "rebuild":
        print(json.dumps(history.rebuild(paths, log=cli._log)))
        return 0
    if cmd == "sync":
        print(json.dumps(history.sync(paths, log=cli._log)))
        return 0
    if cmd == "explain":
        rep = history.explain(paths, top=max(1, args.n))
        if args.json:
            print(json.dumps(rep, indent=2))
            return 0
        print(f"{rep['pages']} pages the browser knows; kept {rep['kept']}")
        for outcome, n in rep["totals"].items():
            print(f"  {n:6}  {outcome}")
        print("\nBy site (kept / dropped, why):")
        for h in rep["hosts"]:
            parts = [f"{k} {v}" for k, v in h.items() if k != "host"]
            print(f"  {h['host'][:34]:34} {'; '.join(parts)}")
        print(
            "\nA learning site dropped as 'not a learning site'? "
            "`study sites add URL`; a site you never want: "
            "`study history on --deny HOST`"
        )
        return 0
    if cmd == "import":
        out = history.import_takeout(paths, Path(args.file).expanduser(), cli._log)
        print(json.dumps(out))
        return 0
    if cmd == "recall":
        from workgraph.agents.study.browser import history_recall
        from workgraph.agents.study.feeds import fetch

        rt, roles = cli._models(paths, cfg)
        n = history_recall.run(
            paths,
            cli._chat(rt),
            roles.writer,
            log=cli._log,
            get=fetch if cfg.refs_online else None,
            limit=max(1, args.n),
        )
        print(f"{n} recall card(s) added to deck:{history_recall.DECK}")
        return 0
    if cmd == "texts":
        from workgraph.agents.study.browser import history_recall
        from workgraph.agents.study.feeds import fetch

        if not cfg.refs_online:
            raise ValueError("references are off: study config --refs on")
        n = history_recall.keep_texts(paths, fetch, max(1, args.n), log=cli._log)
        have = len(history_recall.read_texts(paths))
        print(f"kept {n} new page copies; {have} pages you read now back answers")
        return 0
    data = history.load(paths)
    if args.kind == "search":
        rows = sorted(
            data["searches"].items(), key=lambda kv: kv[1]["last"], reverse=True
        )
        for term, r in rows[: args.n]:
            src = " (ai chat)" if r.get("source") == "chat" else ""
            print(f"{r['last']}  x{r['n']:<3} {term}{src}")
        return 0
    counts: dict[str, int] = {}
    for r in data["pages"].values():
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    print(
        f"kept: {json.dumps(counts)}; searches {len(data['searches'])}; "
        f"synced {data.get('synced', 'never')}"
    )
    for kind in [args.kind] if args.kind else KINDS:
        rows = history.of_kind(data, kind)[: args.n]
        if rows:
            print(f"\n{kind}:")
        for url, r in rows:
            extra = f" [{r.get('company')}]" if kind == "job" else ""
            extra = f" [{r.get('judge')}]" if kind == "problem" else extra
            cards = f" cards {r['cards']}" if r.get("cards") else ""
            link = str(r.get("url") or url)
            title = str(r.get("title", ""))[:70]
            print(f"  {r['last']}  {title}{extra}{cards}\n    {link[:110]}")
    return 0


def _rounds(text: str) -> list[str]:
    return targets.check_rounds([r.strip() for r in text.split(",") if r.strip()])


def _find(paths: HubPaths, company: str | None, today: dt.date) -> targets.Target:
    if company:
        for t in targets.all_targets(paths):
            if t.company.lower() == company.lower():
                return t
        raise ValueError(f"no target {company!r}; see `study target list`")
    act = targets.active(paths, today)
    if act is None:
        raise ValueError(
            "no active target; add one: study target add COMPANY --date ..."
        )
    return act


def _target(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    cmd = args.target_command
    today = clock.today()
    if cmd == "add":
        t = targets.add(paths, args.company, args.role, args.date, _rounds(args.rounds))
        print(json.dumps(t.__dict__))
        return 0
    if cmd == "remove":
        print(
            "removed"
            if targets.remove(paths, args.company)
            else "not a target you added"
        )
        return 0
    if cmd == "list":
        act = targets.active(paths, today)
        rows = targets.all_targets(paths)
        for t in rows:
            mark = "*" if act and t.company == act.company else " "
            left = t.days_left(today)
            when = f"{t.date} ({left}d)" if t.date else "no date"
            print(
                f"{mark} {t.company:24} {t.source:8} {when:18} "
                f"{','.join(t.rounds):32} {t.role[:50]}"
            )
        if not rows:
            print("no targets; add one: study target add COMPANY --role ... --date ...")
        return 0
    if cmd == "jd":
        return _jd(args, paths, today)
    t = _find(paths, args.company, today)
    from workgraph.agents.study.pack import readiness

    rrows = readiness.rows(paths, t.rounds, today)
    if cmd == "gate":
        g = readiness.gate(rrows, t.days_left(today))
        when = (
            f"{g['days_left']} day(s) left" if g["days_left"] is not None else "no date"
        )
        print(f"{t.company}: {g['verdict'].upper()} ({when})")
        if g["days_left"] is not None and not g["open"]:
            print(
                f"  (the real check is {readiness.GATE_DAYS} days before; "
                "this is early)"
            )
        for r in g["rounds"]:
            fit = {True: ", fits", False: ", does NOT fit", None: ""}[r["fits"]]
            days = r["days_needed"]
            need = f"needs ~{days}d{fit}" if days else "hold"
            print(f"  {r['round']:12} {r['level']:12} {need:24} next: {r['next']}")
        print(f"Advice: {g['advice']}")
        return 0
    levels = {r["round"]: r["level"] for r in rrows}
    print(
        f"Plan for {t.company} ({t.role or 'role not set'}), rounds "
        f"{', '.join(t.rounds)}" + (f", interview {t.date}" if t.date else "")
    )
    for row in targets.plan(t, today, max(1, args.days), levels):
        print(f"{row['day']}  focus: {row['focus']:18} " + "; ".join(row["practice"]))
    from workgraph.agents.study.browser import bookmarks_assets

    bank = bookmarks_assets.company_bank(paths, t.company)
    if bank:  # what you saved for this company over the years
        print(f"Bookmarked for {t.company}: {len(bank)} question list(s), stories "
              f"and problems (study bookmarks companies {t.company!r})")  # fmt: skip
    return 0


def _readiness(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.pack import readiness

    today = clock.today()
    if args.rounds:
        rounds, label = _rounds(args.rounds), "your rounds"
    else:
        try:
            t = _find(paths, args.company, today)
            rounds, label = t.rounds, t.company
        except ValueError:
            if args.company:
                raise
            rounds, label = list(targets.ROUNDS[:7]), "every round (no target)"
    rows = readiness.rows(paths, rounds, today)
    pages = _round_pages(paths, rows)
    if args.json:
        for r in rows:  # additive key, only when a page fits
            if r["round"] in pages:
                r["page"] = pages[r["round"]]  # type: ignore[assignment]
        print(json.dumps(rows, indent=1))
        return 0
    print(f"Readiness for {label}:")
    for r in rows:
        print(
            f"  {r['round']:12} {r['level']:12} {r['why']}\n  {'':12} next: {r['next']}"
        )
        if r["round"] in pages:  # reading never counts: after the practice
            print(f"  {'':12} then read: {_page_line(pages[r['round']])}")
    done = readiness.practice_days(paths, today)
    print(f"Practised (a graded answer) on {len(done)} of the last 14 days.")
    task = readiness.next_task(rows)
    if task:
        print(f"Today, before any reading: {task['round']}: {task['next']}")
    return 0


def _round_pages(
    paths: HubPaths, rows: list[dict[str, str]]
) -> dict[str, dict[str, Any]]:
    """round -> one goal page of your website index for the round's role at
    its ladder tier (``index_source.for_role``); readiness itself never counts
    reading, so the level and the next task stay as they were."""
    from workgraph.agents.study.siteindex import index_source

    want = {
        r["round"]: (targets.ROLE_OF.get(r["round"], ""), r.get("tier", ""))
        for r in rows
    }
    found = index_source.for_roles(paths, list(want.values()))
    return {
        rnd: {k: found[w][k] for k in ("title", "url", "host", "tier")}
        for rnd, w in want.items()
        if w in found
    }


def _page_line(p: dict[str, Any]) -> str:
    from workgraph.agents.study.siteindex import index_source

    return index_source.line(p)


def _jd(args: argparse.Namespace, paths: HubPaths, today: dt.date) -> int:
    from workgraph.agents.study.feeds import fetch
    from workgraph.agents.study.pack import jd, readiness

    try:
        t: targets.Target | None = _find(paths, args.company, today)
    except ValueError:
        t = None
    url = args.url or (t.url if t else "")
    if not url:
        raise ValueError(f"no posting URL for {args.company}; pass --url")
    text = jd.posting_text(url, fetch)
    found = jd.skills(text)
    base = list(t.rounds) if t else []
    rounds = jd.rounds_from(found, base)
    jd.save(
        paths,
        args.company,
        {"url": url, "fetched": today.isoformat(), "skills": found,
         "rounds": rounds, "head": text[:600], "text": text[:8000]},
    )  # fmt: skip
    print(f"{args.company}: the posting names")
    for s, n in found.items():
        print(f"  {s:26} x{n:<3} -> {jd.ROUND_OF.get(s, '-')} round")
    if not found:
        print("  no skill often enough to change the rounds")
    added = [r for r in rounds if r not in base]
    print(
        f"rounds: {', '.join(rounds)}"
        + (f" (adds {', '.join(added)})" if added else "")
    )
    if args.apply:
        keep = t or targets.Target(args.company)
        targets.add(paths, keep.company, keep.role, keep.date, rounds, url)
        print("saved to the target; readiness for these rounds:")
        for r in readiness.rows(paths, rounds, today):
            print(f"  {r['round']:12} {r['level']:12} next: {r['next']}")
    elif added:
        print("add them: study target jd " + f"{args.company!r} --apply")
    return 0


def today_rounds(paths: HubPaths, today: dt.date) -> list[str]:
    """The active target's rounds, else every round."""
    act = targets.active(paths, today)
    return list(act.rounds) if act is not None else list(targets.ROUNDS[:7])


def practice_line(paths: HubPaths, today: dt.date) -> str:
    """One line: today's task, for the daily notification and `study practice`."""
    from workgraph.agents.study.pack import readiness

    task = readiness.next_task(readiness.rows(paths, today_rounds(paths, today), today))
    if not task:
        return ""
    line = f"{task['round']} ({task['level']}): {task['next']}"
    return f"{line}; or all of it: `study session`"


def _practice(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.pack import readiness

    today = clock.today()
    line = practice_line(paths, today)
    done = readiness.practice_days(paths, today)
    print(f"Today, before any reading: {line or 'nothing to practise'}")
    print(f"Practised on {len(done)} of the last 14 days.")
    return 0


def _session(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.commands import session

    today = clock.today()
    steps = session.build(paths, today)
    if not steps:
        print("nothing to practise: no rounds, recall, problems or stories yet")
        return 0
    if args.plan:
        total = sum(session.MINUTES.get(s["step"], 0) for s in steps)
        print(f"Today's session, about {total} minutes:")
        for n, s in enumerate(steps, 1):
            print(f"  {n}. {s['step']:9} {s['what']}  `{s['command']}`")
        return 0

    def ask(prompt: str) -> str:
        try:
            return input(prompt)
        except EOFError:
            return "q"

    session.run(paths, steps, ask, print)
    return 0


def _ladder(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import ladder

    rows = ladder.report(paths, list(cfg.roles))
    pages = _ladder_pages(paths, rows)
    if args.json:
        for r in rows:  # additive key, only when a page fits
            if r["role"] in pages:
                r["page"] = pages[r["role"]]  # type: ignore[assignment]
        print(json.dumps(rows, indent=1))
        return 0
    print(
        f"Ladder (a tier is mastered with answers >= {ladder.PASS:g}/10 on "
        f"{ladder.PASS_DAYS} different days; reading never counts)"
        + (
            ""
            if cfg.ladder
            else "; OFF: packs are not capped (study config --ladder on)"
        )
    )
    for r in rows:
        print(f"  {r['role']:20} at {r['tier']:12} {r['line']}")
        print(f"  {'':20} next: {r['next']}")
        if r["role"] in pages:
            print(f"  {'':20} read at your tier: {_page_line(pages[r['role']])}")
    return 0


def _ladder_pages(
    paths: HubPaths, rows: list[dict[str, str]]
) -> dict[str, dict[str, Any]]:
    """role -> one goal page for its next concept at its tier, if any."""
    from workgraph.agents.study.siteindex import index_source

    want = {r["role"]: (r["role"], r["tier"]) for r in rows}
    found = index_source.for_roles(paths, list(want.values()))
    return {
        role: {k: found[w][k] for k in ("title", "url", "host", "tier")}
        for role, w in want.items()
        if w in found
    }


def _gate(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.pack import gate
    from workgraph.agents.study.pack.runner import packs_dir

    rows, streak = gate.report(packs_dir(paths), max(1, args.days))
    print(
        f"Daily pack gate: {streak} of {gate.STREAK} passing days in a row"
        + (" - new features may be proposed again" if streak >= gate.STREAK else "")
    )
    for row in rows:
        fails = [r for r in row["results"] if not r.ok]
        print(f"  {'PASS' if row['ok'] else 'fail'}  {row['pack'][:60]}")
        for r in fails:
            print(f"        - {r.check}: {r.detail}")
    return 0


HANDLERS = {
    "gate": _gate,
    "ladder": _ladder,
    "session": _session,
    "history": _history,
    "target": _target,
    "readiness": _readiness,
    "practice": _practice,
}

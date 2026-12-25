# SPDX-License-Identifier: Apache-2.0
"""``study bookmarks``: every bookmark, read and practised (ADR-0077 §38)."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parsers(s: Any) -> None:
    bk = s.add_parser(
        "bookmarks",
        help="Your bookmarks as study material: scan, read, whole sites, "
        "problems, company bank, reading path, coverage",
    )
    sub = bk.add_subparsers(dest="bookmarks_command")
    sc = sub.add_parser("scan", help="Take stock of every bookmark (local, no web)")
    sc.add_argument(
        "--profile",
        nargs="*",
        default=None,
        help="profiles (folder or email); default: the history ones, else all",
    )
    sc.add_argument("--json", action="store_true")
    sub.add_parser("status", help="What was found, read and turned into practice")
    ex = sub.add_parser(
        "explain", help="Why one bookmark got its type, route and level"
    )
    ex.add_argument("url")
    rd = sub.add_parser("read", help="Read the due bookmarked pages now")
    rd.add_argument("--max", type=int, default=40, help="pages this run")
    rd.add_argument("--minutes", type=float, default=4.0, help="time limit")
    rd.add_argument("--only", default="", help="only URLs containing this text")
    st = sub.add_parser(
        "sites", help="Sites read whole or by section for your bookmarks"
    )
    st.add_argument(
        "--apply", action="store_true", help="add/update them in your sites"
    )
    st.add_argument(
        "--sync", action="store_true", help="fetch their pages now (budgets)"
    )
    st.add_argument("--max-sites", type=int, default=0)
    st.add_argument("--minutes", type=float, default=10.0)
    st.add_argument("--only", default="", help="only hosts containing this text")
    cv = sub.add_parser(
        "coverage", help="Per site: bookmarked, read, offered, saved, used"
    )
    cv.add_argument("--json", action="store_true")
    cv.add_argument("--limit", type=int, default=30)
    pa = sub.add_parser("path", help="Your reading path, foundation to expert")
    pa.add_argument(
        "--round", default="", help="dsa, lld, hld, ai, core-cs, backend, behavioural"
    )
    pa.add_argument("--limit", type=int, default=20)
    pr = sub.add_parser("problems", help="Bookmarked problems and their similar ones")
    pr.add_argument("--limit", type=int, default=25)
    co = sub.add_parser("companies", help="Company question bank from your bookmarks")
    co.add_argument("company", nargs="?", default=argparse.SUPPRESS, help="one company")
    co.add_argument("--company", default="", help="same as COMPANY")
    sub.add_parser("today", help="Today's two pages and one problem")
    ca = sub.add_parser("cards", help="Write recall cards from read pages now")
    ca.add_argument("--max", type=int, default=2)
    fi = sub.add_parser(
        "fit", help="Preview what goal_only keeps and drops (changes nothing)"
    )
    fi.add_argument("--limit", type=int, default=0, help="items at most (0 = all)")
    fi.add_argument("--show", type=int, default=30, help="dropped items listed")
    fi.add_argument("--json", action="store_true")


def _bookmarks(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    cmd = args.bookmarks_command or "status"
    handler = {
        "scan": _scan,
        "status": _status,
        "explain": _explain,
        "read": _read,
        "sites": _sites,
        "coverage": _coverage,
        "path": _path,
        "problems": _problems,
        "companies": _companies,
        "today": _today,
        "cards": _cards,
        "fit": _fit,
    }[cmd]
    return int(handler(args, paths, cfg))


def _scan(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks

    out = bookmarks.scan(paths, profiles=args.profile)
    if args.json:
        print(json.dumps(out, indent=1))
        return 0
    if not out["files"]:
        print("no bookmarks found in Chrome, Brave, Edge, Arc or Chromium")
        return 1
    print(
        f"{out['bookmarks']} bookmark(s) in {out['files']} profile(s) -> "
        f"{out['pages']} distinct page(s); {out['new']} new, {out['removed']} removed"
    )
    print("routes: " + ", ".join(f"{k} {v}" for k, v in out["routes"].items()))
    print("types:  " + ", ".join(f"{k} {v}" for k, v in out["types"].items()))
    print("next: workgraph agents study bookmarks read   (or: sites --apply --sync)")
    return 0


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import (
        bookmarks,
        bookmarks_assets,
        bookmarks_read,
    )

    data = bookmarks.load(paths)
    if not data["items"]:
        print("no bookmarks taken stock of yet: workgraph agents study bookmarks scan")
        return 0
    live = [r for r in data["items"].values() if not r.get("removed")]
    print(
        f"scanned {data.get('scanned')}: {len(live)} page(s) "
        f"(study {sum(r['route'] == 'study' for r in live)}, "
        f"career {sum(r['route'] == 'career' for r in live)}, "
        f"skipped {sum(r['route'] == 'skip' for r in live)})"
    )
    s = bookmarks_read.summary(paths)
    progress = bookmarks_assets.progress(paths)
    print(
        f"read {s['read']} of {s['to_read']} study page(s); waiting {s['waiting']}"
        + (f"; not readable: {json.dumps(s['failed'])}" if s["failed"] else "")
    )
    print(
        f"problems {len(bookmarks_assets.problems(paths))}, companies "
        f"{len(bookmarks_assets.companies(paths))}, cards "
        f"{sum(len(v or []) for v in progress['cards'].values())}"
    )
    if not cfg.bookmarks:
        print("note: --bookmarks is off, so daily runs do not read them")
    return 0


def _explain(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks

    print(json.dumps(bookmarks.explain(paths, args.url), indent=1, ensure_ascii=False))
    return 0


def _read(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks, bookmarks_read
    from workgraph.agents.study.commands import cli

    if not bookmarks.load(paths)["items"]:
        bookmarks.scan(paths)
    out = bookmarks_read.read(
        paths,
        log=cli._log,
        max_pages=max(1, args.max),
        max_seconds=args.minutes * 60,
        only=args.only,
    )
    print(json.dumps(out, indent=1))
    print(json.dumps(bookmarks_read.summary(paths), indent=1))
    return 0


def _sites(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks_sites
    from workgraph.agents.study.commands import cli

    if args.apply or args.sync:
        print(json.dumps(bookmarks_sites.apply(paths, log=cli._log)))
    if args.sync:
        out = bookmarks_sites.sync(
            paths,
            log=cli._log,
            max_sites=args.max_sites,
            max_seconds=args.minutes * 60,
            only=args.only,
        )
        print(json.dumps(out, indent=1))
        return 0
    for p in bookmarks_sites.plan(paths)[:40]:
        under = " ".join(p["paths"]) or "whole site"
        n, budget = p["bookmarks"], p["budget"]
        print(f"{p['host']:30} {n:4} bookmark(s)  budget {budget:3}  {under}")
    if not args.apply:
        print("use them: --apply; fetch now: --sync")
    return 0


def _coverage(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.browser import bookmarks_daily

    rows = bookmarks_daily.coverage(paths)[: max(1, args.limit)]
    if args.json:
        print(json.dumps(rows, indent=1))
        return 0
    print(
        f"{'site':28} {'bkm':>4} {'read':>4} {'wait':>4} {'offers':>6} {'saved':>5} "
        f"{'used':>4} {'cards':>5} {'probs':>5}  not readable"
    )
    for r in rows:
        fail = ", ".join(f"{k} {v}" for k, v in r["failed"].items())
        print(
            f"{r['host'][:28]:28} {r['bookmarked']:4} {r['read']:4} {r['waiting']:4} "
            f"{r['offers']:6} {r['saved']:5} {r['answers']:4} {r['cards']:5} "
            f"{r['problems']:5}  {fail}"
        )
    return 0


def _path(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks_assets

    rows = bookmarks_assets.reading_path(paths, args.round, args.limit)
    for r in rows:
        mark = "read" if r["read"] else (r.get("reason") or "to read")
        print(
            f"{r['tier'][:5]:5} {r['round'][:8]:8} {r['type'][:12]:12} {mark:8} "
            f"{r['title'][:70]}\n      {r['url']}"
        )
    if not rows:
        print("nothing yet: scan and read first (study bookmarks scan; read)")
    return 0


def _problems(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.browser import bookmarks_assets

    for p in bookmarks_assets.problems(paths)[: max(1, args.limit)]:
        rel = " (similar)" if "related_to" in p else ""
        tags = ",".join(p["tags"][:3])
        print(
            f"{p['tier'][:5]:5} {p['difficulty'][:6]:6} {p['judge'][:9]:9} "
            f"{p['title'][:55]}{rel}  {tags}\n      {p['url']}"
        )
    return 0


def _companies(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.browser import bookmarks_assets

    if args.company:
        rows = bookmarks_assets.company_bank(paths, args.company)
        for r in rows:
            print(f"{str(r['type'])[:20]:20} {r['title'][:70]}\n      {r['url']}")
        if not rows:
            print(f"no bookmarked questions for {args.company!r}")
        return 0
    for name, rows in bookmarks_assets.companies(paths).items():
        print(f"{name:28} {len(rows):3} item(s)")
    return 0


def _today(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks_assets

    plan = bookmarks_assets.today(paths)
    line = bookmarks_assets.today_line(plan)
    print(
        line
        or "nothing from your bookmarks today (read them first: study bookmarks read)"
    )
    for r in plan.get("pages") or []:
        print(f"  read   [{r['tier']}] {r['title'][:70]}\n         {r['url']}")
    for p in plan.get("problems") or []:
        print(f"  solve  [{p['tier']}] {p['title'][:70]}\n         {p['url']}")
    return 0


def _cards(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.browser import bookmarks_assets
    from workgraph.agents.study.commands import cli

    rt, roles = cli._models(paths, cfg)
    n = bookmarks_assets.cards(
        paths, cli._chat(rt), roles.writer, log=cli._log, limit=max(1, args.max)
    )
    print(f"{n} card(s) added to the 'bookmarks' deck")
    return 0


HANDLERS = {"bookmarks": _bookmarks}


def _fit(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import goal_fit

    j = goal_fit.judge(paths, cfg, always=True)
    if j is None:
        print("no goals: set one with `workgraph agents study site goal`")
        return 1
    out = goal_fit.preview(paths, j, max(0, args.limit))
    if args.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0
    c = out["counts"]
    print(
        f"goal_only {'on' if cfg.goal_only else 'off'}; {len(out['rows'])} items: "
        f"keep {c.get('keep', 0)}, off-goal {c.get('off-goal', 0)}, "
        f"goal-check {c.get('goal-check', 0)} (meaning cut-off {out['fit_min']})"
    )
    if out["why_not"]:
        print(f"meaning not measured: {out['why_not']}")
    drop = sorted(
        (r for r in out["rows"] if r["verdict"] != "keep"),
        key=lambda r: (r["meaning"] is None, r["meaning"] or 0, r["words"]),
    )
    for r in drop[: max(0, args.show)]:
        m = "-" if r["meaning"] is None else f"{r['meaning']:.2f}"
        print(f"  {r['verdict']:10} words {r['words']:.2f} meaning {m}  "
              f"[{r['type']}] {r['title'][:70]}")  # fmt: skip
    return 0

# SPDX-License-Identifier: Apache-2.0
"""``study site goal|why|coverage|rescore|mark``: crawl websites for your
goals (ADR-0077 §39, ``siteindex_goal`` / ``siteindex_frontier``)."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands import cli_site_audit as audit
from workgraph.agents.study.commands import cli_site_plan as plan

COMMANDS = (
    "goal", "why", "coverage", "rescore", "mark", *plan.COMMANDS, *audit.COMMANDS
)  # fmt: skip


def add_parser(sub: Any) -> None:
    from workgraph.agents.study.siteindex.goal import MODES, PRESETS

    g = sub.add_parser("goal", help="What the website index should find (your goals)")
    g.add_argument(
        "text", nargs="?", default="", help='e.g. "senior backend system design"'
    )
    g.add_argument("--name", default="", help="goal name (default: from the text)")
    g.add_argument(
        "--preset", default="", choices=["", *PRESETS], help="a ready topic set"
    )
    g.add_argument(
        "--kind", action="append", default=[], help="page kind wanted (repeat)"
    )
    g.add_argument("--level", default="", help="foundation, intermediate or expert")
    g.add_argument(
        "--exclude", action="append", default=[], help="word to avoid (repeat)"
    )
    g.add_argument(
        "--clear",
        nargs="?",
        const="*",
        default="",
        metavar="NAME",
        help="drop one goal, or all",
    )
    g.add_argument("--mode", choices=MODES, help="goal crawl: auto, on or off")
    g.add_argument("--presets", action="store_true", help="list the presets")
    g.add_argument("--json", action="store_true")
    plan.add_goal_args(g)
    w = sub.add_parser("why", help="Why a page was indexed, skipped or is waiting")
    w.add_argument("url")
    w.add_argument("--json", action="store_true")
    c = sub.add_parser("coverage", help="How completely your sites cover each goal")
    c.add_argument("--host", default="")
    c.add_argument("--goal", default="", help="one goal by name")
    c.add_argument("--json", action="store_true")
    r = sub.add_parser("rescore", help="Score stored pages again for today's goals")
    r.add_argument(
        "host", nargs="?", default=argparse.SUPPRESS, help="only hosts containing this"
    )
    r.add_argument("--host", default="", help="same as HOST")
    m = sub.add_parser("mark", help="Mark a page useful or not for a goal")
    m.add_argument("url")
    m.add_argument("verdict", choices=["useful", "not-useful", "clear"])
    m.add_argument("--goal", default="*", help="goal name (default: every goal)")
    plan.add_parser(sub)
    audit.add_parser(sub)


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    if args.site_command in plan.COMMANDS:
        return plan.run(args, paths, cfg)
    if args.site_command in audit.COMMANDS:
        return audit.run(args, paths, cfg)
    return {
        "goal": _goal,
        "why": _why,
        "coverage": _coverage,
        "rescore": _rescore,
        "mark": _mark,
    }[args.site_command](args, paths, cfg)


def _goals(paths: HubPaths, cfg: cfgmod.StudyConfig) -> list[Any]:
    from workgraph.agents.study.siteindex import frontier

    return frontier.for_run(paths, cfg)


LIST_WORDS = frozenset({"list", "ls", "show"})


def _slug(text: str) -> str:
    from workgraph.agents.study.siteindex.terms import words

    return "-".join(words(text)[:4]) or "goal"


def _goal(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import goal as gm

    if (args.text or "").strip().lower() in LIST_WORDS and not args.name:
        args.text = ""  # `site goal list` lists; it never makes a goal "list"
    if args.presets:
        for name, p in gm.PRESETS.items():
            print(f"{name:14} {p['text'][:100]}...")
        return 0
    if args.mode:
        cfg.site_goal_crawl = args.mode
        cfgmod.save(paths, cfg)
        print(f"goal crawl: {args.mode}")
    if args.clear:
        n = gm.clear(paths, "" if args.clear == "*" else args.clear)
        print(f"removed {n} goal(s)")
    if plan.build_tree(args, paths, cfg, args.name or _slug(args.text)):
        pass
    elif args.text or args.preset:
        name = args.name or args.preset or _slug(args.text)
        g = gm.from_text(
            name, args.text, args.kind, args.level, args.exclude, args.preset
        )
        gm.save(paths, g, args.preset, args.exclude)
        print(
            f"goal {name}: {len(g.topics)} topics, kinds {', '.join(g.kinds)}"
            + (f", level {g.level}" if g.level else "")
        )
        if cfg.site_goal_crawl == "off":
            print("note: the goal crawl is off (study site goal --mode auto)")
    goals = _goals(paths, cfg)
    if args.json:
        print(json.dumps([g.as_dict() for g in goals], indent=1))
        return 0
    if not goals:
        print(
            f"no goals (goal crawl {cfg.site_goal_crawl}); the classic crawl runs.\n"
            'set one: workgraph agents study site goal "what you want to learn"'
        )
        return 0
    for g in goals:
        print(f"## {g.name} [{g.source}] {g.text[:80]}")
        print(
            f"   kinds: {', '.join(g.kinds)}"
            + (f"; level {g.level}" if g.level else "")
        )
        print(
            f"   topics ({len(g.topics)}): "
            + ", ".join(t["label"] for t in g.topics[:20])
            + (" ..." if len(g.topics) > 20 else "")
        )
        if g.plan:
            print(f"   track of {g.plan}, weight {g.weight:.1f}")
        if g.useful or g.not_useful:
            print(f"   marked: {len(g.useful)} useful, {len(g.not_useful)} not useful")
    print("next: workgraph agents study site index  |  site coverage")
    return 0


def _why(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import why as siteindex_why

    out = siteindex_why.why(paths, args.url, _goals(paths, cfg))
    if args.json:
        print(json.dumps(out, indent=1, default=str))
        return 0
    print(f"{out['url']}\n=> {out['verdict']}")
    p = out.get("page")
    if p:
        print(
            f"   status {p['status']}, kind {p['kind']}, fetched {p['fetched']}, "
            f"content {p['content'] or 0:.2f}, hub {p['hub'] or 0:.2f}, "
            f"revisit every {p['interval'] or '-'} days"
        )
    for g in out.get("goals") or []:
        print(f"   goal {g['goal']}: content {g['content']:.2f}, hub {g['hub']:.2f}")
        for w in g["why"]:
            print(f"      - {w}")
    if out.get("listed"):
        i = out["listed"]
        print(
            f"   listed from {i['source']} as {i['anchor']!r}, estimate {i['est']:.2f}"
        )
    if out.get("queued"):
        print(f"   queued with priority {out['queued']['prio']:.2f}")
    sec = out.get("section") or {}
    if sec:
        print(
            f"   section {sec['area']}: {sec['fetched']} read, "
            f"{sec['relevant']} relevant" + (", saturated" if sec["saturated"] else "")
        )
    if out.get("now"):
        n = out["now"]
        print(
            f"   scored now: content {n['content']}, hub {n['hub']} "
            f"({'; '.join(n['why'])})"
        )
    return 0


def _coverage(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.siteindex import coverage as cov

    goals = [g for g in _goals(paths, cfg) if not args.goal or g.name == args.goal]
    if not goals:
        print('no goal to measure: workgraph agents study site goal "..."')
        return 1
    out = cov.coverage(paths, goals, args.host)
    if args.json:
        print(json.dumps(out, indent=1, default=str))
        return 0
    for g in out["goals"]:
        print(f"## {g['name']}: {g['covered']} of {g['of']} topics have relevant pages")
        for t in g["topics"]:
            b = t["best"]
            print(
                f"   {'+' if t['pages'] else '-'} {t['topic']:32} {t['pages']:>3}"
                + (f"  {b['title'][:50]} <{b['url']}>" if b else "")
            )
        for gap in g["gaps"][:15]:
            if gap["try"]:
                print(
                    f"   gap {gap['topic']}: bookmarked, not indexed: "
                    + ", ".join(gap["try"])
                )
    print(
        f"\n{'site':30} {'relevant':>8} {'unread':>6} {'recall':>6}  saturated sections"
    )
    from workgraph.agents.study.siteindex import metrics

    for h, s in out["sites"].items():
        rec = metrics.pct_text(100.0 * s["recall"]) if s["recall"] is not None else "-"
        print(
            f"{h[:30]:30} {s['relevant_read']:>8} {s['relevant_unread']:>6} {rec:>6}  "
            + (", ".join(s["saturated"][:4]) or "-")
        )
    return 0


def _rescore(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import frontier, store
    from workgraph.agents.study.siteindex import goal_index as gidx

    goals = _goals(paths, cfg)
    if not goals:
        print('no goals: nothing to score (study site goal "...")')
        return 1
    strict = gidx.enabled(paths, cfg)  # goal_only: the index follows the scores
    for h in [h for h in store.hosts(paths) if args.host.lower() in h]:
        with store.connect(paths, h, create=False) as con:
            got = frontier.rescore(con, goals, plan._sem(paths, cfg))
            moved = gidx.sync(con) if strict else {}
        print(
            f"{h}: {got['pages']} pages ({got['relevant']} relevant), "
            f"{got['listed']} listed URLs scored"
            + (
                f"; {moved['hidden']} out of the index, {moved['back']} back"
                if moved
                else ""
            )
        )
    return 0


def _mark(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import goal as gm
    from workgraph.agents.study.siteindex import marks, store
    from workgraph.agents.study.siteindex.coverage import db_host
    from workgraph.agents.study.siteindex.extract import norm_url

    url, title = norm_url(args.url), ""
    host = db_host(paths, url)
    if host:
        with store.connect(paths, host, create=False) as con:
            p = store.page(con, url)
            title = (p["title"] or "") if p is not None else ""
    gm.mark(paths, url, args.verdict, args.goal, title)
    print(
        f"{url}: {args.verdict}"
        + (f" for {args.goal}" if args.goal != "*" else "")
        + (
            "; this page is scored again"
            if marks.now(paths, cfg, url)
            else "; scores follow within the hour or with `study site rescore`"
        )
    )
    return 0

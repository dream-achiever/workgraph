# SPDX-License-Identifier: Apache-2.0
"""``study site grid|route|sources|eval|weekly|dedup``: the goal tree's views
and upkeep (ADR-0077 §39.4); ``study site goal --tree/--track/--from-jd``
builds the tree (``build_tree``)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod

COMMANDS = ("grid", "route", "sources", "eval", "weekly", "dedup")


def add_goal_args(g: Any) -> None:
    """Goal-tree options of ``study site goal``."""
    g.add_argument(
        "--tree",
        action="store_true",
        help="one track per topic area the text names (a goal tree)",
    )
    g.add_argument(
        "--track",
        action="append",
        default=[],
        metavar="PRESET[:WEIGHT]",
        help="a track of the goal tree (repeat)",
    )
    g.add_argument(
        "--from-jd",
        default="",
        metavar="FILE",
        help="tracks from a job description (text file, '-' = stdin)",
    )
    g.add_argument(
        "--semantic",
        choices=["on", "off"],
        help="also score pages by meaning (local embedding model, model hours)",
    )


def add_parser(sub: Any) -> None:
    gr = sub.add_parser("grid", help="Coverage grid: topic x page role vs targets")
    gr.add_argument("--goal", default="", help="goals whose name contains this")
    gr.add_argument("--all", action="store_true", help="also complete topics")
    gr.add_argument("--json", action="store_true")
    ro = sub.add_parser("route", help="Next steps of a learning route over your sites")
    ro.add_argument("--goal", default="", help="one goal (default: all, by gap)")
    ro.add_argument("-n", type=int, default=10)
    ro.add_argument("--json", action="store_true")
    so = sub.add_parser("sources", help="New sources: discovered sites, seed packs")
    so.add_argument("--scan", action="store_true", help="look for new sources now")
    so.add_argument("--approve", action="append", default=[], metavar="HOST")
    so.add_argument("--reject", action="append", default=[], metavar="HOST")
    so.add_argument(
        "--daily",
        action="append",
        default=[],
        metavar="HOST",
        help="new pages every day: index first, re-read start pages daily",
    )
    so.add_argument("--not-daily", action="append", default=[], metavar="HOST")
    so.add_argument("--pack", action="append", default=[], metavar="PRESET")
    so.add_argument("--drop-pack", action="append", default=[], metavar="PRESET")
    so.add_argument(
        "--gaps",
        action="store_true",
        help="add the seed packs of every goal track below 70%% coverage",
    )
    so.add_argument("--json", action="store_true")
    ev = sub.add_parser("eval", help="How well scores agree with your marks")
    ev.add_argument("--json", action="store_true")
    sub.add_parser("weekly", help="Write the weekly goal report now")
    sub.add_parser("dedup", help="Mark the same article kept on two of your sites")


def _goals(paths: HubPaths, cfg: cfgmod.StudyConfig) -> list[Any]:
    from workgraph.agents.study import siteindex_frontier as frontier

    return frontier.for_run(paths, cfg)


def _sem(paths: HubPaths, cfg: cfgmod.StudyConfig) -> Any:
    from workgraph.agents.study import siteindex_semantic as semantic

    return semantic.Semantic.last(paths) if cfg.site_goal_semantic else None


def build_tree(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig, name: str
) -> bool:
    """``goal --tree/--track/--from-jd``: store a goal tree; False if none asked."""
    from workgraph.agents.study import siteindex_goaltree as tree

    if args.semantic:
        cfg.site_goal_semantic = args.semantic == "on"
        cfgmod.save(paths, cfg)
        print(f"semantic scoring: {args.semantic}")
    if not (args.tree or args.track or args.from_jd):
        return False
    tracks = [tree.parse_track(t) for t in args.track]
    text = args.text
    if args.from_jd:
        import sys

        jd = (
            sys.stdin.read()
            if args.from_jd == "-"
            else Path(args.from_jd).expanduser().read_text(errors="replace")
        )
        tracks += tree.from_jd(jd)
        text = text or "job description: " + " ".join(jd.split())[:200]
    if args.tree or not tracks:
        tracks += tree.tracks_from_text(text)
        cut = [n for n in tree.left_out(text) if n not in {t["preset"] for t in tracks}]
        if cut:
            print(
                f"left out (more than {tree.MAX_TRACKS} areas, lowest weight first): "
                f"{', '.join(cut)}; add one with --track NAME"
            )
        miss = tree.unmatched(text)
        if miss:
            print(
                "matches no track (not crawled for): "
                + "; ".join(miss)
                + ' — use a free-text goal (study site goal "TEXT") '
                "or see --presets"
            )
    tracks = list({t["preset"]: t for t in reversed(tracks)}.values())[::-1]
    goals = tree.save(paths, name, text, tracks, args.level)
    print(f"goal tree {name}: {len(goals)} tracks")
    for g in sorted(goals, key=lambda g: -g.weight):
        print(
            f"   {g.name:32} weight {g.weight:.1f}  {len(g.topics):>2} topics  "
            f"targets {', '.join(f'{k} {v}' for k, v in g.targets.items())}"
            + (f"  ages over {g.half_life} days" if g.half_life else "")
        )
    if cfg.site_goal_crawl == "off":
        print("note: the goal crawl is off (study site goal --mode auto)")
    print("next: workgraph agents study site index  |  site grid  |  site route")
    return True


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    return {
        "grid": _grid,
        "route": _route,
        "sources": _sources,
        "eval": _eval,
        "weekly": _weekly,
        "dedup": _dedup,
    }[args.site_command](args, paths, cfg)


def _grid(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_grid as gridmod

    goals = [g for g in _goals(paths, cfg) if args.goal in g.name]
    if not goals:
        print('no goal to measure: workgraph agents study site goal "..." --tree')
        return 1
    grid = gridmod.build(paths, goals)
    if args.json:
        print(json.dumps(grid, indent=1, default=str))
        return 0
    for g in grid["goals"]:
        print(
            f"## {g['goal']} (weight {g['weight']:.1f}): {g['complete_topics']}/"
            f"{g['of']} topics complete, {g['completeness']:.0%} of targets"
        )
        for t in g["topics"]:
            if t["complete"] and not args.all:
                continue
            have = ", ".join(
                f"{r} {t['roles'].get(r, 0)}/{n}" for r, n in g["targets"].items()
            )
            mark = "+" if t["complete"] else "-"
            best = t["best"]
            if t.get("pooled"):
                have += f" + {t['pooled']} shared ({g['practice_from']})"
            if t.get("mentions"):  # named in lists only: not counted
                n = t["mentions"]
                have += f", only named on {n} list page{'s' if n > 1 else ''}"
            print(
                f"   {mark} {t['topic'][:34]:34} {have}"
                + (f"  e.g. {best['title'][:40]} <{best['url']}>" if best else "")
            )
        if g.get("next_kata") and any("practice" in t["missing"] for t in g["topics"]):
            print(
                "   practise by writing the code: "
                f"`workgraph agents career kata start {g['next_kata']}`"
            )
    from workgraph.agents.study import siteindex_sources as sources

    tip = sources.hint(sources.gap_packs(paths, grid))
    if tip:
        print("\n" + tip)
    return 0


def _route(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_grid as gridmod
    from workgraph.agents.study import siteindex_route as route

    goals = [g for g in _goals(paths, cfg) if args.goal in g.name]
    if not goals:
        print('no goal: workgraph agents study site goal "..." --tree')
        return 1
    steps = route.next_steps(
        paths, goals, args.n, gridmod.gaps(gridmod.build(paths, goals))
    )
    if args.json:
        print(json.dumps(steps, indent=1))
        return 0
    if not steps:
        print("no relevant pages indexed yet: run `study site index` first")
        return 0
    for i, s in enumerate(steps, 1):
        print(
            f"{i:>2}. [{s['goal']}] {s['topic']}: {s['step']} ({s['level']})\n"
            f"    {s['title'][:80]}\n    {s['url']}"
        )
    print("\nmark one done: workgraph agents study site done URL")
    return 0


def _sources(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_sources as sources

    for h in args.approve:
        sources.decide(paths, h, "approved")
        print(f"{h}: approved (indexed from the next run)")
    for h in args.daily:
        print("daily sites: " + ", ".join(sources.set_daily(paths, h)))
    for h in args.not_daily:
        print("daily sites: " + (", ".join(sources.set_daily(paths, h, False)) or "-"))
    for h in args.reject:
        print(
            f"{h}: "
            + ("rejected" if sources.decide(paths, h, "rejected") else "unknown")
        )
    for p in args.pack:
        print("packs in use: " + ", ".join(sources.add_pack(paths, p)))
    for p in args.drop_pack:
        print("packs in use: " + (", ".join(sources.add_pack(paths, p, True)) or "-"))
    if args.gaps:
        from workgraph.agents.study import siteindex_grid as gridmod

        want = sources.gap_packs(paths, gridmod.build(paths, _goals(paths, cfg)))
        for w in want:
            sources.add_pack(paths, w["pack"])
            print(f"pack {w['pack']}: added ({w['goal']} {w['completeness']:.0%})")
        if not want:
            print("no thin track without its seed pack")
    if args.scan:
        found = sources.discover(paths, _goals(paths, cfg))
        print(f"{len(found)} sources suggested")
    data = sources.load(paths)
    if args.json:
        print(json.dumps(data, indent=1))
        return 0
    rows = sorted(
        data["discovered"].items(), key=lambda x: -float(x[1].get("value") or 0)
    )
    print(f"seed packs in use: {', '.join(data['packs']) or '-'}")
    from workgraph.agents.study.siteindex_seedpacks import PACKS

    print(f"seed packs: {', '.join(PACKS)}")
    for x in sources.skipped_pack_sites(paths):
        print(
            f"pack site you skipped: {x['host']} ({', '.join(x['packs'])}; "
            f"{', '.join(x['seeds']) or 'whole site'}): never read. Bring it back "
            f"with `workgraph agents study site signin --undo {x['host']}`"
        )
    for st in ("suggested", "approved", "rejected"):
        group = [(h, r) for h, r in rows if r.get("status") == st]
        if group:
            print(f"\n{st}:")
            for h, r in group[:25]:
                print(
                    f"   {h:34} cited by {r.get('sites', 0)} sites, "
                    f"{r.get('pages', 0)} pages  "
                    + "; ".join(r.get("anchors") or [])[:60]
                )
    return 0


def _eval(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_gold as gold

    goals = _goals(paths, cfg)
    res = gold.evaluate(paths, goals, _sem(paths, cfg))
    prev = gold.history(paths)
    bad = gold.regressed(res, prev[-1] if prev else None)
    if res["labels"]:
        gold.record(paths, res)
    if args.json:
        print(json.dumps({**res, "regressed": bad}, indent=1))
        return 0
    if not res["labels"]:
        print("no marked pages to check against: study site mark URL useful")
        return 0
    print(
        f"{res['labels']} marked pages: precision {res['precision']}, recall "
        f"{res['recall']} (tp {res['tp']}, fp {res['fp']}, fn {res['fn']}, "
        f"tn {res['tn']}; {res['unread']} not indexed)"
    )
    for w in res["wrong"]:
        print(f"   wrong: {w['url']} marked {w['mark']}, scored {w['score']}")
    for b in bad:
        print(f"   WORSE than last check: {b}")
    return 1 if bad else 0


def _weekly(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_gold as gold
    from workgraph.agents.study import siteindex_weekly as weekly

    goals = _goals(paths, cfg)
    if not goals:
        print('no goal: workgraph agents study site goal "..." --tree')
        return 1
    text = weekly.build(
        paths, goals, clock.today(), gold.evaluate(paths, goals, _sem(paths, cfg))
    )
    print(text)
    print(f"written: {weekly.write(paths, text)}")
    return 0


def _dedup(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import siteindex_xdup as xdup

    got = xdup.mark(paths)
    print(f"{got['marked']} pages are copies of an article on another of your sites")
    return 0

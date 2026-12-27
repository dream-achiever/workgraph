# SPDX-License-Identifier: Apache-2.0
"""``study site audit``: mark today's random pages, see per-site precision
(``siteindex_audit``)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod

COMMANDS = ("audit",)


def add_parser(sub: Any) -> None:
    from workgraph.agents.study.siteindex import audit

    a = sub.add_parser(
        "audit",
        help="Fair check: mark random pages per website, see how often it is right",
    )
    a.add_argument("--report", action="store_true", help="per-site precision now")
    a.add_argument("--list", action="store_true", help="list pages only")
    a.add_argument("--host", default="", help="audit one website now")
    a.add_argument("--sites", type=int, default=audit.SITES, help="sites per day")
    a.add_argument(
        "--per-site", type=int, default=audit.PER_SITE, help="random pages per site"
    )
    a.add_argument(
        "--mark",
        nargs=2,
        metavar=("URL", "VERDICT"),
        help="record one audit mark: VERDICT is useful or not-useful",
    )
    a.add_argument("--json", action="store_true")


def _goals(paths: HubPaths, cfg: cfgmod.StudyConfig) -> list[Any]:
    from workgraph.agents.study.siteindex import frontier

    return frontier.for_run(paths, cfg)


def _sem(paths: HubPaths, cfg: cfgmod.StudyConfig) -> Any:
    from workgraph.agents.study.siteindex import semantic

    return semantic.Semantic.last(paths) if cfg.site_goal_semantic else None


def run(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    ask: Callable[[str], str] | None = None,
    today: dt.date | None = None,
) -> int:
    from workgraph.agents.study.siteindex import audit, marks

    goals = _goals(paths, cfg)
    if not goals:
        print('no goal to audit against: workgraph agents study site goal "..." --tree')
        return 1
    sem = _sem(paths, cfg)
    if args.mark:
        url, verdict = args.mark
        if verdict not in ("useful", "not-useful"):
            print("VERDICT is useful or not-useful")
            return 2
        audit.record(paths, {"url": url, "title": ""}, verdict == "useful")
        marks.now(paths, cfg, url)
        print(f"audit mark: {url} {verdict}")
        return 0
    if args.report:
        return _report(args, audit.report(paths, goals, sem))
    got = audit.pick(
        paths,
        goals,
        today or clock.today(),
        args.sites,
        args.per_site,
        args.host,
        sem,
    )
    todo = audit.pending(paths, got)
    if args.json:
        print(json.dumps({**got, "pending": len(todo)}, indent=1))
        return 0
    if not todo:
        print(
            f"audit {got['day']}: nothing left to mark "
            f"({len(got['pages'])} pages picked)\n"
            "see the result: workgraph agents study site audit --report"
        )
        return 0
    interactive = ask is not None or (sys.stdin.isatty() and not args.list)
    if not interactive:
        _list(todo)
        return 0
    return _ask(paths, cfg, todo, ask or input)


def _show(i: int, n: int, p: dict[str, Any]) -> None:
    said = "ON-GOAL" if p["score"] >= 0.5 else "off-goal"
    print(
        f"\n[{i}/{n}] {p['host']}  index says {said} ({p['score']:.2f} "
        f"{p['goal'] or '-'})\n  {p['title'] or '(no title)'}\n  {p['url']}"
    )
    if p.get("why"):
        print("  why: " + "; ".join(p["why"])[:200])
    if p.get("text"):
        print("  text: " + p["text"][:300])


def _list(todo: list[dict[str, Any]]) -> None:
    for i, p in enumerate(todo, 1):
        _show(i, len(todo), p)
    print(
        "\nmark each: workgraph agents study site audit --mark URL useful|not-useful"
        "\n(or run `workgraph agents study site audit` in a terminal to be asked)"
    )


def _ask(
    paths: HubPaths,
    cfg: cfgmod.StudyConfig,
    todo: list[dict[str, Any]],
    ask: Callable[[str], str],
) -> int:
    from workgraph.agents.study.siteindex import audit, marks

    done = 0
    for i, p in enumerate(todo, 1):
        _show(i, len(todo), p)
        while True:
            try:
                a = ask("  useful for your goal? [y]es [n]o [s]kip [o]pen [q]uit: ")
            except EOFError:
                a = "q"
            a = a.strip().lower()[:1]
            if a == "o":
                import webbrowser

                webbrowser.open(p["url"])
                continue
            break
        if a == "q":
            break
        if a in ("y", "n"):
            audit.record(paths, p, a == "y")
            marks.now(paths, cfg, p["url"])
            done += 1
    print(
        f"\n{done} marked. per-site result: workgraph agents study site audit --report"
    )
    return 0


def _report(args: argparse.Namespace, res: dict[str, Any]) -> int:
    from workgraph.agents.study.siteindex import audit

    if args.json:
        print(json.dumps(res, indent=1))
        return 0
    if not res["sites"]:
        print("no audited pages yet: workgraph agents study site audit")
        return 0
    a = res["all"]
    print(
        f"all audited pages ({a['audited']}): precision "
        f"{audit.fmt_share(a['precision'])}, recall {audit.fmt_share(a['recall'])}"
    )
    print("precision = of the pages the index calls on-goal, how many are;")
    print("recall = of the good pages, how many it finds; (95% range, n pages)\n")
    for s in res["sites"]:
        prec, rec = audit.fmt_share(s["precision"]), audit.fmt_share(s["recall"])
        print(
            f"  {s['host'][:34]:34} {s['audited']:>3} audited  "
            f"precision {prec:24} recall {rec}"
        )
    if res["wrong"]:
        print("\nwrong now (scored without your mark):")
        for w in res["wrong"][:20]:
            kind = "missed good page" if w["useful"] else "counted a bad page"
            print(f"  {kind}: {w['score']:.2f} {w['title'][:60]}\n     {w['url']}")
    return 0

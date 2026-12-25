# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents study site alive``: which bookmarked websites are still
there, which moved to a new name (ADR-0077 §39)."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    al = sub.add_parser(
        "alive",
        help="Visit every website: leave out dead ones, follow ones that moved",
    )
    al.add_argument(
        "host", nargs="?", default=argparse.SUPPRESS, help="only hosts containing this"
    )
    al.add_argument("--host", default="", help="same as HOST")
    al.add_argument("--workers", type=int, default=24, help="sites checked at once")
    al.add_argument("--limit", type=int, default=0, help="only the first N sites")
    al.add_argument(
        "--dry-run", action="store_true", help="show the result, save nothing"
    )
    al.add_argument("--keep", default="", metavar="HOST", help="always index HOST")
    al.add_argument("--unkeep", default="", metavar="HOST", help="undo --keep HOST")
    al.add_argument(
        "--move",
        nargs=2,
        default=None,
        metavar=("HOST", "NEW"),
        help="HOST moved to NEW (proven: redirects, canonical links): read it "
        "as NEW from now on; later checks keep this",
    )
    al.add_argument("--unmove", default="", metavar="HOST", help="undo --move HOST")
    al.add_argument(
        "--show", action="store_true", help="show the last check, visit nothing"
    )
    al.add_argument(
        "--heal",
        action="store_true",
        help="re-check only sites a network error left out or that wait on a "
        "second check (the hourly job does this between full checks)",
    )
    al.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)


def _print(states: dict[str, dict[str, Any]], bkm: dict[str, int]) -> None:
    from workgraph.agents.study.siteindex import alive

    by: dict[str, list[str]] = {}
    for h, st in states.items():
        by.setdefault(str(st.get("state")), []).append(h)
    order = sorted(states, key=lambda h: (-bkm.get(h, 0), h))
    print(
        "  ".join(f"{k}: {len(by.get(k, []))}" for k in ("ok", "moved", *alive.GONE))
        + (f"  kept: {len(by['kept'])}" if by.get("kept") else "")
    )
    moved = [h for h in order if states[h].get("state") == "moved"]
    if moved:
        print("\nMoved (indexed under the new name):")
        for h in moved:
            print(f"  {h:34} -> {states[h].get('final')}")
    gone = [h for h in order if states[h].get("state") in alive.GONE]
    if gone:
        print(
            "\nLeft out (unreachable twice, a domain-for-sale page, now a "
            "different website, broken certificate, 404, or malware/phishing):"
        )
        for h in gone:
            st = states[h]
            print(f"  {h:34} {st.get('state'):10} {str(st.get('detail'))[:66]}")
    print(
        "\nwrong? `study site alive --keep HOST` indexes it anyway; "
        "run `study site alive` again later to re-check"
    )


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import alive, crawl
    from workgraph.agents.study.siteindex import run as siteindex_run

    if args.keep or args.unkeep:
        alive.keep(paths, args.keep or args.unkeep, on=bool(args.keep))
        print(
            f"{args.keep or args.unkeep}: " + ("kept" if args.keep else "check decides")
        )
        _relist(paths)
        return 0
    move = getattr(args, "move", None)
    if move or getattr(args, "unmove", ""):
        host, new = move if move else (args.unmove, "")
        alive.move_to(paths, host, new)
        print(
            f"{host}: moved to {new} (read as {new} from now on; "
            f"undo: study site alive --unmove {host})"
            if new
            else f"{host}: check decides"
        )
        _relist(paths)
        return 0
    if args.scheduled:
        if not (cfg.site_index and cfg.refs_online):
            return 0  # website index off, or offline: nothing to visit
        age = alive.days_since_check(paths)
        if age is not None and age < siteindex_run.ALIVE_EVERY_DAYS:
            every = siteindex_run.ALIVE_EVERY_DAYS
            print(f"last check {age} days ago; next after {every}")
            args.heal = True  # between full checks: undo network-error verdicts
    raw = crawl.candidates(paths, alive=False)
    raw += crawl.blog_hosts(paths, raw)  # blogs that replace company sites
    bkm = {s["host"]: int(s.get("bookmarks") or 0) for s in raw}
    if args.show:
        _print(alive.load(paths), bkm)
        return 0
    sites = [s for s in raw if args.host.lower() in s["host"]]
    if args.limit and not getattr(args, "heal", False):
        sites = sites[: args.limit]  # heal: --limit caps the sites re-checked
    if not sites:
        print("no websites match")
        return 0
    if getattr(args, "heal", False):
        return _heal(args, paths, sites)
    before = {h: str(v.get("state")) for h, v in alive.load(paths).items()}
    from workgraph.agents.study.siteindex import blocklist

    bad = blocklist.refresh(paths, log=print)  # malware/phishing hosts
    print(f"visiting {len(sites)} websites ({args.workers} at once) ...")
    got = alive.check(
        paths, sites, workers=args.workers, log=print, dry_run=args.dry_run, bad=bad
    )
    states = {
        h: {"state": p.state, "final": p.final, "detail": p.detail}
        for h, p in got.items()
    }
    _print(states, bkm)
    changed = [
        f"  {h}: {before.get(h, 'new')} -> {p.state}"
        + (f" {p.final}" if p.final else "")
        for h, p in got.items()
        if before.get(h) not in (None, p.state, "kept")
    ]
    if changed:
        print(f"\nChanged since the last check ({len(changed)}):")
        print("\n".join(changed))
    if args.dry_run:
        print("(dry run: nothing saved)")
    else:
        _relist(paths)
    return 0


def _heal(args: argparse.Namespace, paths: HubPaths, sites: list[Any]) -> int:
    """Re-check sites a network error left out and sites waiting on their
    second check, with a few working sites as the network check."""
    from workgraph.agents.study.siteindex import alive

    picked, canaries = alive.heal_sites(
        paths, sites, limit=args.limit or alive.HEAL_PER_RUN
    )
    if not picked:
        print(
            "nothing to re-check: no site was left out by a network error "
            "or waits on a second check"
        )
        return 0
    before = {h: str(v.get("state")) for h, v in alive.load(paths).items()}
    print(
        f"re-checking {len(picked)} websites a network error left out or that "
        f"wait on a second check ({len(canaries)} working ones as the network check)"
    )
    got = alive.check(
        paths,
        picked + canaries,
        workers=args.workers,
        log=print,
        dry_run=args.dry_run,
        mark="rechecked",
        archive=False,
    )
    back = sorted(
        h for h in (s["host"] for s in picked)
        if before.get(h) in alive.GONE and got[h].state in alive.LIVE
    )  # fmt: skip
    still = sum(1 for s in picked if got[s["host"]].state in alive.GONE)
    print(f"back in the index: {len(back)}; still left out: {still}")
    if back:
        print("  " + ", ".join(back[:30]) + (" ..." if len(back) > 30 else ""))
    if args.dry_run:
        print("(dry run: nothing saved)")
    elif back:
        _relist(paths)
    return 0


def _relist(paths: HubPaths) -> None:
    from workgraph.agents.study.siteindex import list as siteindex_list

    p = siteindex_list.refresh(paths)
    if p is not None:
        print(f"list updated: {paths.display(p)}")

# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents skills park|unpark``: print and apply skill_park."""

from __future__ import annotations

import argparse
import json

from workgraph.agents import skill_park
from workgraph.agents.context import HubPaths


def _park(args: argparse.Namespace, paths: HubPaths) -> int:
    found = skill_park.candidates(paths, days=args.days, min_age=args.min_age)
    chars = sum(c.chars for c in found)
    if args.json:
        print(json.dumps({
            "skills": [{"skill": c.name, "owner": c.owner, "chars": c.chars}
                       for c in found],
            "chars": chars, "tokens": chars // 4,
        }, indent=2))  # fmt: skip
    elif not found:
        print(f"no unused third-party skill (last {args.days} days)")
        return 0
    else:
        by_owner: dict[str, list[str]] = {}
        for c in found:
            by_owner.setdefault(c.owner, []).append(c.name)
        for who, names in sorted(by_owner.items()):
            print(f"{who} ({len(names)}): {', '.join(names)}")
        print(f"\n{len(found)} unused third-party skill(s): about {chars // 4} "
              "tokens of skill list on every prompt, in every AI client")  # fmt: skip
    if not args.yes:
        if not args.json:
            print("dry run; park them with `workgraph agents skills park --yes` "
                  "(`skills unpark NAME` brings one back)")  # fmt: skip
        return 0
    moved = skill_park.park(paths, found)
    if not args.json:
        print(f"parked {len(moved)} -> {paths.display(skill_park.parked_dir(paths))}; "
              "hub sync parks them again if an installer puts them back")  # fmt: skip
    return 0


def _unpark(args: argparse.Namespace, paths: HubPaths) -> int:
    parked = skill_park.load_parked(paths)
    if args.list or not (args.names or args.all):
        for name, entry in sorted(parked.items()):
            when = entry.get("parked_at", "")
            print(f"{name:40} {entry.get('owner', '')} (parked {when})")
        print(f"{len(parked)} parked skill(s)")
        return 0
    names = sorted(parked) if args.all else list(args.names)
    unknown = [n for n in names if n not in parked]
    done = skill_park.unpark(paths, names)
    for n in done:
        print(f"unparked {n}")
    for n in unknown:
        print(f"not parked: {n}")
    return 1 if unknown else 0


def cmd(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.skills_command == "park":
        return _park(args, paths)
    return _unpark(args, paths)

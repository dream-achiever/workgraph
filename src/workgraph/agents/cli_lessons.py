# SPDX-License-Identifier: Apache-2.0
"""The `workgraph agents lessons` commands: add, list, review, approve and promote
lessons

Split out of :mod:`workgraph.agents.cli` (ADR-0105): it reads that module's
names at call time (``_base.X``), so a patch of ``cli.X`` reaches this code
too."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, cast

from workgraph.agents.context import HubPaths, SyncContext


def _cmd_lessons(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents import lessons as les

    sub = args.lessons_command
    if sub == "add":
        try:
            lid, count = les.add_lesson(
                paths, args.component, args.mistake, args.fix, args.session
            )
        except ValueError as exc:  # the text was refused: an answer, not a failure
            from workgraph import featurelog

            featurelog.verdict(f"agents lessons: {exc}")
            raise
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {"id": lid, "count": count, "ready": count >= les.READY_COUNT}
                )
            )
            return 0
        ready = " (recurring: ready to promote)" if count >= les.READY_COUNT else ""
        print(f"lesson {lid}: seen {count}x{ready}")
        if args.component == "rules":
            from workgraph.agents import components

            hits = components.suggest(paths, f"{args.mistake} {args.fix}")
            if hits:
                print(
                    "hint: this lesson names files of "
                    + ", ".join(f"skill:{h}" for h in hits)
                    + f"; route it there with `workgraph agents lessons retag {lid} "
                    f"skill:{hits[0]}`"
                )
    elif sub == "retag":
        new = les.retag_lesson(paths, args.id, args.component)
        print(f"lesson {args.id} -> {new} [{args.component}] (still pending)")
    elif sub == "suggest":
        from workgraph.agents import components

        comps = components.load(paths)
        rows = []
        for lid, e in les.list_lessons(paths, "pending"):
            if e["component"] != "rules":
                continue
            hits = components.suggest(paths, f"{e['mistake']} {e['fix']}", comps)
            if hits:
                rows.append({"id": lid, "to": [f"skill:{h}" for h in hits],
                             "mistake": e["mistake"][:120]})  # fmt: skip
        if getattr(args, "json", False):
            print(json.dumps(rows, indent=2))
        for r in [] if getattr(args, "json", False) else rows:
            print(f"{r['id']} -> {', '.join(r['to'])}\n    {r['mistake']}")
        if not getattr(args, "json", False):
            print(f"{len(rows)} pending 'rules' lesson(s) name a component skill")
    elif sub == "list":
        items = les.list_lessons(paths, None if args.all else "pending")
        items = [i for i in items if args.component in (None, i[1]["component"])]
        if not items:
            print("no lessons")
        for lid, e in items:
            mark = (
                "*"
                if e["count"] >= les.READY_COUNT and e["status"] == "pending"
                else " "
            )
            print(f"{mark} {lid} {e['status']:8} {e['count']}x [{e['component']}]")
            print(f"    mistake: {e['mistake']}\n    fix:     {e['fix']}")
    elif sub == "groups":
        from workgraph.agents.lesson_groups import pending_groups

        groups = pending_groups(paths)
        if getattr(args, "json", False):
            print(json.dumps([
                {"group": g.gid, "component": g.component, "seen": g.seen,
                 "words": g.words[:6], "lessons": [lid for lid, _ in g.members]}
                for g in groups
            ], indent=2))  # fmt: skip
            return 0
        if not groups:
            print("no pending lessons")
        for g in groups:
            print(f"{g.gid} [{g.component}] {len(g.members)} lesson(s), seen "
                  f"{g.seen}x; words: {', '.join(g.words[:6])}")  # fmt: skip
            for lid, e in g.members:
                print(f"    {lid} {e['count']}x {e['mistake'][:100]}")
        return 0
    elif sub == "review" and getattr(args, "group", False):
        if not sys.stdin.isatty():
            print(
                "lessons review is interactive; run it in a terminal", file=sys.stderr
            )
            return 2
        return cast(int, _base()._review_lesson_groups(paths))
    elif sub == "review":
        if not sys.stdin.isatty():
            print(
                "lessons review is interactive; run it in a terminal", file=sys.stderr
            )
            return 2
        for lid, e in les.list_lessons(paths, "pending"):
            print(f"\n{lid} {e['count']}x [{e['component']}]")
            print(f"  mistake: {e['mistake']}\n  fix:     {e['fix']}")
            raw = _base()._ask("[p]romote, [r]eject, [s]kip, [q]uit? ")
            answer = raw.strip().lower() if raw is not None else None
            if answer in ("p", "promote"):
                target = les.promote_lesson(SyncContext(paths), lid)
                print(f"  promoted into {paths.display(target)}")
            elif answer in ("r", "reject"):
                les.reject_lesson(paths, lid)
                print("  rejected")
            elif answer in ("q", "quit", None):
                break
    else:
        ids = _base()._lesson_ids(args, paths)
        for lid in ids:
            if sub == "promote":
                target = les.promote_lesson(SyncContext(paths), lid)
                print(f"promoted {lid} into {paths.display(target)}")
            else:
                les.reject_lesson(paths, lid)
                print(f"rejected {lid}")
    return 0


def _lesson_ids(args: argparse.Namespace, paths: HubPaths) -> list[str]:
    from workgraph.agents.lesson_groups import find_group

    if bool(args.id) == bool(getattr(args, "group", None)):
        raise ValueError("give one lesson id or --group GID")
    if args.id:
        return [args.id]
    return [lid for lid, _ in find_group(paths, args.group).members]


def _review_lesson_groups(paths: HubPaths) -> int:
    from workgraph.agents import lessons as les
    from workgraph.agents.lesson_groups import pending_groups

    def decide(lid: str, answer: str) -> None:
        if answer == "p":
            target = les.promote_lesson(SyncContext(paths), lid)
            print(f"  {lid} promoted into {paths.display(target)}")
        else:
            les.reject_lesson(paths, lid)
            print(f"  {lid} rejected")

    for group in pending_groups(paths):
        print(f"\n{group.gid} [{group.component}] {len(group.members)} lesson(s), "
              f"seen {group.seen}x")  # fmt: skip
        for lid, e in group.members:
            print(f"  {lid} {e['count']}x mistake: {e['mistake']}\n"
                  f"  {' ' * len(lid)}     fix:     {e['fix']}")  # fmt: skip
        raw = _base()._ask(
            "[p]romote all, [r]eject all, split one by one [x], [s]kip, [q]uit? "
        )
        answer = (raw or "q").strip().lower()[:1]
        if answer == "q":
            break
        if answer in ("p", "r"):
            for lid, _ in group.members:
                decide(lid, answer)
        elif answer == "x":
            for lid, e in group.members:
                one = _base()._ask(
                    f"  {lid} {e['mistake'][:70]} [p]romote/[r]eject/[s]kip? "
                )
                pick = (one or "s").strip().lower()[:1]
                if pick in ("p", "r"):
                    decide(lid, pick)
    return 0


def _base() -> Any:
    from workgraph.agents import cli as base

    return base

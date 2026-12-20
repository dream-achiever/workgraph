# SPDX-License-Identifier: Apache-2.0
"""``career stories redact`` and ``career stories postmortem`` (ADR-0093 §9)."""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import postmortems as pm
from workgraph.agents.career import postmortems_drill as pd
from workgraph.agents.career import redact, stories
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod


def add_parsers(ss: Any) -> None:
    rd = ss.add_parser("redact", help="A story with names, hosts and secrets replaced")
    rd.add_argument("id", nargs="?")
    rd.add_argument("--all", action="store_true", help="every story not dropped")
    rd.add_argument(
        "--check", action="store_true", help="only report leaks; exit 1 if any"
    )
    rd.add_argument("--out", help="write the redacted text here (owner only)")
    pmp = ss.add_parser("postmortem", help="Drill a public postmortem in STAR")
    pmp.add_argument("--category", default="")
    pmp.add_argument("--list", action="store_true", help="categories or entries")
    pmp.add_argument("--refresh", action="store_true", help="fetch the list now")
    pmp.add_argument("--followups", type=int, default=5)
    pmp.add_argument("--no-judge", action="store_true")


def _chosen(args: argparse.Namespace, paths: HubPaths) -> list[dict[str, Any]]:
    data = stories.load(paths)
    if args.id:
        return [stories.get(data, args.id)]
    if args.all:
        return stories.of_status(data, "draft", "confirmed")
    raise ValueError("give a story id or --all")


def _redact(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    from workgraph.agents.career.cli_stories import render

    rows = _chosen(args, paths)
    if args.check:
        bad = 0
        for s in rows:
            r = redact.from_config(cfg)
            r.redact(render(s))
            bad += bool(r.counts)
            print(f"{s['id']}  {redact.summary(r.counts)}")
        print(f"{bad} of {len(rows)} stories would change on export")
        return 1 if bad else 0
    r = redact.from_config(cfg)
    text = r.redact("\n".join(render(s) for s in rows))
    print(f"redacted: {redact.summary(r.counts)}", file=sys.stderr)
    if args.out:
        out = Path(args.out).expanduser()
        out.write_text(text + "\n", encoding="utf-8")
        out.chmod(0o600)
        print(f"wrote {out} ({len(rows)} stories)")
    else:
        print(text)
    return 0


def _ask(prompt: str) -> str:
    from workgraph.agents.career.cli import ask_lines

    return ask_lines(prompt)


def _list(entries: list[pm.Entry], done: dict[str, Any], category: str) -> int:
    if not category:
        for c, n, p in pm.categories(entries, done):
            print(f"{c:28} {n:4} incidents, {p} practised")
        return 0
    for e in pm.in_category(entries, category):
        mark = "x" if e.key in done else " "
        print(f"[{mark}] {e.key}  {e.company[:24]:24} {e.summary[:90]}")
    return 0


def _postmortem(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    entries = pm.load(paths, refresh=args.refresh, log=lambda m: print(m))
    done = pm.practice(paths)["done"]
    if args.list:
        return _list(entries, done, args.category)
    e = pm.pick(pm.in_category(entries, args.category), done, random.Random())
    if e is None:
        raise ValueError(f"no postmortems in category {args.category!r}")
    got = pd.run(e, _ask, print, args.followups)
    if not got["answer"].strip():
        print("no answer; nothing saved")
        return 0
    print("\n" + "\n".join(stories_star_lines(got)))
    _judge(args, paths, cfg, got)
    row = pd.record(paths, e, got, clock.today())
    print(
        f"practised {row['drills']}x; review card #{row['card']} in deck 'postmortems'"
    )
    return 0


def stories_star_lines(got: dict[str, Any]) -> list[str]:
    from workgraph.agents.career import stories_star

    out = stories_star.star_lines(got["star"])
    out.append(f"Incident checklist {got['score']}/10:")
    out += [f"  {'x' if ok else ' '} {k}" for k, ok in got["checklist"].items()]
    return out


def _judge(
    args: argparse.Namespace,
    paths: HubPaths,
    cfg: cfgmod.CareerConfig,
    got: dict[str, Any],
) -> None:
    if args.no_judge:
        return
    from workgraph.agents.career import mock
    from workgraph.agents.career.cli import try_models

    m = try_models(paths, cfg)
    if not m:
        print("no local model: STAR shape and checklist only, no rubric grade")
        return
    rubric = mock.load_rubric(paths, "behavioural")
    sess = mock.Session(
        "behavioural", cfg.level, cfg.mock_role(paths),
        mock.Question(pd.QUESTION, "postmortem"), 10, got["turns"],
    )  # fmt: skip
    names = mock.judges_for(m[2], m[1], cfg.models)
    lines, verdicts, errors = mock.grade(rubric, sess, [(m[0], n) for n in names])
    for err in errors:
        print(f"  judge failed: {err}")
    row = mock.save(paths, sess, lines, verdicts, "", clock.local())
    if row["overall"] is not None:
        print(f"Judges ({', '.join(row['judges'])}): {row['overall']}/10")


SUB = {"redact": _redact, "postmortem": _postmortem}

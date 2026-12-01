# SPDX-License-Identifier: Apache-2.0
"""``study talks add|run|list|sources``: talk transcripts for the notes index
(ADR-0093 §4). Each handler is ``(args, paths, cfg) -> int``."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import talks

# Free talk sources on the goal topics. Every URL was checked live (HTTP 200
# and the page title) on 2026-12-01; YouTube handles were checked by title.
SOURCES = (
    ("USENIX (SREcon, OSDI, NSDI talks)", "https://www.youtube.com/@usenix"),
    ("SREcon: incidents, SRE", "https://www.usenix.org/conferences/byname/925"),
    ("OSDI: distributed systems", "https://www.usenix.org/conferences/byname/179"),
    ("InfoQ presentations (QCon)", "https://www.infoq.com/presentations/"),
    ("InfoQ on YouTube", "https://www.youtube.com/@InfoQ"),
    ("CMU Database Group: databases", "https://www.youtube.com/@CMUDatabaseGroup"),
    ("Strange Loop: systems, languages", "https://www.youtube.com/@StrangeLoopConf"),
    ("GOTO Conferences: architecture, scale", "https://www.youtube.com/@GOTO-"),
    ("Papers We Love: papers explained", "https://www.youtube.com/@PapersWeLove"),
    ("AI Engineer: AI engineering", "https://www.youtube.com/@aiDotEngineer"),
)


def add_parsers(s: Any) -> None:
    t = s.add_parser(
        "talks", help="Conference talks as transcripts in your notes index"
    )
    ts = t.add_subparsers(dest="talks_command", required=True)
    a = ts.add_parser("add", help="Queue a talk URL (YouTube, conference page)")
    a.add_argument("url")
    a.add_argument("--title", default="", help="title to use (default: the video's)")
    r = ts.add_parser("run", help="Transcribe queued talks (captions first)")
    r.add_argument("--limit", type=int, default=3, help="talks at most (default 3)")
    ls = ts.add_parser("list", help="Queued, done and failed talks")
    ls.add_argument("--json", action="store_true")
    ts.add_parser("sources", help="Free talk sources for your goal topics")


def _talks(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    cmd = args.talks_command
    if cmd == "add":
        row, new = talks.add(paths, args.url, args.title)
        print(f"{'queued' if new else 'already ' + row['state']}: {row['url']}")
        return 0
    if cmd == "run":
        from workgraph.agents.study import cli as base

        counts = talks.run(paths, args.limit, talks.default_tools(paths), base._log)
        print(json.dumps(counts))
        return 0
    if cmd == "list":
        rows = talks.load(paths)
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        if not rows:
            print("no talks; add one: workgraph agents study talks add URL")
        for row in rows:
            extra = row.get("file") or row.get("reason") or ""
            print(f"{row['state']:<7} {row['url']}  {extra}".rstrip())
        return 0
    for name, url in SOURCES:
        print(f"{name}\n  {url}")
    return 0


HANDLERS = {"talks": _talks}

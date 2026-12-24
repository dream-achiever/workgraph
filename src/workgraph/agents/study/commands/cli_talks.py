# SPDX-License-Identifier: Apache-2.0
"""``study talks add|run|list|sources``: talk transcripts for the notes index
(ADR-0093 §4). Each handler is ``(args, paths, cfg) -> int``."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.videos import talks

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
    r.add_argument(
        "--scheduled",
        action="store_true",
        help="the study-talks job: with talks_auto on, find new talks on your "
        "goals and set aside off-goal ones first",
    )
    ls = ts.add_parser("list", help="Queued, done and failed talks")
    ls.add_argument("--json", action="store_true")
    ts.add_parser("sources", help="Free talk sources for your goal topics")
    f = ts.add_parser("follow", help="Follow a YouTube channel for new talks")
    f.add_argument("url", help="e.g. https://www.youtube.com/@usenix")
    f.add_argument("--remove", action="store_true", help="stop following it")
    ts.add_parser("channels", help="YouTube channels followed for new talks")
    pg = ts.add_parser(
        "progress",
        help="Per YouTube channel: videos done, queued, failed, set aside",
    )
    pg.add_argument("name", nargs="?", default="", help="only channels matching this")
    pg.add_argument(
        "--all", action="store_true", help="also followed channels with no video yet"
    )
    pg.add_argument("--json", action="store_true")
    d = ts.add_parser(
        "discover",
        help="Queue new videos of followed channels that fit your goals; "
        "set aside ones that no longer fit",
    )
    d.add_argument("--json", action="store_true")
    sb = ts.add_parser(
        "subscriptions", help="Your YouTube subscriptions and their goal verdicts"
    )
    sb.add_argument("--refresh", action="store_true", help="read them again now")
    sb.add_argument("--json", action="store_true")
    rv = ts.add_parser(
        "review", help="Judge subscribed channels against your goals (local model)"
    )
    rv.add_argument("--limit", type=int, default=40, help="channels at most")
    rv.add_argument(
        "--apply",
        action="store_true",
        help="unsubscribe off-goal channels (needs talks_unsubscribe on)",
    )
    rs = ts.add_parser("resubscribe", help="Subscribe again to a channel")
    rs.add_argument("channel_id")


def _talks(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    cmd = args.talks_command
    if cmd == "add":
        row, new = talks.add(paths, args.url, args.title)
        print(f"{'queued' if new else 'already ' + row['state']}: {row['url']}")
        return 0
    if cmd == "run":
        from workgraph.agents.study.commands import cli as base

        if getattr(args, "scheduled", False) and not cfg.talks_auto:
            print("talks_auto is off (study config --talks-auto on); nothing to do")
            return 0
        if getattr(args, "scheduled", False):
            print(json.dumps(_discover(paths, cfg, base._log)))
        counts = talks.run(paths, args.limit, talks.default_tools(paths), base._log)
        print(json.dumps(counts))
        return 0
    if cmd in ("follow", "channels", "discover"):
        return _channels(args, paths, cfg)
    if cmd == "progress":
        return _progress(args, paths, cfg)
    if cmd in ("subscriptions", "review", "resubscribe"):
        from workgraph.agents.study.commands import cli_talks_subs

        return cli_talks_subs.run(args, paths, cfg)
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


def _discover(
    paths: HubPaths, cfg: cfgmod.StudyConfig, log: Any
) -> dict[str, dict[str, Any]]:
    from workgraph.agents.study.siteindex import goal_fit
    from workgraph.agents.study.videos import talks_discover as disc

    judge = goal_fit.judge(paths, cfg)
    out: dict[str, dict[str, Any]] = {}
    if cfg.talks_channels == "subscriptions":
        from workgraph.agents.study.commands import cli_talks_subs

        out.update(cli_talks_subs.scheduled(paths, cfg, judge, log))
    if cfg.talks_catalog:
        from workgraph.agents.study.videos import talks_catalog

        out["catalog"] = {"followed": talks_catalog.sync(paths, cfg.talks_channels)}
    strict = cfg.talks_strict
    out["discover"] = disc.discover(
        paths, judge, log=log, mode=cfg.talks_channels, strict=strict
    )
    out["prune"] = disc.prune(paths, judge, log=log, strict=strict)
    return out


def _channels(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study.videos import talks_discover as disc

    cmd = args.talks_command
    if cmd == "follow":
        try:
            url, changed = disc.follow(paths, args.url, args.remove, cfg.talks_channels)
        except ValueError as exc:
            print(f"error: {exc}")
            return 2
        word = "stopped following" if args.remove else "following"
        print(f"{word}: {url}" if changed else f"no change: {url}")
        return 0
    if cmd == "channels":
        for url in disc.channels(paths, cfg.talks_channels):
            print(url)
        if not cfg.talks_auto:
            print("note: talks_auto is off (study config --talks-auto on)")
        return 0
    from workgraph.agents.study.commands import cli as base

    got = _discover(paths, cfg, base._log)
    print(json.dumps(got, indent=2) if args.json else json.dumps(got))
    return 0


def _progress(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    """``talks progress``: one row per channel, like ``site status``."""
    from workgraph.agents.study.commands.cli_site import _bar
    from workgraph.agents.study.videos import talks_discover as disc
    from workgraph.agents.study.videos import talks_progress as tp

    rows = tp.progress(paths, cfg.talks_channels, args.name, args.all)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("no channel videos yet: workgraph agents study talks discover")
        return 0
    print(f"{'channel':<32} {'done':>14} {'queued':>6} {'fail':>4} "
          f"{'off-goal':>8} {'shorts':>6}")  # fmt: skip
    for r in rows:
        print(
            f"{r['name'][:32]:<32} {_bar(r['share'])} {r['queued']:>6} "
            f"{r['failed']:>4} {r['off-goal']:>8} {r['shorts']:>6}"
        )
    real = [
        r for r in rows if r["videos"] and r["channel"] not in (tp.UNKNOWN, tp.BY_HAND)
    ]
    done = sum(r["done"] for r in rows)
    print(
        f"{len(real)} channels with videos (of "
        f"{len(disc.channels(paths, cfg.talks_channels))} followed); "
        f"{done} of {sum(r['videos'] for r in rows)} videos done"
    )
    unknown = next((r["videos"] for r in rows if r["channel"] == tp.UNKNOWN), 0)
    if unknown:
        print(
            f"{unknown} videos were queued before channels were kept: "
            "`talks discover` fills in their channel as it reads each feed again"
        )
    return 0


HANDLERS = {"talks": _talks}

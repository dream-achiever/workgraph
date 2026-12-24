# SPDX-License-Identifier: Apache-2.0
"""``study sites``: the learning sites whose pages ground the daily answers."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.learnsites import sites


def add_parsers(s: Any) -> None:
    st = s.add_parser(
        "sites",
        help="Learning sites you study on: their pages back the daily answers",
    )
    sub = st.add_subparsers(dest="sites_command", required=True)
    a = sub.add_parser("add", help="Add a site (read through its sitemap)")
    a.add_argument("url", help="e.g. https://example.com/")
    a.add_argument(
        "--paths",
        nargs="*",
        default=[],
        metavar="PATH",
        help="only pages under these paths, e.g. /guides/ /blog/ (default: all)",
    )
    a.add_argument(
        "--tier",
        choices=sites.TIERS,
        default="expert",
        help="how much its pages are trusted against other references",
    )
    a.add_argument(
        "--kind",
        choices=sites.KINDS,
        default="sitemap",
        help="sitemap: public pages; praxistao: your courses in progress "
        "(sign-in token in the Keychain)",
    )
    a.add_argument(
        "--signin",
        choices=sites.SIGNIN,
        default="none",
        help="cookies: send your browser's sign-in for this site, read fresh "
        "on every sync (sign in again there when it expires)",
    )
    a.add_argument(
        "--profile",
        default="",
        help="browser profile to read the sign-in from (folder or email)",
    )
    r = sub.add_parser("remove", help="Stop using a site")
    r.add_argument("url")
    sub.add_parser("list", help="Sites, saved pages and last sync")
    sy = sub.add_parser("sync", help="Fetch new or changed pages now")
    sy.add_argument("--max", type=int, default=sites.MAX_PAGES, help="pages per site")
    c = sub.add_parser(
        "catalog", help="Built-in list of good, lesser-known learning sites by field"
    )
    c.add_argument("--topic", nargs="*", default=[], help="show only these fields")
    c.add_argument(
        "--add",
        nargs="+",
        metavar="TOPIC",
        help="use the sites of these fields (or: all); yours stay as they are",
    )
    b = sub.add_parser(
        "bookmarks",
        help="Learning sites in your browser bookmarks (Chrome, Brave, Edge, Arc)",
    )
    b.add_argument("--profile", default="", help="one profile (folder or email)")
    b.add_argument("--limit", type=int, default=30, help="suggestions shown")
    b.add_argument(
        "--min", type=int, default=2, help="field words a site's bookmarks must hold"
    )
    b.add_argument(
        "--check", action="store_true",
        help="fetch each suggestion and keep those with a readable article",
    )  # fmt: skip
    b.add_argument(
        "--add", action="store_true", help="add the readable ones (implies --check)"
    )
    b.add_argument("--json", action="store_true", help="machine-readable output")
    h = sub.add_parser(
        "health",
        help="What the automatic upkeep found, repaired, retired (--sites-auto)",
    )
    h.add_argument("--now", action="store_true", help="repair and find now")
    m = sub.add_parser("match", help="Saved pages a concept would be grounded on")
    m.add_argument("concept")
    lk = sub.add_parser(
        "lookup",
        help="Read the catalog sites (and sites they link to) for one concept now",
    )
    lk.add_argument("concept")
    lk.add_argument("--focus", default="", help="the role's focus, e.g. 'backend'")
    lk.add_argument(
        "--force", action="store_true", help="even if looked up in the last days"
    )


def _sites(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.commands import cli

    cmd = args.sites_command
    if cmd == "add":
        site = sites.add(
            paths, args.url, args.paths, args.tier, args.kind, args.signin,
            args.profile,
        )  # fmt: skip
        print(json.dumps(site))
        print("fetch its pages now: workgraph agents study sites sync")
        return 0
    if cmd == "remove":
        print("removed" if sites.remove(paths, args.url) else "not configured")
        return 0
    if cmd == "sync":
        out = sites.sync(paths, log=cli._log, max_pages=max(1, args.max))
        print(json.dumps(out, indent=1))
        if not cfg.refs_online:
            print("note: --refs is off, so daily runs do not sync on their own")
        return 0
    if cmd == "catalog":
        return _catalog(args, paths)
    if cmd == "bookmarks":
        return _bookmarks(args, paths)
    if cmd == "health":
        return _health(args, paths)
    if cmd == "lookup":
        from workgraph.agents.study.learnsites import sites_lookup

        out = sites_lookup.lookup(
            paths, args.concept, args.focus, log=cli._log, force=args.force
        )
        print(json.dumps(out, indent=1))
        for sc, p in sites.matching(paths, args.concept):
            print(f"{sc:.2f}  {p['title']}  {p['url']}")
        return 0
    if cmd == "match":
        hits = sites.matching(paths, args.concept)
        for sc, p in hits:
            print(f"{sc:.2f}  {p['title']}  {p['url']}")
        if not hits:
            print("no saved page fits; answers use the other references")
        return 0
    state = cfgmod.read_obj(sites.library_dir(paths) / "state.json")
    saved = sites.pages(paths)
    for s in sites.load(paths):
        host = sites.host_of(s["url"])
        n = sum(1 for p in saved if sites.host_of(str(p["url"])) == host)
        under = " ".join(s["paths"]) or "all pages"
        print(
            f"{host:28} {n:4} page(s)  {s['tier']:9} {under}  "
            f"synced {state.get(host) or 'never'}"
        )
    if not sites.load(paths):
        print("no sites; add one: workgraph agents study sites add URL --paths /a/")
    from workgraph.agents.study.learnsites import sites_lookup

    found = sites_lookup.found_sites(paths)
    if found:
        print(f"\nread on demand for your concepts ({len(found)} site(s); "
              "add one for good with `study sites add URL`):")  # fmt: skip
        for host, row in found:
            via = row.get("via", "?")
            src = f"  (linked from {row['from']})" if row.get("from") else ""
            print(f"  {host:28} {int(row.get('pages') or 0):4} page(s)  {via:7}{src}")
    return 0


def _catalog(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.study.learnsites import sites_catalog as cat

    rows = cat.load()
    try:
        if args.add:
            added, kept = cat.add(paths, cat.pick(rows, args.add))
            print(f"added {added} site(s); {kept} already configured")
            print("fetch their pages now: workgraph agents study sites sync")
            return 0
        chosen = cat.pick(rows, args.topic) if args.topic else []
    except ValueError as exc:
        print(f"error: {exc}")
        return 2
    if not args.topic:
        for topic, n in cat.topics(rows).items():
            print(f"{topic:22} {n:3} site(s)")
        print("show a field: --topic databases; use it: --add databases")
        return 0
    have = {sites.host_of(s["url"]) for s in sites.load(paths)}
    for r in chosen:
        mark = "*" if sites.host_of(r["url"]) in have else " "
        print(f"{mark} {sites.host_of(r['url']):34} {r['why']}")
    print("* = already in your sites")
    return 0


def _bookmarks(args: argparse.Namespace, paths: HubPaths) -> int:
    from pathlib import Path

    from workgraph.agents.study.feeds import fetch
    from workgraph.agents.study.learnsites import sites_bookmarks as bm
    from workgraph.agents.study.learnsites import sites_catalog as cat

    found = bm.files(Path.home(), args.profile)
    if not found:
        print("no bookmarks found in Chrome, Brave, Edge, Arc or Chromium")
        return 1
    marks = [b for _, f in found for b in bm.read(f)]
    skip = {sites.host_of(s["url"]) for s in sites.load(paths)}
    skip |= {sites.host_of(r["url"]) for r in cat.load()}
    out = bm.suggest(marks, cat.fields(), skip, max(1, args.min))[: max(1, args.limit)]
    if args.check or args.add:
        from workgraph.agents.study.commands import cli

        out = bm.check_all(out, fetch, log=cli._log)
    added = 0
    if args.add:
        for s in out:
            sites.add(paths, s.url, s.paths, "expert")
            added += 1
    if args.json:
        print(json.dumps([s.row() for s in out], indent=1))
        return 0
    print(
        f"{len(marks)} bookmark(s) in {len(found)} profile(s); {len(out)} "
        "learning site(s) not yet in your sites or the catalog"
    )
    for s in out:
        topics = ",".join(s.row()["topics"][:3])
        under = " ".join(s.paths)
        print(f"  {s.host:34} {s.bookmarks:3} bookmark(s)  {topics:34} {under}")
        if s.readable:
            print(f"  {'':34} readable: {s.readable}")
    if args.add:
        print(f"added {added} site(s); fetch them: workgraph agents study sites sync")
    elif out and not args.check:
        print("check they give readable articles: --check; use them: --add")
    return 0


def _health(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.study.commands import cli
    from workgraph.agents.study.learnsites import sites_auto
    from workgraph.agents.study.pack import heal

    if args.now:
        data = sites_auto.load(paths)
        data.pop("found", None)  # find now, not in a week
        sites_auto._save(paths, data)
        out = sites.sync(paths, log=cli._log, only_due=True)
        sites_auto.run(paths, out, log=cli._log)
    data = sites_auto.load(paths)
    print(f"bookmarks last read: {data.get('found') or 'never'} "
          f"(every {sites_auto.FIND_DAYS} days)")  # fmt: skip
    for host, row in sorted(data["hosts"].items()):
        verdict = row.get("verdict") or "configured"
        extra = f" retry {row['retry']}" if verdict == "rejected" else ""
        print(f"  {host:34} {row.get('source', 'you'):9} {verdict:10} "
              f"used {int(row.get('used') or 0):3}  fails {int(row.get('fails') or 0)}"
              f"{extra}  {row.get('reason', '')[:60]}")  # fmt: skip
    kinds = (
        "site-widened",
        "site-removed",
        "site-retired",
        "site-empty",
        "sites-found",
    )
    for row in heal.journal(paths, limit=200):
        if row.get("kind") in kinds:
            print(f"{row['at']}  {row['kind']:13} {row['detail']}")
    return 0


HANDLERS = {"sites": _sites}

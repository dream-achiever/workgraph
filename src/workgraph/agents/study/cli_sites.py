# SPDX-License-Identifier: Apache-2.0
"""``study sites``: the learning sites whose pages ground the daily answers."""

from __future__ import annotations

import argparse
import json
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import sites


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
    r = sub.add_parser("remove", help="Stop using a site")
    r.add_argument("url")
    sub.add_parser("list", help="Sites, saved pages and last sync")
    sy = sub.add_parser("sync", help="Fetch new or changed pages now")
    sy.add_argument("--max", type=int, default=sites.MAX_PAGES, help="pages per site")
    m = sub.add_parser("match", help="Saved pages a concept would be grounded on")
    m.add_argument("concept")


def _sites(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import cli

    cmd = args.sites_command
    if cmd == "add":
        site = sites.add(paths, args.url, args.paths, args.tier, args.kind)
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
    return 0


HANDLERS = {"sites": _sites}

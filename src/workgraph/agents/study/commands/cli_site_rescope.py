# SPDX-License-Identifier: Apache-2.0
"""``study site rescope HOST [--show | --undo DAY]``: run the re-scope pass
(``siteindex.rescope``) for one site now: its post roots from the site's own
sitemap and pages, then the out-of-scope pages the changed scope rule takes
in back to the queue. The crawl runs the same pass on every run; this one
shows what it did, and ``--undo DAY`` puts a day's pages back out of scope."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    rs = sub.add_parser(
        "rescope",
        help="Queue out-of-scope pages a changed scope rule now takes in "
        "(then: study site index HOST)",
    )
    rs.add_argument(
        "host",
        nargs="?",
        default=argparse.SUPPRESS,
        help="the site's host (exact, as in study site status)",
    )
    rs.add_argument("--host", default="", help="same as HOST")
    rs.add_argument("--show", action="store_true", help="the saved rule and moves")
    rs.add_argument(
        "--undo",
        default="",
        metavar="DAY",
        help="put that day's pages back out of scope",
    )


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import crawl, rescope, store

    host = str(getattr(args, "host", "") or "").strip().lower()
    if not host:
        print("name the site: workgraph agents study site rescope HOST")
        return 2
    if host not in store.hosts(paths):
        print(f"no index for {host}: workgraph agents study site status")
        return 1
    with store.connect(paths, host, create=False) as con:
        if args.show:
            print("\n".join(rescope.lines(con, host)))
            return 0
        if args.undo:
            n = rescope.undo(con, args.undo)
            print(f"{host}: {n} pages put back out of scope (moves of {args.undo})")
            return 0
    site = next((s for s in crawl.candidates(paths) if s["host"] == host), None)
    if site is None:
        print(f"{host} is not read by the indexer any more: nothing to re-scope")
        return 1
    with store.connect(paths, host, create=False) as con:
        site = rescope.with_roots(con, site)
        n = rescope.run(con, site, clock.today().isoformat(), print)
    roots = ", ".join(site.get("post_roots") or ()) or "none"
    print(
        f"{host}: post roots from its sitemap and pages: {roots}; {n} pages "
        f"queued again; read them: workgraph agents study site index {host}"
    )
    return 0

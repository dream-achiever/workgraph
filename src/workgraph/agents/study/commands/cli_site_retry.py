# SPDX-License-Identifier: Apache-2.0
"""``study site retry [HOST]``: queue every failed page of your website
indexes again now, instead of a few a run after 1, 7 and 30 days
(``siteindex_outage.retry_now``). ``study site index HOST`` then reads them."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    rt = sub.add_parser(
        "retry", help="Queue every failed page again now (then: study site index)"
    )
    rt.add_argument(
        "host", nargs="?", default=argparse.SUPPRESS, help="only hosts containing this"
    )
    rt.add_argument("--host", default="", help="same as HOST")


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.siteindex import outage, store

    only = (args.host or "").strip().lower()
    total = 0
    for host in store.hosts(paths):
        if only and only not in host:
            continue
        with store.connect(paths, host, create=False) as con:
            n = outage.retry_now(con)
        if n:
            print(f"{host}: {n} failed pages queued")
            total += n
    print(
        f"{total} failed pages queued; read them now: workgraph agents study site index"
    )
    return 0

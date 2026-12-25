# SPDX-License-Identifier: Apache-2.0
"""``study site render``: read JavaScript-built pages (course platforms) in
workgraph's study Chrome (ADR-0077 §39.2)."""

from __future__ import annotations

import argparse
from typing import Any

from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def add_parser(sub: Any) -> None:
    rn = sub.add_parser(
        "render",
        help="Read JavaScript course pages (Udemy, Coursera, ...) in the study browser",
    )
    rn.add_argument("--on", action="store_true", help="render pages that need it")
    rn.add_argument("--off", action="store_true", help="plain downloads only")
    rn.add_argument("--add", metavar="HOST", help="always render HOST")
    rn.add_argument("--remove", metavar="HOST", help="stop always rendering HOST")
    rn.add_argument(
        "--test", metavar="URL", help="render one page now and show what was read"
    )


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.learnsites import sites
    from workgraph.agents.study.siteindex import render

    changed = False
    if args.on or args.off:
        cfg.site_render = bool(args.on)
        changed = True
    for host, add in ((args.add, True), (args.remove, False)):
        if not host:
            continue
        h = host.strip().lower().removeprefix("www.")
        rest = [x for x in cfg.site_render_hosts if x != h]
        cfg.site_render_hosts = sorted([*rest, h]) if add else rest
        changed = True
        if not add and render.forget(paths, h):  # also a site the runs learned
            print(f"{h}: no longer rendered first because the runs learned it")
    if changed:
        cfgmod.save(paths, cfg)
    print(f"render JavaScript pages: {'on' if cfg.site_render else 'off'}")
    print(f"  always rendered: {', '.join(sorted(render.RENDER_HOSTS))}")
    if cfg.site_render_hosts:
        print(f"  you added: {', '.join(cfg.site_render_hosts)}")
    print("  other sites: rendered only when a download is an empty JavaScript shell")
    print(
        f"  learned: a site is rendered first after {render.LEARN_AFTER} such shells "
        "were built and no bot check (undo: --remove HOST)"
    )
    if not args.test:
        return 0
    r = render.Renderer(
        paths, cfg.site_browser, cfg.site_profile, cfg.site_render_hosts, log=print
    )
    if not r.ready():
        print("study browser: not running and could not be started")
        return 1
    try:
        raw = r.render(args.test).decode("utf-8", errors="replace")
    except Exception as exc:
        report.exception("study-sites", "run", exc)
        print(f"could not render {args.test}: {exc}")
        return 1
    title, text = sites.page_text(raw)
    has = "wg-transcript" in raw
    print(f"title: {title or '(none)'}")
    print(
        f"text: {len(text)} characters" + (" (with a video transcript)" if has else "")
    )
    print(text[:600])
    return 0

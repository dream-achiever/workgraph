# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads``: the board.

``list``, ``open``, ``serve``, ``board``, ``applied``, ``show``, ``promote``
and ``vote``.

Split out of :mod:`workgraph.agents.career.cli_leads` with no change in
behaviour; ``cli_leads`` still exposes every name. Shared helpers are read
through ``base`` (that module) at call time, so a test that replaces one
there still reaches this code.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from typing import Any

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import (
    digest,
    runner,
    serve,
)
from workgraph.agents.context import HubPaths


def _list(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    day = dt.date.fromisoformat(args.day) if args.day else runner.latest_day(paths)
    if day is None:
        print("no leads yet; run `workgraph agents career leads run`")
        return 0
    data = runner.load_day(paths, day)
    leads = base._new_leads(data, args.all)
    if args.ai:
        leads = [x for x in leads if digest.is_ai(x)]
    if args.json:
        print(json.dumps([x.to_json() for x in leads], indent=2, ensure_ascii=False))
        return 0
    print(digest.markdown(day.isoformat(), cfg, leads, data))
    return 0


def _open(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    link = serve.url(cfg)
    if not serve.running(cfg):
        started = serve.start_detached(cfg)
        if not started:
            raise ValueError(
                f"the board did not start on {link}; try "
                "`workgraph agents career leads serve` to see why"
            )
        if not serve.agent_installed(paths):
            print(
                "started the board for this login; keep it running with "
                "`workgraph agents career leads board install`"
            )
    cmd = serve.open_command(paths.home, cfg)
    print(link)
    if sys.platform == "darwin":
        subprocess.run(cmd, check=False, timeout=30)
    print("Pin it once: right-click the tab > Pin. It reloads itself after each run.")
    return 0


def _serve(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    serve.serve(paths, args.port or cfg.port, log=base._log)
    return 0


def _board(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if args.action == "install":
        plist = serve.install_agent(paths)
        print(f"installed {plist}; board on {serve.url(cfg)}")
    elif args.action == "remove":
        gone = serve.remove_agent(paths)
        print("removed the board LaunchAgent" if gone else "no board LaunchAgent")
    else:
        agent = "installed" if serve.agent_installed(paths) else "not installed"
        live = "answers" if serve.running(cfg) else "does not answer"
        print(f"LaunchAgent: {agent}; {serve.url(cfg)} {live}")
    return 0


def _applied(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    res = serve.act(paths, "applied", {"id": x.id, "resume": args.resume})
    print(f"applied: {res['job']} {x.title} — {x.company}")
    return 0


def _show(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    print(f"{x.id}  {x.title} — {x.company}  (via {x.label})")
    print(f"  url: {x.url}")
    print(
        f"  posted: {x.posted or '?'}  location: {x.location or '-'}  "
        f"pay: {x.pay or '-'}"
    )
    print(
        f"  hours: {x.night} — {x.night_why}"
        + (f" [model {x.model}]" if x.model else "")
    )
    print(f"  eligible: {x.eligible_why}")
    print(
        f"  type: {'/'.join(x.engagement) or 'not posted'}  "
        f"AI: {x.ai:g}  score: {x.score:g}"
    )
    print(f"  why: {'; '.join(x.reasons)}")
    print(f"\n{x.text[:1500]}")
    return 0


def _promote(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    job, created = pipeline.add(
        paths,
        title=x.title,
        company=x.company,
        url=x.url,
        source=x.source,
        lead_id=x.id,
        next_action=args.next,
        due=args.due,
    )
    print(
        f"{'added' if created else 'already in pipeline'}: {job['id']} "
        f"[{job['stage']}] {job['title']} — {job['company']}"
    )
    return 0


def _vote(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if args.vote == "clear":
        x = runner.find_lead(paths, args.id)
        n = runner.unvote(paths, x.id)
        print(f"cleared {n} down vote(s): {x.title} — {x.company}")
        return 0
    x = runner.vote(paths, args.id, args.vote == "up")
    print(f"voted {args.vote}: {x.title} — {x.company}")
    return 0


# at the end: either module may be imported first (no partial-import error)
from workgraph.agents.career import cli_leads as base  # noqa: E402

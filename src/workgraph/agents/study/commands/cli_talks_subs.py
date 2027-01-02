# SPDX-License-Identifier: Apache-2.0
"""``study talks subscriptions|review|resubscribe``: your YouTube
subscriptions as the talk finder's channels (``talks_review``)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod


def _home(paths: HubPaths) -> Path:
    return Path(getattr(paths, "home", None) or Path.home())


def scheduled(
    paths: HubPaths, cfg: cfgmod.StudyConfig, judge: Any, log: Any
) -> dict[str, dict[str, Any]]:
    """The ``study-talks`` job's subscription steps: read them (daily),
    then review a slice; a missing sign-in is reported, not fatal."""
    from workgraph.agents.study.videos import talks_review as tr
    from workgraph.agents.study.videos import youtube_subs

    out: dict[str, dict[str, Any]] = {}
    try:
        out["subscriptions"] = tr.refresh(
            paths, _home(paths), google=cfg.site_google_auto
        )
    except (OSError, ValueError, youtube_subs.NotSignedIn) as exc:
        log(f"talks: subscriptions not read: {exc}")
        out["subscriptions"] = {"error": str(exc)[:200]}
    out["review"] = tr.review(
        paths,
        judge,
        _home(paths),
        log=log,
        # a job sends your Google session only after `--google auto` (core.google)
        unsubscribe=cfg.talks_unsubscribe and cfg.site_google_auto,
        strict=cfg.talks_strict,
    )
    return out


def run(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study.commands import cli as base
    from workgraph.agents.study.siteindex import goal_fit
    from workgraph.agents.study.videos import talks_discover as disc
    from workgraph.agents.study.videos import talks_review as tr
    from workgraph.agents.study.videos import youtube_subs

    cmd = args.talks_command
    try:
        if cmd == "resubscribe":
            ok = tr.resubscribe(paths, args.channel_id, _home(paths))
            print("subscribed again" if ok else "YouTube refused; try again later")
            return 0 if ok else 1
        if cmd == "review":
            if args.apply and not cfg.talks_unsubscribe:
                print("--apply needs: study config --talks-unsubscribe on")
                return 2
            tr.refresh(paths, _home(paths), google=cfg.site_google_auto)
            judge = goal_fit.judge(paths, cfg, always=True)
            got = tr.review(paths, judge, _home(paths), log=base._log,
                            limit=args.limit, unsubscribe=args.apply,
                            strict=cfg.talks_strict)  # fmt: skip
            print(json.dumps(got))
            if judge is not None and judge.why_not:
                print(f"note: judged by words only ({judge.why_not}); "
                      "nothing is called off-goal without the model")  # fmt: skip
            return 0
        info = tr.refresh(
            paths, _home(paths), force=args.refresh, google=cfg.site_google_auto
        )
    except (OSError, ValueError, youtube_subs.NotSignedIn) as exc:
        print(f"error: {exc}")
        return 1
    data = disc._load(paths)
    rows = [
        {"id": i, "title": s.get("title", ""), "handle": s.get("handle", ""),
         **{k: v for k, v in (data["review"].get(i) or {}).items()
            if k in ("verdict", "day", "on_goal")}}
        for i, s in data["subs"].items()
    ]  # fmt: skip
    if args.json:
        print(json.dumps({"subscriptions": rows,
                          "unsubscribed": data["unsubscribed"]}, indent=2))  # fmt: skip
        return 0
    counts: dict[str, int] = {}
    for r in rows:
        v = str(r.get("verdict") or "not reviewed")
        counts[v] = counts.get(v, 0) + 1
    if info.get("next"):
        print(f"list read: {info['read']}; read it again: {info['next']}")
    print(f"{info['channels']} subscriptions: "
          + ", ".join(f"{n} {v}" for v, n in sorted(counts.items())))  # fmt: skip
    for r in data["unsubscribed"][-20:]:
        print(f"unsubscribed {r.get('day')}: {r.get('title')} "
              f"(study talks resubscribe {r.get('id')})")  # fmt: skip
    return 0

# SPDX-License-Identifier: Apache-2.0
"""The study status, progress and follow commands

Split out of :mod:`workgraph.agents.study.cli` (ADR-0105): it reads that
module's names at call time (``_base.X``), so a patch of ``cli.X`` reaches this
code too."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, cast

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.commands.cli_jobs import (
    _improve_in_background as _improve_in_background,
)
from workgraph.agents.study.core import wallpaper
from workgraph.agents.study.pack import background, lockscreen, models, runner
from workgraph.agents.study.pack import progress as progressmod


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    now = clock.local()
    state = runner.load_state(paths)
    pack = runner.latest_pack(paths, cfg.study_day(now))
    from workgraph.agents.schedule.model import load_jobs

    data: dict[str, Any] = {
        "config": cfg.to_json(),
        "quiet_now": cfg.in_quiet(now),
        "paused": bool(state.get("paused")),
        "showing": bool(state.get("showing")),
        "rotation": state.get("rotation") or {},
        "latest_pack": str(pack) if pack else "",
        "days_studied": len(state.get("history") or []),
        "last_error": state.get("last_error", ""),
        "scheduled": _base().JOB in load_jobs(paths),
    }
    snap = _base()._snapshot(paths)
    data["writer"] = snap.to_json()
    data["lock_screen"] = lockscreen.to_json(cfg, wallpaper.managed_picture(), state)
    try:
        _, roles = _base()._models(paths, cfg)
        data["models"] = {
            "writer": roles.writer,
            "reviewer": roles.reviewer,
            "reviewers": list(roles.reviewers),
            "judge": roles.judge,
            **({"judge2": roles.judge2} if roles.judge2 else {}),
            "judge_proven": roles.judge_proven,
            "benched": list(roles.benched),
            "embedder": roles.embedder,
            "skipped": list(roles.skipped),
        }
    except (ValueError, RuntimeError) as exc:
        data["models"] = {"error": str(exc)}
    if getattr(args, "json", False):  # bare `study` falls back to status
        print(json.dumps(data, indent=2))
        return 0
    now_state = "quiet" if data["quiet_now"] else "cards on"
    print(
        f"roles: {', '.join(cfg.roles)}; "
        f"quiet {cfg.quiet_from}-{cfg.quiet_to} on {_base()._days(cfg.quiet_days)} "
        f"(now {now_state})"
        + (
            f"; quiet hours off until end of {cfg.quiet_off_until}"
            if cfg.quiet_off(now)
            else ""
        )
    )
    print(f"models: {data['models']}")
    m = data["models"]
    if m.get("judge"):
        print(
            f"checks: claim by claim, checklist, code checks, {cfg.revise_rounds} "
            f"revision round(s); references {'on' if cfg.refs_online else 'off'}; "
            f"judge {m['judge']} "
            + (f"and {m['judge2']} (must agree) " if m.get("judge2") else "")
            + (
                "proven"
                if m.get("judge_proven")
                else "not proven yet (`workgraph agents study eval run`)"
            )
        )
    print(f"packs are written: {_base().power_rule(cfg)}")
    print(
        f"latest pack: {data['latest_pack'] or '-'}; "
        f"days studied: {data['days_studied']}"
    )
    showing = "yes" if data["showing"] else "no"
    paused = " (paused)" if data["paused"] else ""
    print(f"on screen: {showing}{paused}; rotation {data['rotation']}")
    for line in lockscreen.status_lines(cfg, data["lock_screen"]["managed_picture"]):
        print(line)
    scheduled = (
        "yes" if data["scheduled"] else "no (workgraph agents study schedule install)"
    )
    print(f"scheduled job `{_base().JOB}`: {scheduled}")
    for line in progressmod.describe(snap):
        print(line)
    from workgraph.agents.study.pack import improve

    for rev, st in sorted(improve.stats(paths).items()):
        claims = st["confirmed"] + st["rejected"]
        wrong = (
            f", {100 * st['rejected'] // claims}% of its claims rejected"
            if claims
            else ""
        )
        print(
            f"reviewer {rev}: {st['answers']} answer(s) checked, "
            f"{st['confirmed']} error(s) confirmed{wrong}, {st['open']} open"
            + (" (benched: too many wrong claims)" if models.unreliable(st) else "")
        )
    if data["last_error"]:
        print(f"last error: {data['last_error']}")
    return 0


def _snapshot(paths: HubPaths) -> progressmod.Snapshot:
    def loaded() -> list[dict[str, Any]]:
        from workgraph.agents.localmodels.backend import make_runtime

        return make_runtime(paths).loaded()

    return progressmod.snapshot(paths, loaded=loaded)


def _progress(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    snap = _base()._snapshot(paths)
    if args.json:
        print(json.dumps(snap.to_json(), indent=2))
        return 0
    for line in progressmod.describe(snap):
        print(line)
    if not args.follow:
        if snap.running and snap.log:
            print("  follow it: workgraph agents study progress --follow")
        return 0
    if not snap.running:
        for line in snap.last_lines:
            print(f"  | {line}")
        return 0
    return cast(int, _base()._follow(paths, snap, args.interval, args.heartbeat))


def _follow(
    paths: HubPaths, snap: progressmod.Snapshot, interval: float, heartbeat: float
) -> int:
    """Print new log lines as they come; a heartbeat while a model is thinking."""
    import time

    log = snap.log or background.log_path(paths)
    pos = log.stat().st_size if log.is_file() else 0
    last_beat = time.monotonic()
    try:
        while True:
            time.sleep(interval)
            if log.is_file():
                size = log.stat().st_size
                if size < pos:  # rotated
                    pos = 0
                if size > pos:
                    with log.open("rb") as fh:
                        fh.seek(pos)
                        chunk = fh.read(size - pos)
                    pos = size
                    sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                    sys.stdout.flush()
                    last_beat = time.monotonic()
            if not runner.generation_running(paths):
                print("writer finished")
                for line in progressmod.describe(_base()._snapshot(paths)):
                    print(line)
                return 0
            if time.monotonic() - last_beat >= heartbeat:
                cur = _base()._snapshot(paths)
                mem = "models in memory: " + progressmod.memory(cur)
                left = (
                    f", ~{progressmod.ago(cur.eta_s)} left"
                    if cur.eta_s is not None
                    else ""
                )
                flag = " STALLED?" if cur.stalled else ""
                _base()._log(
                    f"…still working{flag}: {cur.done}/{cur.total} answers, "
                    f"last activity {progressmod.ago(cur.idle_s)} ago, {mem}{left}"
                )
                last_beat = time.monotonic()
    except KeyboardInterrupt:
        print("\nstopped following; the writer keeps going")
        return 0


def _days(days: list[str]) -> str:
    if days == cfgmod.WEEKDAYS[:5]:
        return "mon-fri"
    return ",".join(days) or "no day"


def _base() -> Any:
    from workgraph.agents.study.commands import cli as base

    return base

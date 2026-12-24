# SPDX-License-Identifier: Apache-2.0
"""``study rebuild``: every earlier pack (PDF and note) written again from
scratch with today's pipeline, on local models only (``rebuild.py``)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import signal
import time
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study.pack import rebuild


def add_parsers(s: Any) -> None:
    r = s.add_parser(
        "rebuild",
        help="Write every earlier pack (PDF and note) again from scratch with "
        "today's pipeline; local models, office day in the model hours",
    )
    r.add_argument("--since", help="YYYY-MM-DD: only packs from this day on")
    r.add_argument(
        "--again", action="store_true", help="start over after a finished rebuild"
    )
    r.add_argument(
        "--max-minutes",
        type=int,
        default=None,
        help="start no new day after this long (default 100, or none when "
        "the office queue gives a stop time); the next run continues",
    )
    r.add_argument("--status", action="store_true", help="days done and left")
    r.add_argument("--json", action="store_true")


def _status(paths: HubPaths, as_json: bool) -> int:
    data = rebuild.load(paths)
    if as_json:
        print(json.dumps({**data, "left": rebuild.remaining(data)}, indent=1))
        return 0
    if not data:
        print("no rebuild yet; `workgraph agents study rebuild` starts one")
        return 0
    left = rebuild.remaining(data)
    print(
        f"rebuild {data.get('run')}: {len(data['days']) - len(left)} of "
        f"{len(data['days'])} day(s) done, {len(left)} left"
    )
    for day in data["days"]:
        row = (data.get("done") or {}).get(day) or {}
        state = row.get("status", "waiting")
        what = row.get("pack") or row.get("error") or ""
        print(f"  {day}  {state:<8} {what}")
    return 0


def _rebuild(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.hub.model_hours import mark_background

    if args.status:
        return _status(paths, args.json)
    mark_background()  # its model work obeys the model hours (ADR-0087)
    # a stop (the office queue's time limit sends SIGTERM) unwinds like Ctrl-C:
    # the day being written gets its old pack back, and the queue retries later
    previous = signal.signal(signal.SIGTERM, _stop)
    try:
        with rebuild.lock(paths):
            return _locked(args, paths, cfg)
    except rebuild.RebuildBusy as exc:
        print(f"rebuild waits: {exc}")
        return rebuild.RETRY_LATER
    finally:
        signal.signal(signal.SIGTERM, previous)


def _stop(_sig: int, _frame: Any) -> None:
    raise SystemExit(rebuild.RETRY_LATER)


def _locked(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents import officequeue
    from workgraph.agents.study.commands import cli
    from workgraph.agents.study.pack import runner

    now = clock.local()
    since = dt.date.fromisoformat(args.since) if args.since else None
    data = rebuild.begin(paths, cfg.study_day(now), since, args.again, now)
    if not rebuild.remaining(data):
        print(
            f"all {len(data['days'])} earlier pack(s) rebuilt in run {data['run']} "
            "(--again starts over)"
        )
        return 0
    closed = officequeue.office_open(paths, now)
    if closed:
        print(f"rebuild waits: {closed} (the office queue runs it on an office day)")
        return rebuild.RETRY_LATER
    rt, roles = cli._models(paths, cfg)  # local runtime: refuses *-cloud models
    cli._log(
        f"rebuild {len(rebuild.remaining(data))} day(s): writer {roles.writer}, "
        f"reviewers {', '.join(roles.reviewers)}, embedder {roles.embedder or '-'}"
    )
    log = rebuild.safe_log(cli._log)  # no BrokenPipe crash when the reader is gone
    chat = cli._chat(rt)
    embed = cli._embedder(rt, roles.embedder) if roles.embedder else None

    def write(day: dt.date, pick: Any) -> runner.Generated:
        return runner.generate(
            paths,
            cfg,
            roles,
            chat,
            embed,
            clock.local(),
            log,
            force=True,
            # checked between steps: on battery or the hours closing, the day
            # stops early and gets its old pack back, without using a try
            may_run=lambda: (
                cli.can_write(cfg) and not officequeue.office_open(paths, clock.local())
            ),
            day=day,
            rebuild=True,
            pick=pick,
        )

    res = rebuild.run(
        paths,
        cfg,
        data,
        write,
        cli._log,
        open_reason=lambda: (
            officequeue.office_open(paths, clock.local()) or _today_first(paths, cfg)
        ),
        deadline=_deadline(args.max_minutes),
        finish_by=_finish_by(paths),
    )
    print(
        f"rebuilt {len(res.rebuilt)}, kept old {len(res.kept)}, left {len(res.left)}"
        + (f" ({res.stopped})" if res.left and res.stopped else "")
    )
    return rebuild.RETRY_LATER if res.left else 0


def _today_first(paths: HubPaths, cfg: cfgmod.StudyConfig) -> str:
    """Why an earlier day must wait: today's pack is not written yet. The
    rebuild shares the writer and the model hours with it, and a rebuild that
    ran all afternoon left 2026-12-08 without a pack."""
    from workgraph.agents.study.pack import runner

    now = clock.local()
    if runner.load_state(paths).get("paused"):
        return ""
    if runner.days_to_write(paths, cfg, now):
        return "today's pack is written first"
    return ""


def _deadline(max_minutes: int | None) -> float | None:
    """No new day after ``--max-minutes``; by default 100 minutes, unless the
    office queue said when it stops the command (``_finish_by`` then rules)."""
    from workgraph.agents import officequeue

    if max_minutes is None and officequeue.stop_at_env() is not None:
        return None
    return time.monotonic() + max(1, max_minutes or 100) * 60


def _finish_by(paths: HubPaths) -> float | None:
    """A ``time.monotonic()`` value every started day must end before: the
    office queue's stop time for this command and the model hours closing."""
    from workgraph.agents import officequeue
    from workgraph.agents.hub import model_hours as hours

    now = clock.local()
    ends = []
    stop = officequeue.stop_at_env()
    if stop is not None:
        ends.append(stop - now.timestamp())
    close = hours.load_safe(paths).closes_at(now)
    if close is not None:
        ends.append((close - now).total_seconds())
    return time.monotonic() + min(ends) if ends else None


HANDLERS = {"rebuild": _rebuild}

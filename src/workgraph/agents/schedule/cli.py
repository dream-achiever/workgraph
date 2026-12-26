# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents schedule``: add, list, run, dispatch, status, logs, remove,
install, uninstall and remedies."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from collections.abc import Callable
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import (
    contract,  # noqa: F401  (public name, ADR-0105)
    contracts,
    launchd,
    remedies,
    runner,
)
from workgraph.agents.schedule.model import (
    BUILTINS,
    EVENTS,
    NOTIFY,
    Job,
    Step,
    builtin_job,
    load_jobs,
    load_state,
    parked,
    save_jobs,
)


def add_schedule_parser(asub: Any) -> None:
    p = asub.add_parser(
        "schedule",
        help="Your commands on a schedule, with preconditions, triggers and remedies",
    )
    sub = p.add_subparsers(dest="schedule_command", required=True)

    add = sub.add_parser("add", help="Add or replace a job")
    add.add_argument("name")
    add.add_argument("--builtin", choices=BUILTINS, help="start from a built-in job")
    add.add_argument(
        "--step", action="append", default=[], help="command, repeatable, in order"
    )
    add.add_argument("--timeout", type=int, default=0, help="seconds per step")
    add.add_argument("--at", action="append", default=[], help="HH:MM, repeatable")
    add.add_argument(
        "--every", type=int, default=0, help="interval in minutes (also the fallback)"
    )
    add.add_argument("--on", action="append", default=[], choices=EVENTS)
    add.add_argument(
        "--watch",
        action="append",
        default=[],
        help="file, folder or glob, repeatable: a change runs the job at the "
        "next tick (like launchd WatchPaths)",
    )
    add.add_argument("--days", default="", help="mon,tue,... (default every day)")
    add.add_argument(
        "--requires",
        action="append",
        default=[],
        help="network | ac-power | not-low-power | memory[:GB] | idle-minutes:N | "
        "host:NAME[:PORT] | route:CIDR | command:ARGV (memory: a local model loads "
        "only when it fits in free memory, else a smaller one or run later)",
    )
    add.add_argument(
        "--ensure", default="", help="command that tries to establish a precondition"
    )
    add.add_argument(
        "--ensure-wait", type=int, default=0, help="minutes to wait after --ensure"
    )
    add.add_argument(
        "--retry", type=int, default=0, help="minutes between deferred retries"
    )
    add.add_argument(
        "--once-per-day",
        action="store_true",
        help="after a successful run, later triggers that day do nothing",
    )
    add.add_argument(
        "--expects", action="append", default=[], help="path/glob that must exist"
    )
    add.add_argument(
        "--writes",
        action="append",
        default=[],
        help="declared output: a path, or an output contract as JSON (ADR-0104)",
    )
    add.add_argument("--notify", choices=NOTIFY, default="")
    add.add_argument(
        "--advise",
        action="store_true",
        help="ask a local model for a note on unknown failures",
    )
    add.add_argument(
        "--models",
        action="store_true",
        help="runs local models: start only inside the model hours "
        "(workgraph agents models hours)",
    )
    add.add_argument("--disabled", action="store_true")
    add.add_argument(
        "--no-check",
        action="store_true",
        help="do not test-import each Python step's modules with its interpreter",
    )
    add.add_argument("--json", action="store_true")

    ls = sub.add_parser("list", help="Jobs and when they run")
    ls.add_argument("--json", action="store_true")

    run = sub.add_parser(
        "run", help="Run one job now (conditions apply unless --force)"
    )
    run.add_argument("name")
    run.add_argument("--force", action="store_true", help="ignore preconditions")
    run.add_argument(
        "--wait",
        action="store_true",
        help="when another job is running, wait for it to end instead of giving up",
    )
    run.add_argument("--json", action="store_true")

    disp = sub.add_parser(
        "dispatch", help="One dispatcher tick (what the LaunchAgent runs)"
    )
    disp.add_argument("--only")
    disp.add_argument("--json", action="store_true")

    lane = sub.add_parser(
        "lane",
        help="Run a lane's due jobs while the main lane is busy "
        "(the dispatcher starts it)",
    )
    lane.add_argument("lane")
    lane.add_argument("--events", default="", help="the starting tick's events")
    lane.add_argument("--json", action="store_true")

    st = sub.add_parser(
        "status", help="launchd state, last start, exit and skip reason"
    )
    st.add_argument("name", nargs="?")
    st.add_argument("--json", action="store_true")

    con = sub.add_parser(
        "contract",
        help="Show or set the outputs a job must leave after a successful run",
    )
    con.add_argument("name")
    con.add_argument(
        "--writes",
        action="append",
        default=[],
        help='a path/glob, or a JSON contract: \'{"path": "~/x.md", '
        '"fresh_within": "26h", "min_bytes": 1, "json": false, '
        '"check": "module:func"}\' (repeat; replaces the job\'s writes)',
    )
    con.add_argument("--clear", action="store_true", help="remove the job's writes")
    con.add_argument("--json", action="store_true")

    logs = sub.add_parser("logs", help="The job's log tail and last report")
    logs.add_argument("name")
    logs.add_argument("--lines", type=int, default=60)

    rm = sub.add_parser("remove", help="Remove a job")
    rm.add_argument("name")

    inst = sub.add_parser(
        "install", help="Install the dispatcher LaunchAgent (developer step)"
    )
    inst.add_argument(
        "--migrate-brief",
        action="store_true",
        help="move the brief's own LaunchAgent into this dispatcher",
    )
    inst.add_argument("--print", action="store_true", help="print the plist only")
    sub.add_parser("uninstall", help="Remove the dispatcher LaunchAgent")

    rem = sub.add_parser("remedies", help="The failure -> remedy table")
    rem.add_argument("--match", help="show the row that matches this text")
    rem.add_argument("--json", action="store_true")


def cmd_schedule(args: argparse.Namespace, paths: HubPaths) -> int:
    command = args.schedule_command
    handlers: dict[str, Callable[[argparse.Namespace, HubPaths], int]] = {
        "add": _cmd_add,
        "list": _cmd_list,
        "run": _cmd_run,
        "dispatch": _cmd_dispatch,
        "lane": _cmd_lane,
        "status": _cmd_status,
        "logs": _cmd_logs,
        "contract": _cmd_contract,
        "remove": _cmd_remove,
        "install": _cmd_install,
        "uninstall": _cmd_uninstall,
        "remedies": _cmd_remedies,
    }
    try:
        return handlers[command](args, paths)
    except ValueError as exc:
        print(f"error: {exc}")
        return 2


def _job_from_args(args: argparse.Namespace) -> Job:
    job = builtin_job(args.builtin) if args.builtin else Job(name=args.name, steps=[])
    job.name = args.name
    if args.step:
        job.steps = [Step(shlex.split(s)) for s in args.step]
    if args.timeout:
        for s in job.steps:
            s.timeout_s = args.timeout
    job.at = args.at or job.at
    job.every_minutes = args.every or job.every_minutes
    job.on = args.on or job.on
    job.watch = getattr(args, "watch", None) or job.watch
    job.days = [
        d.strip().lower()[:3] for d in args.days.split(",") if d.strip()
    ] or job.days
    job.requires = args.requires or job.requires
    job.ensure = shlex.split(args.ensure) if args.ensure else job.ensure
    job.ensure_wait_minutes = args.ensure_wait or job.ensure_wait_minutes
    job.retry_minutes = args.retry or job.retry_minutes
    job.once_per_day_after_success = args.once_per_day or job.once_per_day_after_success
    job.expects = args.expects or job.expects
    job.writes = _writes(args.writes) or job.writes
    job.notify = args.notify or job.notify
    job.advise = args.advise or job.advise
    job.models = args.models or job.models
    job.enabled = not args.disabled
    job.validate()
    return job


def _cmd_add(args: argparse.Namespace, paths: HubPaths) -> int:
    job = _job_from_args(args)
    jobs = load_jobs(paths)
    replaced = job.name in jobs
    jobs[job.name] = job
    save_jobs(paths, jobs)
    todo_id = _dispatcher_todo(paths)
    unchecked: list[str] = []
    problems = []
    if not getattr(args, "no_check", False):
        problems = _step_problems(job, paths, unchecked)
    if args.json:
        out = {"job": job.to_json(), "replaced": replaced, "todo": todo_id}
        print(json.dumps(out | ({"problems": problems} if problems else {})))
    else:
        print(f"{'replaced' if replaced else 'added'} job {job.name}: {_when(job)}")
        if todo_id:
            print(
                f"the dispatcher is not installed; developer step {todo_id}: "
                "workgraph agents schedule install"
            )
        for p in problems:
            print(f"warning: {p['text']}")
        if problems:
            print(f"fix the job (replaces it): {problems[0]['command']}")
        for line in unchecked:
            print(f"note: {line}")
    return 0


def _step_problems(
    job: Job, paths: HubPaths, unchecked: list[str] | None = None
) -> list[dict[str, Any]]:
    """Each step that cannot start or lacks a module, with the fixed command
    (stepcheck); the job is added all the same. Steps whose packages could not
    be fetched (offline) go to ``unchecked``."""
    from workgraph.agents.schedule import stepcheck

    found = stepcheck.check_job(job, paths.home, unchecked=unchecked)
    if not found:
        return []
    cmd, lost = stepcheck.add_command(job, found)
    return [p.to_json() | {"command": cmd, "lost": lost} for p in found]


def _dispatcher_todo(paths: HubPaths) -> str:
    """Installing the dispatcher is a developer step (principle 8)."""
    if launchd.plist_file(paths).is_file():
        return ""
    from workgraph.agents.todo import add_item

    iid, _ = add_item(
        paths,
        "Install the workgraph job dispatcher",
        command="workgraph agents schedule install",
        why="Starts a LaunchAgent that runs your scheduled jobs; "
        "persistence is the developer's call",
    )
    return iid


def _when(job: Job) -> str:
    parts = []
    if job.at:
        parts.append("at " + ",".join(job.at))
    if job.every_minutes:
        parts.append(f"every {job.every_minutes} min")
    if job.on:
        parts.append("on " + ",".join(job.on))
    if job.days:
        parts.append("days " + ",".join(job.days))
    if job.requires:
        parts.append("requires " + " ".join(job.requires))
    if job.once_per_day_after_success:
        parts.append("once a day after success")
    if job.models:
        parts.append("local models: in model hours")
    if not job.enabled:
        parts.append("DISABLED")
    return "; ".join(parts)


def _cmd_list(args: argparse.Namespace, paths: HubPaths) -> int:
    jobs = load_jobs(paths)
    if args.json:
        print(json.dumps({n: j.to_json() for n, j in jobs.items()}, indent=2))
        return 0
    if not jobs:
        print("no jobs (workgraph agents schedule add NAME --step CMD --at HH:MM)")
    for name, job in sorted(jobs.items()):
        steps = " && ".join(
            " ".join(s.argv) + (f"  (in {s.cwd})" if s.cwd else "") for s in job.steps
        )
        print(f"{name}: {_when(job)}\n    {steps}")
    if any(j.models for j in jobs.values()):
        from workgraph.agents.hub import model_hours as hours

        print(f"model hours: {hours.load_safe(paths).label()}")
    return 0


def _get(paths: HubPaths, name: str) -> Job:
    jobs = load_jobs(paths)
    if name not in jobs:
        raise ValueError(f"no job {name!r} (workgraph agents schedule list)")
    return jobs[name]


def _cmd_run(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.hub.model_hours import BACKGROUND_ENV

    job = _get(paths, args.name)
    os.environ[BACKGROUND_ENV] = "0"  # typed by the developer: any time
    with runner.machine_lock(paths) as got:
        report = _run_held(paths, job, args) if got else None
    if report is None:
        holder = runner.lock_holder(paths) or "a dispatcher tick"
        if not getattr(args, "wait", False):
            print(
                f"another job is running: {holder}; "
                f"run `workgraph agents schedule run {job.name} --wait` "
                "to start when it ends"
            )
            return 75
        print(f"waiting for {holder} to end ...", file=sys.stderr, flush=True)
        with runner.machine_lock(paths, wait=True):
            report = _run_held(paths, job, args)
    if args.json:
        print(json.dumps(report.to_json(), indent=2))
    else:
        print(runner.render_report(report), end="")
    return {"ok": 0, "review": 3, "deferred": 75}.get(report.status, 1)


def _run_held(paths: HubPaths, job: Job, args: argparse.Namespace) -> runner.RunReport:
    """Run ``job`` now; the caller holds ``machine_lock``."""
    runner.note_holder(paths, f"job {job.name} (schedule run)")
    return runner.run_job(paths, job, force=args.force, reason="manual")


def _cmd_lane(args: argparse.Namespace, paths: HubPaths) -> int:
    events = {e for e in args.events.split(",") if e}
    result = runner.run_lane(paths, args.lane, events)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        at = clock.local().isoformat(timespec="seconds")
        runs = len(result["runs"])
        print(f"{at} lane {args.lane}: {result['status']}; {runs} run(s)")
        for r in result["runs"]:
            print(f"{at} - {r['job']}: {r['status']} ({r.get('reason', '')})")
    return 0


def _cmd_dispatch(args: argparse.Namespace, paths: HubPaths) -> int:
    result = runner.dispatch(paths, only=args.only)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        ran = result["runs"]

        at = clock.local().isoformat(timespec="seconds")  # a gap shows when
        events = ", ".join(result["events"]) or "none"
        print(f"{at} events: {events}; {len(ran)} job(s) ran")
        for r in ran:
            print(f"{at} - {r['job']}: {r['status']} ({r.get('reason', '')})")
    return 0


def _cmd_status(args: argparse.Namespace, paths: HubPaths) -> int:
    jobs = load_jobs(paths)
    state = load_state(paths)["jobs"]
    names = [args.name] if args.name else sorted(jobs)
    if args.name and args.name not in jobs:
        raise ValueError(f"no job {args.name!r}")
    agent = launchd.status(paths)
    data = {"dispatcher": agent, "jobs": {n: state.get(n, {}) for n in names}}
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    loaded = "loaded" if agent.get("loaded") else "not loaded"
    inst = "installed" if agent.get("installed") else "NOT installed"
    print(
        f"dispatcher {launchd.LABEL}: {inst}, {loaded}"
        + (
            f", last exit {agent['last_exit_code']}"
            if "last_exit_code" in agent
            else ""
        )
    )
    for n in names:
        js = state.get(n, {})
        # a job turned off on purpose has not "never run": say it is disabled
        idle = "never ran" if jobs[n].enabled else "disabled"
        line = f"{n}: {js.get('last_status', idle)}"
        if not jobs[n].enabled and js.get("last_status") == "failed":
            # an old failure of a job turned off is no failed job (2026-12-25)
            line = f"{n}: disabled (its last run failed)"
        elif not jobs[n].enabled and "last_status" in js:
            line += " (disabled)"
        if js.get("last_start"):
            line += (
                f", last start {js['last_start']}, last exit {js.get('last_exit', '-')}"
            )
        if js.get("last_skip_reason"):
            line += f", last skip: {js['last_skip_reason']}"
            # older state has no last_skip_at; last_deferred is that same time
            at = js.get("last_skip_at") or js.get("last_deferred")
            if at:
                line += f" at {str(at).replace('T', ' ')[:16]}"
        if jobs[n].enabled and parked(jobs[n], js, clock.today()):
            line += (
                f"; parked: failed the same way {js['same_failure']['count']} times "
                "today, next try at its next slot (now: `workgraph agents schedule "
                f"run {n}`)"
            )
        print(line + f"; {contract_verdict(paths, jobs[n], js)}")
    return 0


def contract_verdict(paths: HubPaths, job: Job, js: dict[str, Any]) -> str:
    """The job's outputs checked against its last run (read-only): a window
    counts from that run's end, so a weekday job is not stale on Sunday."""
    outs = contracts.outputs(job)
    if not outs:
        return "no contract"
    # a job turned off owes no output (health agrees: contracts.still_broken)
    broken = contracts.broken_since_last_run(job, js, home=paths.home)
    if broken is None or not job.enabled:
        idle = "never ran" if job.enabled else "disabled"
        return f"contract ({len(outs)} output(s)): not checked, {idle}"
    if not broken:
        return f"contract ok ({len(outs)} output(s))"
    return f"contract BROKEN: {broken[0].line()}" + (
        f" (+{len(broken) - 1})" if len(broken) > 1 else ""
    )


def _writes(values: list[str]) -> list[str | dict[str, Any]]:
    """``--writes``: a JSON object is an output contract, anything else a path."""
    raw: list[str | dict[str, Any]] = []
    for w in values:
        w = w.strip()
        raw.append(json.loads(w) if w.startswith("{") else w)
    return raw


def _cmd_contract(args: argparse.Namespace, paths: HubPaths) -> int:
    jobs = load_jobs(paths)
    job = jobs.get(args.name)
    if job is None:
        raise ValueError(f"no job {args.name!r}")
    if args.writes or args.clear:
        job.writes = _writes(args.writes)
        job.validate()
        save_jobs(paths, jobs)
    outs = contracts.outputs(job)
    if args.json:
        print(json.dumps({"job": job.name, "writes": [o.to_json() for o in outs]}))
        return 0
    source = "built in" if outs and job.writes != [o.to_json() for o in outs] else "own"
    head = f"{len(outs)} output(s) ({source})" if outs else "no contract"
    print(f"{job.name}: {head}")
    for o in outs:
        print(f"  {o.describe()}")
    return 0


def _cmd_logs(args: argparse.Namespace, paths: HubPaths) -> int:
    _get(paths, args.name)
    rep = runner.report_file(paths, args.name)
    if rep.is_file():
        print(rep.read_text(encoding="utf-8"))
    log = runner.log_file(paths, args.name)
    if log.is_file():
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join(lines[-args.lines :]))
    elif not rep.is_file():
        print(f"no runs yet for {args.name}")
    return 0


def _cmd_remove(args: argparse.Namespace, paths: HubPaths) -> int:
    jobs = load_jobs(paths)
    if jobs.pop(args.name, None) is None:
        raise ValueError(f"no job {args.name!r}")
    save_jobs(paths, jobs)
    print(f"removed job {args.name}")
    return 0


def migrate_brief(
    paths: HubPaths, uninstall_brief: Callable[[HubPaths], bool]
) -> list[str]:
    """Add the built-in brief job and drop the brief's own LaunchAgent."""
    from workgraph.agents.hub import brief_launchd as brief_schedule

    notes = []
    jobs = load_jobs(paths)
    if "brief" not in jobs:
        jobs["brief"] = builtin_job("brief")
        save_jobs(paths, jobs)
        notes.append("added built-in job brief (every 30 min, at wake and login)")
    if brief_schedule.plist_file(paths).is_file() and uninstall_brief(paths):
        notes.append(f"removed the brief's own LaunchAgent {brief_schedule.LABEL}")
    return notes


def _cmd_install(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.print:
        print(launchd.render_plist(paths), end="")
        return 0
    from workgraph.platform import get_platform

    if get_platform().name != "darwin":
        print("the dispatcher is macOS-only")
        return 2
    if args.migrate_brief:
        from workgraph.agents.hub import brief_launchd as brief_schedule

        for note in migrate_brief(paths, brief_schedule.uninstall):
            print(note)
    dest = launchd.install(paths)
    print(f"installed {paths.display(dest)}; jobs: {len(load_jobs(paths))}")
    return 0


def _cmd_uninstall(args: argparse.Namespace, paths: HubPaths) -> int:
    removed = launchd.uninstall(paths)
    print(
        "removed the dispatcher LaunchAgent"
        if removed
        else "dispatcher was not installed"
    )
    return 0


def _cmd_remedies(args: argparse.Namespace, paths: HubPaths) -> int:
    if args.match:
        found = remedies.match(paths, args.match)
        data: Any = found.to_json() if found else None
        if args.json:
            print(json.dumps(data))
        else:
            print(f"{found.name}: {found.remedy}" if found else "no remedy matches")
        return 0 if found else 1
    rows = [{"source": src, **row} for row, src in remedies.load_rows(paths)]
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            rep = f" [repair: {r['repair']}]" if r.get("repair") else ""
            print(f"{r.get('name', 'unnamed')} ({r['source']}){rep}: {r['remedy']}")
    return 0

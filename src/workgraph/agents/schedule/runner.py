# SPDX-License-Identifier: Apache-2.0
"""One job run, and the dispatcher tick that decides which jobs run.

A run: check ``requires`` -> (``ensure`` and wait) -> deferred, or run the
steps in order -> one report (steps, durations, exit codes, deferred reason,
remedy, gaps) -> state, history, notification, and a hub todo when a step
exits :data:`~.model.HUMAN_REVIEW_EXIT`.

The dispatcher (``schedule dispatch``, run by the one LaunchAgent) holds a
machine-wide lock, so only one job runs at a time. It detects the events
since its last tick (login: boot time changed; wake: a long gap between
ticks; network-change: the default route changed) and runs each due job.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import glob
import json
import os
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock as clock
from workgraph import report as _report
from workgraph.agents import procgroup as procgroup
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import conditions, contract, contracts, history, remedies
from workgraph.agents.schedule import (
    deadline as step_deadline,  # noqa: F401 - public name (module_api)
)
from workgraph.agents.schedule.conditions import requires_for as requires_for
from workgraph.agents.schedule.holder import lock_holder as lock_holder
from workgraph.agents.schedule.holder import note_holder as note_holder
from workgraph.agents.schedule.model import (
    HUMAN_REVIEW_EXIT,
    Job,
    due_reason,
    failing,
    load_jobs,
    load_state,
    save_state,
    state_dir,
    watch_signature,
)
from workgraph.agents.schedule.step import DEFER_EXIT as DEFER_EXIT
from workgraph.agents.schedule.step import MEMORY_GATE_ENV as MEMORY_GATE_ENV
from workgraph.agents.schedule.step import TAIL_CHARS as TAIL_CHARS
from workgraph.agents.schedule.step import StepResult as StepResult
from workgraph.agents.schedule.step import _env as _env
from workgraph.agents.schedule.step import _resolve as _resolve
from workgraph.agents.schedule.step import _step_env as _step_env
from workgraph.agents.schedule.step import memory_gated as memory_gated
from workgraph.agents.schedule.step import run_step as run_step
from workgraph.agents.schedule.step import same_failure as same_failure
from workgraph.agents.schedule.step import step_deferred as step_deferred
from workgraph.state import append_text, write_text_atomic
from workgraph.wiring import load_ref

DELEGATE = "workgraph.agents.localmodels.delegate:run"  # resolved at call time

REPORT_TAIL_LINES = 12  # of a failed step's output, in the job's report file
# a step may print lines starting "report: " (its run figures): a passing step
# keeps the last few of them for the job's report; other steps add nothing
REPORT_NOTE = "report: "
REPORT_NOTES_MAX = 5


def step_notes(tail: str) -> list[str]:
    """The ``report: `` lines of a step's output tail, newest last."""
    notes = [
        ln[len(REPORT_NOTE) :].strip()
        for ln in tail.splitlines()
        if ln.startswith(REPORT_NOTE) and ln[len(REPORT_NOTE) :].strip()
    ]
    return notes[-REPORT_NOTES_MAX:]


WAKE_GAP_MINUTES = 20
ENSURE_POLL_S = 30
HISTORY_KEEP_DAYS = history.KEEP_DAYS  # whole days (history.py); 512 KB held ~27 h
HISTORY_KEEP_BYTES = history.KEEP_BYTES  # a safety cap only; days trim first
VPN_ASK_MINUTES = 60  # at most one "turn on VPN" banner per hour


StepRunner = Callable[..., StepResult]  # (argv, timeout_s, log, cwd="")


def _boot_time() -> str:
    try:
        return subprocess.run(
            ["/usr/sbin/sysctl", "-n", "kern.boottime"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _net_fingerprint() -> str:
    table = conditions._route_table()
    lines = [ln.split()[:2] for ln in table.splitlines() if ln.startswith("default")]
    return json.dumps(lines)


def _notify(title: str, message: str) -> bool:
    from workgraph.agents.hub.macos import notify

    return notify(title, message)


def _advise(paths: HubPaths, job: Job, tail: str) -> str:
    # named, not imported: localmodels adds its own jobs to the schedule, so
    # an import here closed a hub cycle (ADR-0105)
    delegate_run = load_ref(DELEGATE)
    result = delegate_run(
        paths,
        "draft",
        tail[-3000:],
        instruction=f"A scheduled job '{job.name}' failed with this output. "
        "Suggest the likely cause and one safe next step.",
        timeout=120,
    )
    return f"[{result.label}] {result.text}" if result.model else ""


@dataclass
class Env:
    probes: conditions.Probes = field(default_factory=conditions.Probes)
    step: StepRunner = run_step
    now: Callable[[], dt.datetime] = dt.datetime.now
    sleep: Callable[[float], None] = time.sleep
    notify: Callable[[str, str], bool] = _notify
    advise: Callable[[HubPaths, Job, str], str] = _advise
    repair: Callable[[list[str]], int] | None = None
    boot_time: Callable[[], str] = _boot_time
    net_fingerprint: Callable[[], str] = _net_fingerprint
    installing: Callable[[], bool] = remedies.self_install_running
    office_open: Callable[[HubPaths, dt.datetime], bool] = lambda paths, now: (
        _models_open(paths, now)
    )
    # starts a named lane's runner in the background (``run_lane``)
    start_lane: Callable[[HubPaths, str, set[str]], bool] = (
        lambda paths, lane, events: _start_lane(paths, lane, events)
    )


# ---- report -----------------------------------------------------------------------
@dataclass
class RunReport:
    job: str
    # ok | incomplete (steps passed, a declared output did not: ADR-0104) |
    # failed | deferred | review | skipped
    status: str
    started: str
    reason: str = ""  # why it ran
    deferred: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    remedy: dict[str, Any] | None = None
    repair: str = ""
    advice: str = ""
    gaps: list[str] = field(default_factory=list)
    contract: list[dict[str, str]] = field(default_factory=list)  # broken outputs
    todo: str = ""
    seconds: float = 0.0

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    def summary(self) -> str:
        if self.status == "deferred":
            return f"{self.job}: deferred ({'; '.join(self.deferred)})"
        bad = [s for s in self.steps if s["exit"]]
        line = f"{self.job}: {self.status}"
        if bad:
            line += f" (step `{' '.join(bad[0]['argv'])}` exit {bad[0]['exit']})"
        if self.remedy:
            line += f" -> {self.remedy['remedy']}"
        if self.contract:
            first = self.contract[0]["path"]
            line += f"; {len(self.contract)} output(s) broken: {first}"
        if self.gaps:
            line += f"; {len(self.gaps)} gap(s)"
        return line


def log_dir(paths: HubPaths) -> Path:
    return paths.home / "Library" / "Logs" / "workgraph" / "jobs"


def log_file(paths: HubPaths, name: str) -> Path:
    return log_dir(paths) / f"{name}.log"


def report_file(paths: HubPaths, name: str) -> Path:
    return state_dir(paths) / "reports" / f"{name}.md"


def history_file(paths: HubPaths) -> Path:
    return state_dir(paths) / "history.jsonl"


def render_report(r: RunReport) -> str:
    out = [
        f"# Job `{r.job}`: {r.status}",
        "",
        f"- started: {r.started} ({r.seconds}s); why: {r.reason or 'manual'}",
    ]
    if r.deferred:
        out.append("- deferred, nothing ran: " + "; ".join(r.deferred))
    for s in r.steps:
        flag = " (timed out)" if s.get("timed_out") else ""
        out.append(
            f"- step `{' '.join(s['argv'])}`: exit {s['exit']}, {s['seconds']}s{flag}"
        )
        out += [f"  - {n}" for n in s.get("notes") or []]
        last = [ln for ln in str(s.get("tail") or "").splitlines() if ln.strip()]
        if last:  # only a failed step keeps its tail
            out += ["", "  ```", *(f"  {ln}" for ln in last[-REPORT_TAIL_LINES:])]
            out += ["  ```", ""]
    if r.remedy:
        out.append(
            f"- remedy ({r.remedy['name']}, {r.remedy['source']}): {r.remedy['remedy']}"
        )
    if r.repair:
        out.append(f"- {r.repair}")
    if r.advice:
        out.append(f"- advice (local draft, not acted on): {r.advice}")
    for b in r.contract:
        out.append(f"- output {b['cause']}: {b['path']}: {b['why']}")
    for g in r.gaps:
        out.append(f"- gap: {g}")
    if r.todo:
        out.append(f"- human review: todo {r.todo}")
    return "\n".join(out) + "\n"


_newer_half = history.newer_half


def _record(paths: HubPaths, r: RunReport) -> None:
    path = report_file(paths, r.job)
    write_text_atomic(path, render_report(r))
    _append_history(paths, r)


def _append_history(paths: HubPaths, r: RunReport) -> None:
    hist = history_file(paths)
    # the cap is read here, at call time, so a patch of runner.HISTORY_KEEP_BYTES holds
    history.trim(hist, HISTORY_KEEP_DAYS, HISTORY_KEEP_BYTES)
    append_text(hist, json.dumps(r.to_json(), sort_keys=True) + "\n")


# ---- one run ------------------------------------------------------------------------
def verify_outputs(
    paths: HubPaths, job: Job, now: dt.datetime
) -> list[contract.Broken]:
    """The job's output contract (``contracts.outputs``) checked at ``now``."""
    return contract.verify(contracts.outputs(job), now, home=paths.home)


def gaps(job: Job) -> list[str]:
    out = []
    for pattern in job.expects:
        expanded = os.path.expanduser(pattern)
        if not glob.glob(expanded):
            out.append(f"expected input missing: {pattern}")
    return out


def _wait_for(job: Job, env: Env, requires: list[str] | None = None) -> list[str]:
    """Run ``ensure`` and poll until the preconditions hold or time runs out."""
    requires = list(job.requires) if requires is None else requires
    blockers = conditions.failing(requires, env.probes)
    if not blockers or not job.ensure:
        return blockers
    env.probes.command(list(job.ensure))
    deadline = env.now() + dt.timedelta(minutes=job.ensure_wait_minutes)
    while True:
        blockers = conditions.failing(requires, env.probes)
        if not blockers or env.now() >= deadline:
            return blockers
        env.sleep(ENSURE_POLL_S)


def _run_steps(paths: HubPaths, job: Job, env: Env, report: RunReport) -> None:
    log = log_file(paths, job.name)
    for step in job.steps:
        extra = {"cwd": step.cwd} if step.cwd else {}
        res = env.step(step.argv, step.timeout_s, log, **extra)
        if res.exit not in (0, HUMAN_REVIEW_EXIT) and remedies.updated_mid_run(
            res.tail
        ):
            # workgraph was reinstalled while this step ran (a commit
            # reinstalls it): the old process imported a module the new
            # install had just replaced. Wait for the install, run again.
            _wait_install(env)
            report.repair = "workgraph was reinstalled mid-step; ran it again"
            res = env.step(step.argv, step.timeout_s, log, **extra)
        # a failed step keeps its output tail, so the report, history and
        # health/evolve readers show the error; a passing step keeps none
        failed = res.exit not in (0, HUMAN_REVIEW_EXIT)
        notes = step_notes(res.tail)
        report.steps.append(
            asdict(res)
            | ({} if failed else {"tail": ""})
            | ({"notes": notes} if notes else {})
        )
        if res.exit == HUMAN_REVIEW_EXIT:
            report.status = "review"
            break
        later = step_deferred(res)
        if later:  # the step asked to run later (memory): not a failure
            report.status, report.deferred = "deferred", [later]
            break
        if res.exit != 0:
            report.status = "failed"
            _remedy(paths, job, report, res.tail, env)
            if (report.remedy or {}).get("name") == "network" and _offline(env):
                # failed for want of the internet (a dark wake at night:
                # skill-drift, 2026-12-15 02:10-08:07): wait for it as a
                # `requires network` job does, and run when it is back
                report.status = "deferred"
                report.deferred = [OFFLINE_BLOCKER]
            break
    if report.status == "ok":
        broken = verify_outputs(paths, job, env.now())
        if broken:  # the steps passed, the job's whole job did not
            report.status = "incomplete"
            report.contract = [b.to_json() for b in broken]
    report.gaps = gaps(job)


def run_job(
    paths: HubPaths,
    job: Job,
    *,
    env: Env | None = None,
    force: bool = False,
    reason: str = "manual",
) -> RunReport:
    env = env or Env()
    began = env.now()
    started_mono = time.monotonic()
    report = RunReport(job.name, "ok", began.isoformat(timespec="seconds"), reason)
    requires = requires_for(paths, job)
    if not force and requires:
        blockers = _wait_for(job, env, requires)
        if blockers:
            report.status, report.deferred = "deferred", blockers
    gate = {} if force or not memory_gated(requires) else {MEMORY_GATE_ENV: "1"}
    if report.status != "deferred":
        with _step_env(gate):
            _run_steps(paths, job, env, report)
    report.seconds = round(time.monotonic() - started_mono, 2)
    if report.status == "review":
        from workgraph.agents.todo import add_item

        report.todo, _ = add_item(
            paths,
            f"Review the output of scheduled job {job.name}",
            command=f"workgraph agents schedule logs {job.name}",
            why="a step exited 3, which asks for human review",
        )
    _update_state(paths, job, report, began)
    _record(paths, report)
    _maybe_notify(job, report, env)
    if report.status == "deferred":
        _maybe_ask_vpn(paths, job, report, env)
    return report


# public, always-on hosts: none answering means this Mac has no internet
INTERNET_PROBES = (("one.one.one.one", 443), ("dns.google", 443))
OFFLINE_BLOCKER = "network: no internet when the step ran (it failed for that)"


def _offline(env: Env) -> bool:
    """No public host answers: a failure the remedies table calls ``network``
    was the Mac's, not the job's (a dead host alone keeps the job failed)."""
    return all(env.probes.tcp(h, p) for h, p in INTERNET_PROBES)


def vpn_hosts(blockers: list[str]) -> list[str]:
    """Hosts a deferred job could not reach (``host:H:P: unreachable|dns``)."""
    out = []
    for b in blockers:
        if b.startswith("host:") and b.endswith((": unreachable", ": dns")):
            out.append(b.split(":", 2)[1])
    return out


def _maybe_ask_vpn(paths: HubPaths, job: Job, r: RunReport, env: Env) -> None:
    """Network up but a job's host unreachable: almost always a VPN (or
    private network) that is off. Ask the developer to turn it on, in the
    model hours on an office day only, at most once per ``VPN_ASK_MINUTES``."""
    hosts = vpn_hosts(r.deferred)
    if not hosts or any(b.startswith("network:") for b in r.deferred):
        return
    if conditions.check("network", env.probes):  # no network at all: not VPN
        return
    now = env.now()
    if not env.office_open(paths, now):
        return
    state = load_state(paths)
    last = state.get("vpn_ask", {}).get("at")
    if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(
        minutes=VPN_ASK_MINUTES
    ):
        return
    env.notify(
        "workgraph: turn on VPN",
        f"job {job.name} cannot reach {', '.join(hosts)} although the network "
        "is up; it runs once the VPN is on",
    )
    state["vpn_ask"] = {"at": now.isoformat(timespec="seconds"), "job": job.name}
    save_state(paths, state)


INSTALL_WAIT_S = 600


def _wait_install(env: Env) -> None:
    waited = 0
    while env.installing() and waited < INSTALL_WAIT_S:
        env.sleep(ENSURE_POLL_S)
        waited += ENSURE_POLL_S


def _remedy(paths: HubPaths, job: Job, report: RunReport, tail: str, env: Env) -> None:
    try:
        found = remedies.match(paths, tail)
    except ValueError as exc:
        report.repair = f"remedies table unreadable: {exc}"
        return
    if found:
        report.remedy = found.to_json()
        if found.repair:
            _, msg = remedies.run_repair(found, env.repair)
            report.repair = msg
        return
    if job.advise:
        try:
            report.advice = env.advise(paths, job, tail)
        except Exception as exc:  # advice is optional; never fail the report
            _report.exception("schedule", "_remedy", exc)
            report.advice = f"(no advice: {type(exc).__name__})"


def _update_state(paths: HubPaths, job: Job, r: RunReport, began: dt.datetime) -> None:
    with state_lock(paths):
        _update_state_locked(paths, job, r, began)


def _update_state_locked(
    paths: HubPaths, job: Job, r: RunReport, began: dt.datetime
) -> None:
    state = load_state(paths)
    js = state["jobs"].setdefault(job.name, {})
    stamp = began.isoformat(timespec="seconds")
    js["last_status"] = r.status
    js["last_start"] = stamp
    js["last_end"] = (began + dt.timedelta(seconds=r.seconds)).isoformat(
        timespec="seconds"
    )
    if r.status == "deferred":
        js["last_deferred"] = stamp
        js["last_skip_reason"] = "; ".join(r.deferred)
        js["last_skip_at"] = stamp  # the reason's own time (last_deferred: due logic)
    else:
        js["last_attempt"] = stamp
        js["last_exit"] = next((s["exit"] for s in r.steps if s["exit"]), 0)
        if r.status in ("ok", "review", "incomplete"):
            # incomplete: the steps passed; the due logic stays as before
            # (no re-run loop), health reports the broken output
            js["last_success"] = stamp
        js["contract"] = r.contract
        if r.status == "failed":  # counted per day: due_reason retries a few
            day = began.date().isoformat()
            rec = js.get("failures") or {}
            count = int(rec.get("count", 0)) if rec.get("day") == day else 0
            js["failures"] = {"day": day, "count": count + 1}
            js["same_failure"] = same_failure(js.get("same_failure"), day, r.steps)
        else:
            js.pop("same_failure", None)
        js["gaps"] = r.gaps
    save_state(paths, state)


def _maybe_notify(job: Job, r: RunReport, env: Env) -> None:
    if job.notify == "never":
        return
    if job.notify == "always" or r.status in ("failed", "review") or r.gaps:
        env.notify(f"workgraph job {job.name}: {r.status}", r.summary())


# ---- dispatcher -------------------------------------------------------------------
@contextmanager
def _flock(path: Path, wait: bool = False) -> Generator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextmanager
def machine_lock(paths: HubPaths, *, wait: bool = False) -> Generator[bool]:
    """The main lane's lock; ``wait``: block until it is free (always True)."""
    with _flock(state_dir(paths) / ".lock", wait=wait) as got:
        yield got


@contextmanager
def lane_lock(paths: HubPaths, lane: str) -> Generator[bool]:
    """A named lane's own lock (``Job.lane``); the main lane ("") is held by
    ``machine_lock`` already, so this is a no-op there."""
    if not lane:
        yield True
        return
    with _flock(state_dir(paths) / f".lock-{lane}") as got:
        yield got


@contextmanager
def state_lock(paths: HubPaths) -> Generator[None]:
    """Held for each read-modify-write of state.json: with lanes two
    dispatchers write it, and one must not undo the other's update."""
    with _flock(state_dir(paths) / ".state.lock", wait=True):
        yield


def detect_events(paths: HubPaths, env: Env) -> set[str]:
    with state_lock(paths):
        return _detect_events_locked(paths, env)


def _detect_events_locked(paths: HubPaths, env: Env) -> set[str]:
    state = load_state(paths)
    tick = state.get("tick", {})
    now = env.now()
    events: set[str] = set()
    boot, net = env.boot_time(), env.net_fingerprint()
    if not tick or (boot and tick.get("boot") != boot):
        events.add("login")
    last = tick.get("last")
    if last:
        gap = now - dt.datetime.fromisoformat(last)
        if gap > dt.timedelta(minutes=WAKE_GAP_MINUTES):
            events.add("wake")
    if tick and net != tick.get("net"):
        events.add("network-change")
    state["tick"] = {
        "last": now.isoformat(timespec="seconds"),
        "boot": boot,
        "net": net,
    }
    save_state(paths, state)
    return events


def _quiet(paths: HubPaths, now: dt.datetime) -> bool:
    from workgraph.agents.hub.study_config import quiet_now

    return quiet_now(paths, now)


def _models_open(paths: HubPaths, now: dt.datetime) -> bool:
    """Inside the model hours on an office day. A WFH day is closed too: a
    model job started then had every model call refused yet used up its slot,
    so it never caught up on the next office day (ADR-0089). A holiday too."""
    from workgraph.agents.hub import model_hours as hours

    if hours.day_off(paths, now.date()):
        return False
    return hours.load_safe(paths).open_at(now)


def _watch_seen(paths: HubPaths, job: Job) -> str:
    sig = watch_signature(job.watch, paths.home)
    with state_lock(paths):
        state = load_state(paths)
        state["jobs"].setdefault(job.name, {})["watch_sig"] = sig
        save_state(paths, state)
    return sig


def _watch_changed(paths: HubPaths, job: Job) -> bool:
    """A ``watch`` path changed since the job last ran. The first look only
    records what is there: adding a watch does not start a run by itself."""
    old = load_state(paths)["jobs"].get(job.name, {}).get("watch_sig")
    if not old:
        _watch_seen(paths, job)
        return False
    return bool(watch_signature(job.watch, paths.home) != old)


def _run_order(item: tuple[str, Job]) -> tuple[int, str]:
    name, job = item
    return sum(s.timeout_s for s in job.steps), name


def dispatch(
    paths: HubPaths, *, env: Env | None = None, only: str | None = None
) -> dict[str, Any]:
    """One tick: run each due main-lane job, one at a time. Never raises for
    a job.

    Jobs of a named lane (``Job.lane``) are handed to that lane's own runner
    (``run_lane``, started in the background with this tick's events), so a
    long main-lane job cannot hold them back: launchd starts no tick while
    one runs. ``only``: that job alone, here, whatever its lane."""
    env = env or Env()
    with machine_lock(paths) as got:
        if not got:
            return {"status": "busy", "events": [], "runs": []}
        note_holder(paths, "a dispatcher tick")
        events = detect_events(paths, env)
        jobs = load_jobs(paths)
        if only:
            return {
                "status": "ok",
                "events": sorted(events),
                "runs": _run_due(paths, env, jobs, events, only),
            }
        lanes = sorted({j.lane for j in jobs.values() if j.lane and j.enabled})
        started = [lane for lane in lanes if env.start_lane(paths, lane, events)]
        main = {n: j for n, j in jobs.items() if not j.lane}
        out: dict[str, Any] = {
            "status": "ok",
            "events": sorted(events),
            "runs": _run_due(paths, env, main, events, None),
        }
        if started:
            out["lanes"] = started
        return out


LANE_POLL_S = 60.0  # a lane checks its jobs this often while no tick comes
LANE_MAX_S = 6 * 3600  # then hands over to a fresh runner (new code, config)


def run_lane(
    paths: HubPaths, lane: str, events: set[str], *, env: Env | None = None
) -> dict[str, Any]:
    """Run the due jobs of ``lane`` under its own lock. While a main-lane
    job holds the machine (no dispatcher tick comes then), check again every
    ``LANE_POLL_S``; return once the machine is free, the next tick starts
    a runner again. ``events``: the starting tick's, used on the first pass
    only."""
    env = env or Env()
    with lane_lock(paths, lane) as got:
        if not got:  # a runner of this lane is still going
            return {"status": "busy", "lane": lane, "runs": []}
        runs: list[dict[str, Any]] = []
        began = time.monotonic()
        while True:
            jobs = {n: j for n, j in load_jobs(paths).items() if j.lane == lane}
            runs += _run_due(paths, env, jobs, events, None, lanes_held=True)
            events = set()
            if not _machine_busy(paths) or time.monotonic() - began > LANE_MAX_S:
                break
            env.sleep(LANE_POLL_S)
        return {"status": "ok", "lane": lane, "runs": runs}


def _machine_busy(paths: HubPaths) -> bool:
    """Is a dispatcher tick running? (Takes the lock for an instant.)"""
    with machine_lock(paths) as got:
        return not got


def _start_lane(paths: HubPaths, lane: str, events: set[str]) -> bool:
    """Start ``schedule lane LANE`` detached (own session, so neither the
    tick's end nor launchd stops it). False when it cannot start."""
    from workgraph.daemon import resolve_workgraph_executable

    argv = [*resolve_workgraph_executable(), "agents", "schedule", "lane", lane]
    if events:
        argv += ["--events", ",".join(sorted(events))]
    out = log_dir(paths) / f"lane-{lane}.log"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with out.open("a", encoding="utf-8") as fh:
            subprocess.Popen(  # our own executable, fixed argv
                argv,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                env=_env(Path.home()),
                start_new_session=True,
            )
    except OSError:
        return False
    return True


def _run_due(
    paths: HubPaths,
    env: Env,
    jobs: dict[str, Job],
    events: set[str],
    only: str | None,
    lanes_held: bool = False,
) -> list[dict[str, Any]]:
    """Run each due job of ``jobs``; ``lanes_held``: the caller holds the
    lane's lock already (``run_lane``)."""
    quiet = (
        _quiet(paths, env.now()) if any(j.quiet_hours for j in jobs.values()) else False
    )
    models_open = (
        _models_open(paths, env.now()) if any(j.models for j in jobs.values()) else True
    )
    runs: list[dict[str, Any]] = []
    # shortest time limit first: jobs run one at a time, so a long queue
    # (office-queue, up to hours) must not hold back a short daily job
    # due in the same tick (the study pack waited 2h41m on 2026-12-10)
    for name, job in sorted(jobs.items(), key=_run_order):
        if only and name != only:
            continue
        changed = _watch_changed(paths, job) if job.watch else False
        js = load_state(paths)["jobs"].get(name, {})
        now = env.now()
        why = due_reason(job, js, now, events, quiet, models_open, changed)
        if not why and job.models and not models_open:
            # due but for the closed model hours: say so in the history
            held = due_reason(job, js, now, events, quiet, True, changed)
            if held:
                from workgraph.agents.schedule import closed_hours

                closed_hours.note(paths, job, held, now)
            continue
        if not why:
            continue
        with lane_lock(paths, "" if lanes_held else job.lane) as free:
            if not free:  # another tick runs this lane now
                continue
            if not lanes_held:  # the caller (dispatch) holds machine_lock
                note_holder(paths, f"job {name}")
            try:
                report = run_job(paths, job, env=env, reason=why)
                if job.watch and report.status != "deferred":
                    _watch_seen(paths, job)  # after the run: its own writes too
                runs.append(report.to_json())
            except Exception as exc:  # one broken job must not stop the others
                _report.exception("schedule", "_run_due", exc)
                runs.append(
                    {
                        "job": name,
                        "status": "failed",
                        "reason": why,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    return runs


# ---- views for review / session -----------------------------------------------------
def problem_lines(paths: HubPaths) -> list[str]:
    """Jobs whose last run failed or found gaps (for the hub review)."""
    try:
        state = load_state(paths)
        jobs = load_jobs(paths)
    except (OSError, ValueError):
        return []
    out = []
    for name in sorted(jobs):
        js = state["jobs"].get(name, {})
        if failing(jobs[name], js):
            out.append(
                f"job {name} failed at {js.get('last_start')} "
                f"(exit {js.get('last_exit')}) "
                f"-> `workgraph agents schedule status {name}`"
            )
        for g in js.get("gaps", []) or []:
            out.append(f"job {name}: {g}")
    return out


def failed_count(paths: HubPaths) -> int:
    try:
        state = load_state(paths)
        jobs = load_jobs(paths)
    except (OSError, ValueError):
        return 0
    return sum(1 for n in jobs if failing(jobs[n], state["jobs"].get(n, {})))

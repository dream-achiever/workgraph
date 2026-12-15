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
import signal
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents import procgroup
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import conditions, remedies
from workgraph.agents.schedule import deadline as step_deadline
from workgraph.agents.schedule.model import (
    HUMAN_REVIEW_EXIT,
    Job,
    due_reason,
    load_jobs,
    load_state,
    save_state,
    state_dir,
    watch_signature,
)

TAIL_CHARS = 4000
REPORT_TAIL_LINES = 12  # of a failed step's output, in the job's report file
WAKE_GAP_MINUTES = 20
ENSURE_POLL_S = 30
HISTORY_KEEP_BYTES = 512_000
VPN_ASK_MINUTES = 60  # at most one "turn on VPN" banner per hour


# ---- environment (injectable) -----------------------------------------------------
@dataclass
class StepResult:
    argv: list[str]
    exit: int
    seconds: float
    tail: str = ""
    timed_out: bool = False


StepRunner = Callable[..., StepResult]  # (argv, timeout_s, log, cwd="")


def _resolve(argv: list[str]) -> list[str]:
    out = [os.path.expanduser(a) if a.startswith("~") else a for a in argv]
    if out and out[0] == "workgraph":
        from workgraph.daemon import resolve_workgraph_executable

        return [*resolve_workgraph_executable(), *out[1:]]
    return out


def _env(home: Path) -> dict[str, str]:
    from workgraph.agents.localmodels.hours import BACKGROUND_ENV
    from workgraph.daemon import tool_path_dirs

    env = dict(os.environ)
    env["PATH"] = ":".join(tool_path_dirs(home))
    # model work in a job obeys the model hours; `schedule run NAME` (typed by
    # the developer) sets it to "0" first and is never held back
    env[BACKGROUND_ENV] = os.environ.get(BACKGROUND_ENV) or "1"
    # output reaches the log line by line: a step stopped at its time limit
    # still shows where it was (block-buffered output died with it, 2026-12-14)
    env["PYTHONUNBUFFERED"] = "1"
    return env


def run_step(argv: list[str], timeout_s: int, log: Path, cwd: str = "") -> StepResult:
    """Run one step, append its output to ``log``, keep the tail for matching."""
    start = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    real = _resolve(argv)
    try:
        # its own process group: the time limit stops the step and every
        # command it started (an office-queue rebuild), not only the step
        env = _env(Path.home())
        # the step can see when it will be stopped (schedule.deadline)
        env[step_deadline.DEADLINE_ENV] = step_deadline.stamp(timeout_s)
        # the step's feature log lines nest under its job (ADR-0098); the
        # log file is named after the job (log_file)
        from workgraph import featurelog

        env[featurelog.FEATURE_ENV] = env[featurelog.JOB_ENV] = log.stem
        env.pop(featurelog.RUN_ENV, None)
        # a workgraph step prints its stack before it is stopped (support.
        # dump_stack_on_signal); another program might take SIGUSR1 as "exit"
        dump = signal.SIGUSR1 if argv and argv[0] == "workgraph" else None
        done = procgroup.run(
            real,
            timeout_s,
            dump=dump,
            env=env,
            cwd=os.path.expanduser(cwd) if cwd else None,
        )
        rc, out, timed_out = done.returncode, done.stdout + done.stderr, done.timed_out
        if timed_out:
            out += f"\n[timed out after {timeout_s}s]"
            featurelog.write(  # the step's own spans never end: name it here
                {
                    "ev": "end",
                    "path": log.stem,
                    "job": log.stem,
                    "outcome": "timeout",
                    "kind": "timeout",
                    "msg": f"stopped at its time limit ({timeout_s}s): "
                    + " ".join(argv)[:120],
                    "fp": featurelog.fingerprint(log.stem, "timeout", ""),
                }
            )
    except OSError as exc:
        rc, out, timed_out = 127, f"cannot start {real[0]}: {exc}", False
    with log.open("a", encoding="utf-8") as fh:
        stamp = dt.datetime.now().isoformat(timespec="seconds")
        fh.write(f"\n=== {stamp} $ {' '.join(argv)}\n")
        fh.write(out)
        fh.write(f"\n=== exit {rc}\n")
    return StepResult(
        argv, rc, round(time.monotonic() - start, 2), out[-TAIL_CHARS:], timed_out
    )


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
    from workgraph.agents.brief.macos import notify

    return notify(title, message)


def _advise(paths: HubPaths, job: Job, tail: str) -> str:
    from workgraph.agents.localmodels import delegate

    result = delegate.run(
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


# ---- report -----------------------------------------------------------------------
@dataclass
class RunReport:
    job: str
    status: str  # ok | failed | deferred | review | skipped
    started: str
    reason: str = ""  # why it ran
    deferred: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    remedy: dict[str, Any] | None = None
    repair: str = ""
    advice: str = ""
    gaps: list[str] = field(default_factory=list)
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
    for g in r.gaps:
        out.append(f"- gap: {g}")
    if r.todo:
        out.append(f"- human review: todo {r.todo}")
    return "\n".join(out) + "\n"


def _record(paths: HubPaths, r: RunReport) -> None:
    path = report_file(paths, r.job)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report(r), encoding="utf-8")
    hist = history_file(paths)
    if hist.is_file() and hist.stat().st_size > HISTORY_KEEP_BYTES:
        lines = hist.read_text(encoding="utf-8").splitlines()
        hist.write_text("\n".join(lines[len(lines) // 2 :]) + "\n", encoding="utf-8")
    with hist.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(r.to_json(), sort_keys=True) + "\n")


# ---- one run ------------------------------------------------------------------------
def gaps(job: Job) -> list[str]:
    out = []
    for pattern in job.expects:
        expanded = os.path.expanduser(pattern)
        if not glob.glob(expanded):
            out.append(f"expected input missing: {pattern}")
    return out


def _models_on_battery(paths: HubPaths) -> bool:
    """``models.json`` ``"battery": "normal"``: the developer lets local models
    run at full size on battery (ADR-0061), so a model job need not wait for
    mains power. The default (``small``) and ``off`` keep waiting."""
    from workgraph.agents.localmodels.policy import load_settings

    try:
        return load_settings(paths, ram_bytes=0).battery == "normal"
    except (OSError, ValueError):
        return False


def requires_for(paths: HubPaths, job: Job) -> list[str]:
    """``job.requires`` with ``ac-power`` relaxed to ``not-low-power`` for a
    model job when local models may run on battery (Low Power Mode still
    holds the job back)."""
    if not (job.models and "ac-power" in job.requires and _models_on_battery(paths)):
        return list(job.requires)
    out = [r for r in job.requires if r != "ac-power"]
    return out if "not-low-power" in out else [*out, "not-low-power"]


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
    if not force and job.requires:
        blockers = _wait_for(job, env, requires_for(paths, job))
        if blockers:
            report.status, report.deferred = "deferred", blockers
    if report.status != "deferred":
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
            report.steps.append(asdict(res) | ({} if failed else {"tail": ""}))
            if res.exit == HUMAN_REVIEW_EXIT:
                report.status = "review"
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
        report.gaps = gaps(job)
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
            report.advice = f"(no advice: {type(exc).__name__})"


def _update_state(paths: HubPaths, job: Job, r: RunReport, began: dt.datetime) -> None:
    state = load_state(paths)
    js = state["jobs"].setdefault(job.name, {})
    stamp = began.isoformat(timespec="seconds")
    js["last_status"] = r.status
    js["last_start"] = stamp
    if r.status == "deferred":
        js["last_deferred"] = stamp
        js["last_skip_reason"] = "; ".join(r.deferred)
    else:
        js["last_attempt"] = stamp
        js["last_exit"] = next((s["exit"] for s in r.steps if s["exit"]), 0)
        if r.status in ("ok", "review"):
            js["last_success"] = stamp
        if r.status == "failed":  # counted per day: due_reason retries a few
            day = began.date().isoformat()
            rec = js.get("failures") or {}
            count = int(rec.get("count", 0)) if rec.get("day") == day else 0
            js["failures"] = {"day": day, "count": count + 1}
        js["gaps"] = r.gaps
    save_state(paths, state)


def _maybe_notify(job: Job, r: RunReport, env: Env) -> None:
    if job.notify == "never":
        return
    if job.notify == "always" or r.status in ("failed", "review") or r.gaps:
        env.notify(f"workgraph job {job.name}: {r.status}", r.summary())


# ---- dispatcher -------------------------------------------------------------------
@contextmanager
def machine_lock(paths: HubPaths) -> Generator[bool]:
    path = state_dir(paths) / ".lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def detect_events(paths: HubPaths, env: Env) -> set[str]:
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
    from workgraph.agents.study.config import quiet_now

    return quiet_now(paths, now)


def _models_open(paths: HubPaths, now: dt.datetime) -> bool:
    """Inside the model hours on an office day. A WFH day is closed too: a
    model job started then had every model call refused yet used up its slot,
    so it never caught up on the next office day (ADR-0089). A holiday too."""
    from workgraph.agents.localmodels import hours

    if hours.day_off(paths, now.date()):
        return False
    return hours.load_safe(paths).open_at(now)


def _watch_seen(paths: HubPaths, job: Job) -> str:
    sig = watch_signature(job.watch, paths.home)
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
    """One tick: run each due job, one at a time. Never raises for a job."""
    env = env or Env()
    with machine_lock(paths) as got:
        if not got:
            return {"status": "busy", "events": [], "runs": []}
        events = detect_events(paths, env)
        jobs = load_jobs(paths)
        quiet = (
            _quiet(paths, env.now())
            if any(j.quiet_hours for j in jobs.values())
            else False
        )
        models_open = (
            _models_open(paths, env.now())
            if any(j.models for j in jobs.values())
            else True
        )
        runs = []
        # shortest time limit first: jobs run one at a time, so a long queue
        # (office-queue, up to hours) must not hold back a short daily job
        # due in the same tick (the study pack waited 2h41m on 2026-12-10)
        for name, job in sorted(jobs.items(), key=_run_order):
            if only and name != only:
                continue
            changed = _watch_changed(paths, job) if job.watch else False
            why = due_reason(
                job,
                load_state(paths)["jobs"].get(name, {}),
                env.now(),
                events,
                quiet,
                models_open,
                changed,
            )
            if not why:
                continue
            try:
                report = run_job(paths, job, env=env, reason=why)
                if job.watch and report.status != "deferred":
                    _watch_seen(paths, job)  # after the run: its own writes too
                runs.append(report.to_json())
            except Exception as exc:  # one broken job must not stop the others
                runs.append(
                    {
                        "job": name,
                        "status": "failed",
                        "reason": why,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        return {"status": "ok", "events": sorted(events), "runs": runs}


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
        if js.get("last_status") == "failed":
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
    return sum(
        1 for n in jobs if state["jobs"].get(n, {}).get("last_status") == "failed"
    )

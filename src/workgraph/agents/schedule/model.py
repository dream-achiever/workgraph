# SPDX-License-Identifier: Apache-2.0
"""Jobs as data (``~/.agents/schedule.json``), their state, and due logic."""

from __future__ import annotations

import datetime as dt
import glob
import hashlib
import json
import os
import re
import shlex
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.state import read_json

EVENTS = ("network-change", "wake", "login")
NOTIFY = ("failure", "always", "never")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_TIMEOUT_S = 900
DEFAULT_RETRY_MINUTES = 15
# a daily job (``at`` slots) whose run failed is tried again this many more
# times the same day, ``retry_minutes`` apart: one transient failure (a
# network blip, a reinstall at that moment) no longer costs the whole day
FAILED_RETRIES_PER_DAY = 2
HUMAN_REVIEW_EXIT = 3
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")
_TIME_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_REQ_RE = re.compile(
    r"(network|ac-power|not-low-power|memory(:\d+(\.\d+)?)?|idle-minutes:\d+|"
    r"host:[^\s:]+(:\d+)?|"
    r"route:[0-9.]+/\d+|command:.+)"
)


@dataclass
class Step:
    argv: list[str]
    timeout_s: int = DEFAULT_TIMEOUT_S
    cwd: str = ""  # working directory; empty = the dispatcher's

    @classmethod
    def parse(cls, raw: Any) -> Step:
        if isinstance(raw, str):
            return cls(shlex.split(raw))
        if isinstance(raw, list):
            return cls([str(a) for a in raw])
        argv = raw.get("argv") or shlex.split(str(raw.get("run", "")))
        return cls(
            [str(a) for a in argv],
            int(raw.get("timeout_s", DEFAULT_TIMEOUT_S)),
            str(raw.get("cwd") or ""),
        )

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        if not self.cwd:
            data.pop("cwd")
        return data


@dataclass
class Job:
    name: str
    steps: list[Step]
    at: list[str] = field(default_factory=list)  # "HH:MM" local times
    every_minutes: int = 0  # interval, also the fallback for event triggers
    on: list[str] = field(default_factory=list)  # network-change | wake | login
    # files, folders or globs (``~`` allowed): a change runs the job at the
    # next tick, like launchd's WatchPaths (a folder: an entry added/removed)
    watch: list[str] = field(default_factory=list)
    days: list[str] = field(default_factory=list)  # empty = every day
    requires: list[str] = field(default_factory=list)
    ensure: list[str] = field(default_factory=list)  # argv
    ensure_wait_minutes: int = 0
    retry_minutes: int = DEFAULT_RETRY_MINUTES  # after a deferred run
    once_per_day_after_success: bool = False
    # in the developer's quiet hours (study config ``quiet``) only its ``at``
    # times (and their retries) start it: no wake/login/network or interval run
    quiet_hours: bool = False
    # runs local models: starts only inside the model hours (ADR-0087); a
    # time missed outside them runs when the hours next open
    models: bool = False
    expects: list[str] = field(default_factory=list)  # paths/globs that must exist
    # declared outputs: a path/glob that must exist after a successful run, or
    # a contract {path, fresh_within, min_bytes, json, check} (contract.py)
    writes: list[str | dict[str, Any]] = field(default_factory=list)
    notify: str = "failure"
    advise: bool = False  # ask a local model for a note on unknown failures
    enabled: bool = True
    builtin: str = ""
    origin: str = ""  # e.g. "launchd:com.example.job" when adopted (ADR-0076)
    # "" = the main lane: one job at a time, as always. A named lane has its
    # own lock: its jobs run while a main-lane job holds the machine (a 50-min
    # model job held the site index to 12 runs a day, 2026-12-15), and never
    # two of the same lane at once. For network-only jobs, never model jobs.
    lane: str = ""

    def validate(self) -> None:
        if not _NAME_RE.fullmatch(self.name):
            raise ValueError(
                f"job name {self.name!r}: use lower case letters, digits, '.', '_', '-'"
            )
        if self.lane and not _NAME_RE.fullmatch(self.lane):
            raise ValueError(
                f"job {self.name}: lane {self.lane!r}: use lower case letters, "
                "digits, '.', '_', '-'"
            )
        if self.lane and self.models:
            raise ValueError(
                f"job {self.name}: a model job runs in the main lane (no lane)"
            )
        if not self.steps or any(not s.argv for s in self.steps):
            raise ValueError(f"job {self.name}: needs at least one step with a command")
        for t in self.at:
            if not _TIME_RE.fullmatch(t):
                raise ValueError(f"job {self.name}: time {t!r} is not HH:MM")
        for e in self.on:
            if e not in EVENTS:
                raise ValueError(
                    f"job {self.name}: event {e!r}; use {', '.join(EVENTS)}"
                )
        for d in self.days:
            if d not in DAYS:
                raise ValueError(f"job {self.name}: day {d!r}; use {', '.join(DAYS)}")
        for r in self.requires:
            if not _REQ_RE.fullmatch(r):
                raise ValueError(f"job {self.name}: unknown precondition {r!r}")
        if self.notify not in NOTIFY:
            raise ValueError(
                f"job {self.name}: notify must be one of {', '.join(NOTIFY)}"
            )
        if self.every_minutes < 0 or self.ensure_wait_minutes < 0:
            raise ValueError(f"job {self.name}: minutes must not be negative")
        from workgraph.agents.schedule.contract import parse_all

        try:
            parse_all(self.writes)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"job {self.name}: {exc}") from None
        if not (self.at or self.every_minutes or self.on or self.watch):
            raise ValueError(
                f"job {self.name}: give --at, --every, --on or --watch "
                "(when should it run?)"
            )

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["steps"] = [s.to_json() for s in self.steps]
        return {
            k: v
            for k, v in data.items()
            if v not in ([], "", 0, False) or k in ("name", "steps", "enabled")
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Job:
        known = {f for f in cls.__dataclass_fields__ if f != "steps"}
        kwargs = {k: v for k, v in data.items() if k in known}
        job = cls(steps=[Step.parse(s) for s in data.get("steps", [])], **kwargs)
        return job


# ---- built-in jobs ------------------------------------------------------------------
def builtin_job(kind: str) -> Job:
    """Jobs workgraph itself offers; ``workgraph`` is resolved at run time."""
    if kind == "brief":
        # brief decides its own slots and waits for the user; check every 30 min.
        return Job(
            name="brief",
            steps=[Step(["workgraph", "agents", "brief", "run", "--scheduled"], 1800)],
            every_minutes=30,
            on=["wake", "login"],
            notify="never",  # the brief sends its own notification
            writes=["~/.agents/pending/brief.md"],
            builtin="brief",
        )
    if kind == "learn":
        return Job(
            name="learn",
            steps=[Step(["workgraph", "agents", "learn", "scan"], 300)],
            at=["09:00"],
            on=["login"],
            once_per_day_after_success=True,
            writes=["~/.agents/pending/learn.md"],
            builtin="learn",
        )
    if kind == "health":
        # no models: every hour, around the clock, while online (fix, then
        # verify: earlier fixes re-checked, issues closed or reopened), plus
        # the old 21:45 slot after the evening study run and at login
        return Job(
            name="health",
            steps=[Step(["workgraph", "agents", "health", "run", "--scheduled"], 600)],
            at=["21:45"],
            every_minutes=60,
            on=["login"],
            requires=["network"],
            notify="never",  # health notifies once per "needs you" item itself
            writes=["~/.agents/pending/health.md"],
            builtin="health",
        )
    if kind == "health-watch":
        # no models (the rule fixes only ask one in model hours): every hour
        return Job(
            name="health-watch",
            steps=[
                Step(["workgraph", "agents", "health", "watch", "--scheduled"], 600)
            ],
            every_minutes=60,
            on=["wake", "login"],
            notify="never",  # the watch sends at most one banner per period
            writes=["~/.agents/pending/health-periods.md"],
            builtin="health-watch",
        )
    raise ValueError(
        f"no built-in job {kind!r}; use brief, learn, health or health-watch"
    )


BUILTINS = ("brief", "learn", "health", "health-watch")


# ---- files --------------------------------------------------------------------------
def schedule_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "schedule.json"


def state_dir(paths: HubPaths) -> Path:
    return paths.agents_dir / "schedule"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    # broken: set aside as <name>.corrupt-<time>, reported, default (ADR-0102)
    return read_json(path, default=default)


def load_jobs(paths: HubPaths) -> dict[str, Job]:
    data = _read_json(schedule_file(paths), {"jobs": {}})
    jobs: dict[str, Job] = {}
    for name, raw in (data.get("jobs") or {}).items():
        job = Job.from_json({**raw, "name": name})
        jobs[name] = job
    return jobs


def save_jobs(paths: HubPaths, jobs: dict[str, Job]) -> None:
    out = {}
    for name, job in sorted(jobs.items()):
        data = job.to_json()
        data.pop("name", None)
        out[name] = data
    _write_json(schedule_file(paths), {"version": 1, "jobs": out})


def state_file(paths: HubPaths) -> Path:
    return state_dir(paths) / "state.json"


def load_state(paths: HubPaths) -> dict[str, Any]:
    data: dict[str, Any] = _read_json(state_file(paths), {})
    data.setdefault("jobs", {})
    return data


def save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    _write_json(state_file(paths), state)


def failing(job: Job, jstate: dict[str, Any]) -> bool:
    """A failed job to fix: its last run failed and it is still on. A job you
    turned off keeps its last run's result, but that old failure is no failed
    job and no top defect (it led the inbox for 6 days, 2026-12-25)."""
    return job.enabled and jstate.get("last_status") == "failed"


# ---- due logic ----------------------------------------------------------------------
def _parse(stamp: str | None) -> dt.datetime | None:
    if not stamp:
        return None
    try:
        return dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None


def _slot(job: Job, now: dt.datetime, last_attempt: dt.datetime | None) -> str:
    for t in sorted(job.at, reverse=True):
        hh, mm = (int(x) for x in t.split(":"))
        slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot <= now and (last_attempt is None or last_attempt < slot):
            return f"slot {t}"
    return ""


def _missed_slot(
    job: Job,
    now: dt.datetime,
    last_attempt: dt.datetime | None,
    last_success: dt.datetime | None,
) -> str:
    """A slot on an earlier day (up to a week back) that fell outside the
    model hours and has not run since: it runs now, once."""
    if last_attempt is None or not job.at:
        return ""
    for back in range(1, 8):
        day = now - dt.timedelta(days=back)
        if job.days and DAYS[day.weekday()] not in job.days:
            continue
        for t in sorted(job.at, reverse=True):
            hh, mm = (int(x) for x in t.split(":"))
            slot = day.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if last_attempt >= slot:
                return ""
            if (
                job.once_per_day_after_success
                and last_success
                and (last_success >= slot)
            ):
                return ""
            return f"slot {t} {DAYS[day.weekday()]} (caught up in model hours)"
    return ""


def _waits_for_network(jstate: dict[str, Any]) -> bool:
    """The last deferral was for the internet (``network`` or a ``host:``)."""
    reason = str(jstate.get("last_skip_reason") or "")
    return any(r.strip().startswith(("network", "host:")) for r in reason.split(";"))


def _failures_on(jstate: dict[str, Any], day: dt.date) -> int:
    """Failed runs of the job on ``day`` (``failures``: ``{"day", "count"}``)."""
    rec = jstate.get("failures") or {}
    return int(rec.get("count", 0)) if rec.get("day") == day.isoformat() else 0


def parked(job: Job, jstate: dict[str, Any], day: dt.date) -> bool:
    """The job failed the same way on every try of its budget today
    (``same_failure``: ``{"day", "sig", "count"}``): another login or wake
    gives the same failure, so it waits for its next slot. Never an interval
    job: its own interval decides (the site index, an alert check)."""
    rec = jstate.get("same_failure") or {}
    return (
        not job.every_minutes
        and jstate.get("last_status") == "failed"
        and rec.get("day") == day.isoformat()
        and int(rec.get("count", 0)) > FAILED_RETRIES_PER_DAY
    )


def watch_signature(patterns: list[str], home: Path | None = None) -> str:
    """A short hash of what ``patterns`` name now: each file's time and size,
    each folder's own time (an entry added or removed), a missing path as
    missing. Equal hashes: nothing watched changed."""
    rows = []
    for pat in patterns:
        expanded = (
            str(home / pat[2:]) if home is not None and pat.startswith("~/") else pat
        )
        expanded = os.path.expanduser(expanded)
        hits = sorted(glob.glob(expanded)) if glob.has_magic(expanded) else [expanded]
        if not hits:
            rows.append(f"{pat}\tmissing")
        for h in hits:
            try:
                st = os.stat(h)
            except OSError:
                rows.append(f"{h}\tmissing")
                continue
            rows.append(f"{h}\t{st.st_mtime_ns}\t{st.st_size}")
    return hashlib.sha1("\n".join(rows).encode()).hexdigest()[:16]


def due_reason(
    job: Job,
    jstate: dict[str, Any],
    now: dt.datetime,
    events: set[str],
    quiet: bool = False,
    models_open: bool = True,
    changed: bool = False,
) -> str:
    """Why ``job`` should run now (``""`` when it should not).

    ``jstate`` keys: ``last_attempt`` (a run that was not deferred),
    ``last_success``, ``last_deferred``. A deferred run does not use up its
    slot: the job stays due and is retried every ``retry_minutes``.
    ``changed``: a ``watch`` path changed since the job's last run.
    """
    if not job.enabled:
        return ""
    if job.models and not models_open:
        return ""  # waits for the model hours; a missed slot catches up below
    if job.days and DAYS[now.weekday()] not in job.days:
        return ""
    last_success = _parse(jstate.get("last_success"))
    if (
        job.once_per_day_after_success
        and last_success
        and last_success.date() == now.date()
    ):
        return ""
    last_deferred = _parse(jstate.get("last_deferred"))
    last_attempt = _parse(jstate.get("last_attempt"))
    retry = dt.timedelta(minutes=max(job.retry_minutes, 1))
    if last_deferred and (last_attempt is None or last_deferred > last_attempt):
        if "network-change" in events and _waits_for_network(jstate):
            return "retry: network back"  # do not wait out retry_minutes
        if now - last_deferred < retry:
            return ""
        return "retry after deferral"
    if (
        job.at
        and jstate.get("last_status") == "failed"
        and last_attempt
        and last_attempt.date() == now.date()
        and _failures_on(jstate, now.date()) <= FAILED_RETRIES_PER_DAY
        and now - last_attempt >= retry
    ):
        return "retry after failure"
    if quiet and job.quiet_hours:  # a deferred slot above still retries
        return _slot(job, now, last_attempt)
    hit = sorted(set(job.on) & events)
    if hit and parked(job, jstate, now.date()):
        hit = [e for e in hit if e == "network-change"]  # may be the cure
    if hit:
        return "event " + ",".join(hit)
    if changed and job.watch:
        return "files changed"
    slot = _slot(job, now, last_attempt)
    if not slot and job.models:
        slot = _missed_slot(job, now, last_attempt, last_success)
    if slot:
        return slot
    if job.every_minutes:
        if last_attempt is None:
            return "first run"
        if now - last_attempt >= dt.timedelta(minutes=job.every_minutes):
            return f"every {job.every_minutes} min"
    return ""

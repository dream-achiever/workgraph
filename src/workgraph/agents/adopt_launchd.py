# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents adopt --launchd``: personal LaunchAgents become schedule jobs.

A hand-written LaunchAgent is a personal automation that workgraph cannot see:
no preconditions, no retries, no remedies, no shared log or status. This module
reads such a plist, converts it to an ``agents schedule`` job (ADR-0076), and on
``--yes`` unloads it and keeps the plist under
``~/.agents/schedule/adopted-launchagents/`` so ``--undo`` can put it back.

Only what converts faithfully is adopted; anything else is refused with the
reason (a blocker), never approximated silently. Vendor app agents, services
(``KeepAlive``) and workgraph's own agents are listed but never touched.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import plistlib
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.schedule import model
from workgraph.agents.schedule.model import DAYS, Job, Step

LaunchCtl = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

STATES = ("adoptable", "blocked", "adopted", "workgraph", "app", "service")
# Paths whose change means "the network changed": same trigger as --on network-change.
NETWORK_WATCH = (
    "/var/run/resolv.conf",
    "/etc/resolv.conf",
    "/Library/Preferences/SystemConfiguration",
)
# Keys converted below; anything else in a plist blocks adoption.
HANDLED = {
    "Label",
    "Program",
    "ProgramArguments",
    "StartCalendarInterval",
    "StartInterval",
    "EnvironmentVariables",
    "WorkingDirectory",
    "WatchPaths",
    "RunAtLoad",
    "Disabled",
}
DROPPED = {  # harmless launchd tuning the dispatcher replaces
    "StandardOutPath": "output goes to `workgraph agents schedule logs NAME`",
    "StandardErrorPath": "output goes to `workgraph agents schedule logs NAME`",
    "Nice": "priority hints are not kept",
    "LowPriorityIO": "priority hints are not kept",
    "ProcessType": "priority hints are not kept",
    "ThrottleInterval": "the dispatcher has its own retry spacing",
}
ADOPTED_TIMEOUT_S = 3600  # launchd has no step timeout; keep long jobs alive
_VENDOR_KEYS = {"AssociatedBundleIdentifiers", "MachServices", "Sockets"}


@dataclass
class Agent:
    label: str
    path: Path
    state: str
    job: Job | None = None
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "path": str(self.path),
            "state": self.state,
            "job": self.job.to_json() if self.job else None,
            "blockers": self.blockers,
            "notes": self.notes,
        }


# ---- paths --------------------------------------------------------------------------
def agents_dir(paths: HubPaths) -> Path:
    return paths.home / "Library" / "LaunchAgents"


def kept_dir(paths: HubPaths) -> Path:
    return model.state_dir(paths) / "adopted-launchagents"


def _launchctl(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *argv], capture_output=True, text=True, check=False, timeout=30
    )


def _domain() -> str:
    return f"gui/{os.getuid()}"


# ---- conversion ---------------------------------------------------------------------
def job_name(label: str) -> str:
    parts = label.lower().split(".")
    if len(parts) > 1 and parts[0] in ("com", "org", "net", "io", "local"):
        parts = parts[1:]
    name = re.sub(r"[^a-z0-9._-]+", "-", ".".join(parts)).strip(".-_")
    return name[:48] or "launchagent"


def _day(weekday: int) -> str:
    return DAYS[(int(weekday) - 1) % 7]  # launchd: 0 and 7 = Sunday, 1 = Monday


def convert_calendar(raw: Any, a: Agent, job: Job) -> None:
    entries = raw if isinstance(raw, list) else [raw]
    for e in entries:
        extra = set(e) - {"Minute", "Hour", "Weekday"}
        if extra:
            a.blockers.append(
                f"calendar key {', '.join(sorted(extra))} is not supported"
            )
            return
    hourly = [e for e in entries if "Hour" not in e]
    if hourly:
        if len(hourly) != len(entries) or any("Weekday" in e for e in hourly):
            a.blockers.append("mixes hourly and daily calendar entries")
            return
        minutes = sorted({int(e.get("Minute", 0)) for e in hourly})
        job.every_minutes = max(60 // len(minutes), 5)
        a.notes.append(
            f"ran at minute {','.join(map(str, minutes))} of every hour; "
            f"now every {job.every_minutes} min (the minute offset is not kept)"
        )
        return
    pairs: set[tuple[str, str]] = set()
    for e in entries:
        t = f"{int(e['Hour']):02d}:{int(e.get('Minute', 0)):02d}"
        days = [_day(e["Weekday"])] if "Weekday" in e else list(DAYS)
        pairs |= {(d, t) for d in days}
    times = sorted({t for _, t in pairs})
    days = [d for d in DAYS if any(p[0] == d for p in pairs)]
    if pairs != set(product(days, times)):
        a.blockers.append(
            "different times on different days; split it into one plist per time set"
        )
        return
    job.at = times
    job.days = [] if len(days) == 7 else days


def _env_prefix(env: dict[str, str], home: Path) -> list[str]:
    from workgraph.daemon import tool_path_dirs

    keep = {}
    for k, v in sorted(env.items()):
        if k == "HOME" and v == str(home):
            continue
        if k == "PATH" and set(v.split(":")) <= set(tool_path_dirs(home)):
            continue
        keep[k] = v
    return ["/usr/bin/env", *(f"{k}={v}" for k, v in keep.items())] if keep else []


def classify(paths: HubPaths, path: Path, data: dict[str, Any]) -> Agent:
    label = str(data.get("Label") or path.stem)
    a = Agent(label, path, "adoptable")
    argv = [str(x) for x in data.get("ProgramArguments") or []]
    if not argv and data.get("Program"):
        argv = [str(data["Program"])]
    if label.startswith("com.workgraph."):
        a.state = "workgraph"
        return a
    if _VENDOR_KEYS & set(data) or any(".app/" in x for x in argv[:1]):
        a.state = "app"
        return a
    if data.get("KeepAlive") or not (
        data.get("StartCalendarInterval")
        or data.get("StartInterval")
        or data.get("WatchPaths")
    ):
        a.state = "service"
        return a
    if not argv:
        a.blockers.append("no ProgramArguments")
    job = Job(
        name=job_name(label), steps=[], origin=f"launchd:{label}", notify="failure"
    )
    dropped: dict[str, list[str]] = {}
    for key in sorted(set(data) - HANDLED):
        if key in DROPPED:
            dropped.setdefault(DROPPED[key], []).append(key)
        else:
            a.blockers.append(f"launchd key {key} has no schedule equivalent")
    a.notes += [f"{', '.join(keys)}: {msg}" for msg, keys in dropped.items()]
    if "StartCalendarInterval" in data:
        convert_calendar(data["StartCalendarInterval"], a, job)
    if data.get("StartInterval"):
        secs = int(data["StartInterval"])
        job.every_minutes = max(math.ceil(secs / 60), 5)
        if secs < 300:
            a.notes.append(
                f"ran every {secs}s; the dispatcher ticks every 5 min, so now every 5"
            )
    watch = [str(w) for w in data.get("WatchPaths") or []]
    if watch:
        other = [w for w in watch if not w.startswith(NETWORK_WATCH)]
        job.watch = other
        if len(other) < len(watch):
            job.on.append("network-change")
        if other:
            a.notes.append(
                f"watches {len(other)} path(s): checked at each 5-min tick, "
                "not the instant a file changes"
            )
    if data.get("RunAtLoad"):
        job.on.append("login")
    if data.get("Disabled"):
        job.enabled = False
        a.notes.append("was Disabled in launchd; the job is added disabled")
    prefix = _env_prefix(dict(data.get("EnvironmentVariables") or {}), paths.home)
    cwd = str(data.get("WorkingDirectory") or "")
    job.steps = [Step([*prefix, *argv], ADOPTED_TIMEOUT_S, cwd)] if argv else []
    if not a.blockers:
        try:
            job.validate()
        except ValueError as exc:
            a.blockers.append(str(exc))
    a.job = job
    if a.blockers:
        a.state = "blocked"
    return a


def _load(path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        data = plistlib.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a plist dictionary")
    return data


def scan(paths: HubPaths) -> list[Agent]:
    out = []
    for path in sorted(agents_dir(paths).glob("*.plist")):
        try:
            out.append(classify(paths, path, _load(path)))
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            out.append(
                Agent(path.stem, path, "blocked", blockers=[f"unreadable: {exc}"])
            )
    for path in sorted(kept_dir(paths).glob("*.plist")):
        out.append(Agent(path.stem, path, "adopted"))
    return out


def find(paths: HubPaths, label: str) -> Agent:
    for a in scan(paths):
        if a.label == label or a.path.stem == label:
            return a
    raise ValueError(f"no LaunchAgent {label!r} in {agents_dir(paths)}")


# ---- apply / undo -------------------------------------------------------------------
def plan(
    paths: HubPaths,
    label: str,
    name: str = "",
    models: bool = False,
    requires: tuple[str, ...] | list[str] = (),
) -> Agent:
    """``models``/``requires`` add what launchd cannot say: the job runs local
    models (start only in the model hours) or needs a precondition (network…)."""
    a = find(paths, label)
    if a.state != "adoptable":
        why = "; ".join(a.blockers) if a.blockers else f"it is {a.state}"
        raise ValueError(f"{a.label} cannot be adopted: {why}")
    assert a.job is not None
    if name:
        a.job.name = name
    if models:
        a.job.models = True
    for r in requires:
        if r not in a.job.requires:
            a.job.requires.append(r)
    if name or models or requires:
        a.job.validate()
    jobs = model.load_jobs(paths)
    if a.job.name in jobs:
        raise ValueError(f"schedule job {a.job.name!r} exists; pick another with --as")
    from workgraph.agents.schedule import launchd

    if not launchd.plist_file(paths).is_file():
        a.notes.append(
            "the schedule dispatcher is not installed; jobs will not run until "
            "`workgraph agents schedule install`"
        )
    return a


def apply(paths: HubPaths, a: Agent, launchctl: LaunchCtl | None = None) -> Path:
    assert a.job is not None
    kept = kept_dir(paths) / f"{a.label}.plist"
    if kept.exists():
        raise ValueError(f"{kept} exists; an earlier adoption was not undone")
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(a.path, kept)
    jobs = model.load_jobs(paths)
    jobs[a.job.name] = a.job
    model.save_jobs(paths, jobs)
    (launchctl or _launchctl)(["bootout", f"{_domain()}/{a.label}"])
    a.path.unlink()
    return kept


def undo(paths: HubPaths, label: str, launchctl: LaunchCtl | None = None) -> Path:
    kept = kept_dir(paths) / f"{label}.plist"
    if not kept.is_file():
        raise ValueError(f"no adopted LaunchAgent at {kept}")
    dest = agents_dir(paths) / kept.name
    if dest.exists():
        raise ValueError(f"{dest} exists; not overwriting it")
    jobs = model.load_jobs(paths)
    jobs = {n: j for n, j in jobs.items() if j.origin != f"launchd:{label}"}
    model.save_jobs(paths, jobs)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(kept, dest)
    done = (launchctl or _launchctl)(["bootstrap", _domain(), str(dest)])
    kept.unlink()
    if done.returncode != 0:
        raise RuntimeError(
            f"restored {dest} but launchctl bootstrap failed: {done.stderr.strip()}"
        )
    return dest


# ---- CLI ----------------------------------------------------------------------------
def _describe(j: Job) -> str:
    when = []
    if j.at:
        when.append("at " + ",".join(j.at))
    if j.days:
        when.append("on " + ",".join(j.days))
    if j.every_minutes:
        when.append(f"every {j.every_minutes} min")
    if j.on:
        when.append("on " + ",".join(j.on))
    return "; ".join(when)


def print_table(rows: list[Agent]) -> None:
    for a in rows:
        detail = ""
        if a.state == "adoptable" and a.job:
            detail = f"-> schedule job {a.job.name} ({_describe(a.job)})"
        elif a.state == "blocked":
            detail = a.blockers[0]
        print(f"{a.label:44} {a.state:9} {detail}")


def cmd(args: argparse.Namespace, paths: HubPaths) -> int:
    try:
        if not args.name:
            rows = scan(paths)
            if args.json:
                print(json.dumps([r.to_json() for r in rows], indent=2))
            else:
                print_table(rows)
            return 0
        if args.undo:
            print(f"restored and loaded {undo(paths, args.name)}")
            return 0
        a = plan(
            paths,
            args.name,
            getattr(args, "as_name", "") or "",
            models=bool(getattr(args, "models", False)),
            requires=list(getattr(args, "requires", None) or []),
        )
    except (ValueError, RuntimeError) as exc:
        print(f"adopt: {exc}")
        return 2
    assert a.job is not None
    if args.json and not args.yes:
        print(json.dumps(a.to_json(), indent=2))
        return 0
    print(f"{a.path} -> schedule job {a.job.name} ({_describe(a.job)})")
    print(json.dumps(a.job.to_json(), indent=2))
    for note in a.notes:
        print(f"note: {note}")
    if not args.yes:
        print("\ndry run; add --yes to unload the plist and add the job")
        return 0
    kept = apply(paths, a)
    print(
        f"adopted {a.label}: plist kept at {kept}; "
        f"`workgraph agents adopt --launchd --undo {a.label}` reverses it"
    )
    return 0

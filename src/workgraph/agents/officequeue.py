# SPDX-License-Identifier: Apache-2.0
"""Commands that wait for the next office day, then run by themselves.

Local-model work runs only inside the model hours on an office day (ADR-0087,
ADR-0089). A command refused on a work-from-home day (a model install, a
pack rebuild, an eval run) used to become a todo the developer had to
remember. Here it is queued instead: ``workgraph agents office add -- CMD``,
and the scheduled job ``office-queue`` runs every pending command, one at a
time, the first time the model hours are open on an office day.

Only an allowlist of workgraph's own commands that need no person is queued
(``QUEUEABLE``, matched word for word): no shell (the argv runs as is), never
a command the hub keeps human-only (approving MCP servers, hooks, gate
policy, secrets, lessons, todos) and nothing that needs a person at the
screen (sign-in, ``--setup``). A
failed command is tried again on the next tick, at most ``MAX_TRIES`` times;
its exit code and the end of its output are kept. A command that exits
``RETRY_LATER`` (75, EX_TEMPFAIL) stopped with work left (a long rebuild out
of time or model hours): it stays pending without using a try, and the
commands queued after it wait for the next run, so the queue's order holds;
only ``INDEPENDENT`` commands (a model install, publishing PDFs) still run.
A run stops itself inside ``QUEUE_BUDGET`` and when the model hours close,
and a command's time limit stops its children too (``procgroup``).

Store: ``~/.agents/office-queue.json`` (owner only).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shlex
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from workgraph import clock as _clock
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

JOB = "office-queue"
EVERY_MINUTES = 30
STEP_TIMEOUT = 4 * 3600  # the job's limit for the whole queue in one run
QUEUE_BUDGET = STEP_TIMEOUT - 10 * 60  # the queue stops itself before the job limit
RUN_TIMEOUT = 2 * 3600  # one command (less when the budget left is smaller)
MIN_START = 10 * 60  # no command starts with less budget than this left
MAX_TRIES = 3
RETRY_LATER = 75  # EX_TEMPFAIL: "run me again later", not a failure
TAIL = 2000  # characters of output kept per run

# the only commands the queue runs: exact leading words, no option before them
# (an allowlist: a human-only command can never slip in by an unknown flag)
QUEUEABLE = (
    ("agents", "models", "install"),
    ("agents", "study", "notes", "index"),
    ("agents", "study", "notes", "pdfs"),
    ("agents", "study", "eval", "run"),
    ("agents", "study", "generate"),
    ("agents", "study", "gate"),
    ("agents", "study", "rebuild"),
)
# commands that need no earlier queue work: they still run when a command
# before them paused with work left (a long rebuild publishes each day itself)
INDEPENDENT = (
    ("agents", "models", "install"),
    ("agents", "study", "notes", "pdfs"),
)
_PERSON = re.compile(r"^(signin|sign-in|login|--setup|--interactive)$")
_DEFERRED_WHY = re.compile(
    r"work[\s-]?from[\s-]?home|\bwfh\b|office day|model hours|outside .*hours", re.I
)

Runner = Callable[[list[str], int], tuple[int, str]]


def queue_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "office-queue.json"


def _load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(queue_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"items": []}
    return data if isinstance(data.get("items"), list) else {"items": []}


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    path = queue_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2) + "\n", mode=0o600)


def refused(argv: Sequence[str]) -> str:
    """Why ``argv`` may not wait in the queue, or ""."""
    if not argv or argv[0] != "workgraph":
        return "only the `workgraph` command is queued"
    if not any(tuple(argv[1 : 1 + len(rule)]) == rule for rule in QUEUEABLE):
        allowed = "; ".join("workgraph " + " ".join(r) for r in QUEUEABLE)
        return (
            f"not a queueable command (allowed: {allowed}); human-only steps stay todos"
        )
    if any(_PERSON.match(a) for a in argv[1:]):
        return "it needs a person at the screen"
    return ""


def parse(command: str) -> list[str]:
    """``command`` as argv; a shell operator (``&&``, ``|``, ``;``) refuses."""
    if re.search(r"&&|\|\||[|;`$<>]", command):
        raise ValueError("one workgraph command, no shell operators")
    argv = shlex.split(command, comments=True)
    why = refused(argv)
    if why:
        raise ValueError(why)
    return argv


def _id(argv: Sequence[str]) -> str:
    return hashlib.sha256("\0".join(argv).encode()).hexdigest()[:8]


def add(
    paths: HubPaths,
    argv: list[str],
    why: str = "",
    todo: str = "",
    now: dt.datetime | None = None,
    first: bool = False,
) -> dict[str, Any]:
    """Queue ``argv`` (once: a pending copy is returned as is, moved to the
    front when ``first``). ``first``: it runs before every other command."""
    reason = refused(argv)
    if reason:
        raise ValueError(reason)
    data = _load(paths)
    iid = _id(argv)
    for item in data["items"]:
        if item["id"] == iid and item["status"] == "pending":
            if first:
                rest = [i for i in data["items"] if i["id"] != iid]
                data["items"] = [item, *rest]
                _save(paths, data)
            return dict(item)
    item = {
        "id": iid,
        "argv": list(argv),
        "why": why.strip()[:300],
        **({"todo": todo} if todo else {}),
        "added": (now or _clock.local()).isoformat(timespec="seconds"),
        "status": "pending",
        "tries": 0,
    }
    rest = [i for i in data["items"] if i["id"] != iid]
    data["items"] = [item, *rest] if first else [*rest, item]
    _save(paths, data)
    return dict(item)


def items(paths: HubPaths, *, all_: bool = False) -> list[dict[str, Any]]:
    rows = _load(paths)["items"]
    return [dict(i) for i in rows if all_ or i["status"] == "pending"]


def from_todos(paths: HubPaths, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Queue every open todo whose one command was refused only for the day
    (its ``why`` names a WFH day or the model hours) and that the queue may
    run. Todos stay open: only the developer closes them."""
    from workgraph.agents import todo

    out = []
    for tid, t in todo.list_items(paths):
        command = str(t.get("command") or "").strip()
        if not command or not _DEFERRED_WHY.search(str(t.get("why") or "")):
            continue
        try:
            argv = parse(command)
        except ValueError:
            continue
        out.append(add(paths, argv, str(t.get("title") or ""), tid, now))
    return out


def office_open(paths: HubPaths, now: dt.datetime) -> str:
    """ "" when queued commands may run now, else why not."""
    from workgraph.agents.hub import model_hours as hours

    why = hours.day_off(paths, now.date())
    if why:
        return why
    h = hours.load_safe(paths)
    if not h.open_at(now):
        return f"outside model hours ({h.label()})"
    return ""


STOP_AT_ENV = "WORKGRAPH_STOP_AT"  # epoch seconds when the queue stops the command
# commands that plan their own time from STOP_AT_ENV (start no step they
# cannot finish): they get the whole budget left, not RUN_TIMEOUT
SELF_TIMED = (
    ("agents", "study", "rebuild"),
    # stops before STOP_AT_ENV and exits RETRY_LATER with work left: a 275-call
    # eval with a plain 2 h limit would hold the next daily job back
    ("agents", "study", "eval", "run"),
)


def stop_at_env() -> float | None:
    """The stop time the office queue gave this command, if any."""
    try:
        return float(os.environ[STOP_AT_ENV])
    except (KeyError, ValueError):
        return None


def _matches(argv: Sequence[str], prefixes: Sequence[tuple[str, ...]]) -> bool:
    words = tuple(a for a in argv if a != "workgraph")
    return any(words[: len(p)] == p for p in prefixes)


def _run(argv: list[str], timeout: int) -> tuple[int, str]:
    from workgraph.agents import procgroup

    env = {**os.environ, STOP_AT_ENV: str(int(time.time() + timeout))}
    try:  # argv checked by refused(): no shell; a time limit stops its children too
        done = procgroup.run(argv, timeout, env=env)
    except OSError as exc:
        return 127, str(exc)
    if done.timed_out:
        out = (done.stdout + done.stderr)[-TAIL:]
        return 124, f"{out}\ntimed out after {timeout} s"
    return done.returncode, (done.stdout + done.stderr)[-TAIL:]


def _independent(argv: Sequence[str]) -> bool:
    return _matches(argv, INDEPENDENT)


SlotFn = Callable[[dt.datetime], "tuple[float, str] | None"]


OVERDUE_GIVE_WAY = dt.timedelta(minutes=30)


def next_slot(paths: HubPaths, now: dt.datetime) -> tuple[float, str] | None:
    """Seconds to the next fixed time (``at``) today of another enabled job,
    and ``"job HH:MM"``. The queue gives way to it: jobs run one at a time,
    and a 2 h 41 min rebuild held the daily study back on 2026-12-10. A
    once-a-day job that already succeeded today does not count.

    A time already passed whose job has not started since counts until
    ``OVERDUE_GIVE_WAY`` after it: career-leads (11:30) was held back by
    the network after a wake, the queue saw no slot ahead and ran 57 min,
    and the job started at 13:18 (2026-12-14). After that window a job that
    still cannot start (no VPN all day) no longer holds the queue."""
    from workgraph.agents.schedule.model import DAYS, load_jobs, load_state

    try:
        jobs, state = load_jobs(paths), load_state(paths)["jobs"]
    except (OSError, ValueError):
        return None
    today = now.date().isoformat()
    best: tuple[float, str] | None = None
    for name, job in jobs.items():
        if name == JOB or not job.enabled:
            continue
        if job.days and DAYS[now.weekday()] not in job.days:
            continue
        done = str(state.get(name, {}).get("last_success") or "")
        if job.once_per_day_after_success and done.startswith(today):
            continue
        started = str(state.get(name, {}).get("last_start") or "")
        for at in job.at:
            hh, mm = (int(x) for x in at.split(":"))
            when = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            secs = (when - now).total_seconds()
            overdue = (
                secs <= 0
                and started < when.isoformat(timespec="seconds")
                and now < when + OVERDUE_GIVE_WAY
            )
            if overdue:
                secs = 0.0  # due now: the queue gives way at once
            if (secs > 0 or overdue) and (best is None or secs < best[0]):
                best = (secs, f"{name} {at}")
    return best


def run_due(
    paths: HubPaths,
    now: dt.datetime | None = None,
    runner: Runner = _run,
    log: Callable[[str], None] = lambda _m: None,
    clock: Callable[[], float] = time.monotonic,
    now_fn: Callable[[], dt.datetime] | None = None,
    slot: SlotFn | None = None,
) -> dict[str, Any]:
    """Run every pending command now, if it is an office day in the model
    hours. ``{"ran": [...], "closed": reason}``.

    The whole run fits in ``QUEUE_BUDGET`` (under the job's own time limit,
    so the scheduler never stops the queue halfway through a command); a
    command gets at most ``RUN_TIMEOUT`` or the budget left, and no command
    starts with less than ``MIN_START`` left or once the model hours close.
    After a command pauses (``RETRY_LATER``) only ``INDEPENDENT`` commands
    queued behind it still run.

    Another job's fixed time (``next_slot``) bounds the run too: no command
    starts less than ``MIN_START`` before it, and a ``SELF_TIMED`` command
    must stop by then (it continues on the next run), so a daily job is not
    left waiting for hours behind the queue."""
    fixed = now
    current = now_fn or (lambda: fixed or _clock.local())
    slot = slot or (lambda t: next_slot(paths, t))
    now = now or current()
    closed = office_open(paths, now)
    if closed:
        return {"ran": [], "closed": closed}
    start = clock()
    paused = False
    ran = []
    for item in items(paths):
        if refused(item["argv"]):  # a rule added since it was queued
            _update(paths, item["id"], status="refused")
            continue
        if paused and not _independent(item["argv"]):
            continue  # it may need the paused command's work: keep the order
        left = QUEUE_BUDGET - (clock() - start)
        at = current()
        closed = office_open(paths, at)
        if closed or left < MIN_START:
            log(f"office queue stops: {closed or 'time budget used'}")
            break
        due = slot(at)
        if due is not None and due[0] < MIN_START:
            log(f"office queue stops: {due[1]} is due; the queue goes on after it")
            break
        log(f"office queue: {shlex.join(item['argv'])}")
        if _matches(item["argv"], SELF_TIMED):
            limit = left if due is None else min(left, due[0])
        else:  # cannot pause halfway: keeps its own limit once started
            limit = min(RUN_TIMEOUT, left)
        code, out = runner(list(item["argv"]), int(limit))
        if code == RETRY_LATER:  # more to do: same place in the queue, no try used
            _update(
                paths,
                item["id"],
                ran_at=now.isoformat(timespec="seconds"),
                exit=code,
                output=out,
            )
            ran.append({"id": item["id"], "exit": code, "status": "pending"})
            # nothing waits on an independent command (a model install that
            # waits for the network): only a paused ordered command holds the rest
            paused = paused or not _independent(item["argv"])
            continue
        tries = int(item.get("tries", 0)) + 1
        status = (
            "done" if code == 0 else ("failed" if tries >= MAX_TRIES else "pending")
        )
        _update(
            paths,
            item["id"],
            status=status,
            tries=tries,
            ran_at=now.isoformat(timespec="seconds"),
            exit=code,
            output=out,
        )
        ran.append({"id": item["id"], "exit": code, "status": status})
    return {"ran": ran, "closed": ""}


def _update(paths: HubPaths, iid: str, **fields: Any) -> None:
    data = _load(paths)
    for item in data["items"]:
        if item["id"] == iid:
            item.update(fields)
    _save(paths, data)


def job() -> Any:
    """Every ``EVERY_MINUTES``: run the queue. ``models``: it starts only in
    the model hours of an office day, and a missed day catches up."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "office", "run"], STEP_TIMEOUT)],
        every_minutes=EVERY_MINUTES,
        requires=["memory"],  # a model loads only when it fits (localmodels.memory)
        models=True,
        notify="failure",
        writes=["~/.agents/office-queue.json"],
    )


def ensure_job(paths: HubPaths) -> bool:
    """Install the ``office-queue`` job when missing. True when added."""
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    jobs = load_jobs(paths)
    if JOB in jobs:
        return False
    jobs[JOB] = job()
    save_jobs(paths, jobs)
    return True

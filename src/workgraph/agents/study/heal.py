# SPDX-License-Identifier: Apache-2.0
"""The daily study run repairs what it can by itself (ADR-0077 §27).

Every scheduled tick calls :func:`before_write` before it starts the pack
writer, and the writer calls :func:`failed` / :func:`succeeded` when it ends.
What is handled, cheapest first:

- **model runtime down** (refused connection, "llama-server to start"): the
  runtime is started (the scheduler's allow-listed ``start-ollama`` repair)
  and the writer is tried again after ``RUNTIME_RETRY`` instead of the usual
  back-off;
- **a stuck writer** (it holds the writer lock but wrote nothing to its log
  for ``STUCK_MINUTES``): it is stopped; its progress is saved after every
  model step, so the next tick resumes it;
- **repeated failures today** (``LEAN_AFTER``): the pack is written lean (3
  questions, no primer, one revision) so the day still gets one;
- **one concept keeps failing** (``RESTART_AFTER``): the same concept is
  written again from scratch, once (its saved progress may be what breaks);
  the concept is never skipped - later failures keep being retried;
- **the study job did not run** (missing or disabled in the schedule, or no
  run for ``OVERDUE``): the ``study-lock`` job, which runs every 5 minutes,
  puts it back and runs the tick itself (:func:`watchdog`);
- **anything else**: one notification a day says what to do (the scheduler's
  remedy text when one matches).

Each repair is a line in ``~/.agents/study/heal.jsonl`` (``study heal``).
Nothing here edits code or the developer's config.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from workgraph import featurelog
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import StudyConfig, read_obj, study_dir, write_json
from workgraph.state import append_text

Log = Callable[[str], None]
STUCK_MINUTES = 40  # one model call times out after 15 min, plus two retries
STACK_WAIT_S = 2.0  # time for a stuck writer to print its stack
LEAN_AFTER = 2  # failed writer runs on one study day
RESTART_AFTER = 3  # failed writer runs on one concept: write it from scratch
NOTIFY_AFTER = 3  # failed runs in a day before the developer is told
LOCK_JOB = "study-lock"  # the job that runs the watchdog
OVERDUE = dt.timedelta(minutes=30)  # the study job runs every 10 minutes
RUNTIME_RETRY = dt.timedelta(minutes=5)
DEFAULT_RETRY = dt.timedelta(minutes=30)
LEAN_QUESTIONS = 3
_RUNTIME = (
    "connection refused",
    "llama-server to start",
    "127.0.0.1:11434",
    "localhost:11434",
    "remote end closed connection",
    "model runtime",
)


def _file(paths: HubPaths) -> Path:
    return study_dir(paths) / "heal.json"


def journal_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "heal.jsonl"


def note(
    paths: HubPaths, kind: str, detail: str, now: dt.datetime | None = None
) -> None:
    """One line in the repair journal."""
    row = {
        "at": (now or dt.datetime.now()).isoformat(timespec="seconds"),
        "kind": kind,
        "detail": detail[:300],
    }
    try:
        journal_path(paths).parent.mkdir(parents=True, exist_ok=True)
        append_text(journal_path(paths), json.dumps(row) + "\n")
    except OSError:
        pass  # a full disk must not stop the tick


def journal(paths: HubPaths, limit: int = 20) -> list[dict[str, Any]]:
    try:
        lines = journal_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def kind_of(error: str) -> str:
    low = error.lower()
    if any(s in low for s in _RUNTIME):
        return "runtime"
    return "other"


# ------------------------------------------------------------------ counters
def _load(paths: HubPaths, day: dt.date) -> dict[str, Any]:
    data = read_obj(_file(paths))
    if data.get("day") != day.isoformat():  # a new study day starts clean
        data = {"day": day.isoformat(), "failures": 0, "concepts": {}}
    data.setdefault("concepts", {})
    data.setdefault("restart", [])
    data.setdefault("restarted", [])
    return data


def failed(
    paths: HubPaths, day: dt.date, concept: str, error: str, log: Log = print
) -> str:
    """Count a failed writer run; the repair chosen for the next one."""
    data = _load(paths, day)
    data["failures"] = int(data.get("failures") or 0) + 1
    data["kind"] = kind_of(error)
    key = concept.strip().lower()
    action = "retry"
    if key:
        n = int(data["concepts"].get(key) or 0) + 1
        data["concepts"][key] = n
        if n >= RESTART_AFTER and key not in data["restarted"]:
            data["restart"].append(key)
            data["restarted"].append(key)  # once a day: then plain retries
            action = "restart-concept"
    if action == "retry" and data["failures"] >= LEAN_AFTER and not data.get("lean"):
        data["lean"] = True
        action = "lean"
    write_json(_file(paths), data)
    if action == "restart-concept":
        msg = (
            f"{concept!r} failed {RESTART_AFTER} times; the next run writes it "
            "again from scratch"
        )
        note(paths, "restart-concept", msg)
        log(f"self-repair: {msg}")
    elif action == "lean":
        msg = f"{data['failures']} failed runs today; the next run writes a lean pack"
        note(paths, "lean", msg)
        log(f"self-repair: {msg}")
    return action


def succeeded(paths: HubPaths) -> None:
    """The day's pack is written: counters stop mattering until tomorrow."""
    data = read_obj(_file(paths))
    if data.get("failures"):
        data.update(failures=0, kind="", lean=False)
        write_json(_file(paths), data)


def retry_after(paths: HubPaths, day: dt.date) -> dt.timedelta:
    """How long a tick waits after a failed run before starting another."""
    data = _load(paths, day)
    return RUNTIME_RETRY if data.get("kind") == "runtime" else DEFAULT_RETRY


@dataclass
class Plan:
    """How the next writer run should differ from a normal one."""

    lean: bool = False
    restart: set[str] = field(default_factory=set)

    def apply(self, cfg: StudyConfig) -> StudyConfig:
        if not self.lean:
            return cfg
        return replace(
            cfg,
            questions=min(cfg.questions, LEAN_QUESTIONS),
            primer=False,
            revise_rounds=min(cfg.revise_rounds, 1),
        )


def plan(paths: HubPaths, day: dt.date) -> Plan:
    data = _load(paths, day)
    return Plan(bool(data.get("lean")), {str(c) for c in data.get("restart") or []})


def take_restart(paths: HubPaths, day: dt.date) -> set[str]:
    """Concepts to write again from scratch on this run (then forgotten)."""
    data = _load(paths, day)
    out = {str(c) for c in data.get("restart") or []}
    if out:
        data["restart"] = []
        write_json(_file(paths), data)
    return out


# --------------------------------------------------------------- before write
def writer_pid(paths: HubPaths) -> int:
    try:
        raw = (study_dir(paths) / ".generate.lock").read_text(encoding="utf-8")
        return int(raw.split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def _started_pid(log_file: Path) -> int:
    """The writer the tick started in the background (``background.start``)."""
    try:
        return int((log_file.with_name("writer.pid")).read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0


@featurelog.feature("stuck-check")
def stuck(
    paths: HubPaths,
    now: dt.datetime,
    running: bool,
    log_file: Path,
    kill: Callable[[int, int], None] = os.kill,
    log: Log = print,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Stop a writer that holds the lock but has been silent for
    ``STUCK_MINUTES``; True when it was stopped. It is asked for its stack
    first, so the log shows the line it hung on."""
    if not running:
        return False
    try:
        quiet = now - dt.datetime.fromtimestamp(log_file.stat().st_mtime)
    except OSError:
        return False
    pid = writer_pid(paths)
    if quiet < dt.timedelta(minutes=STUCK_MINUTES) or pid <= 1 or pid == os.getpid():
        return False
    if pid != _started_pid(log_file):  # a run in your terminal: never stopped
        return False
    try:  # first its stack into the log (support.dump_stack_on_signal)
        kill(pid, signal.SIGUSR1)
        sleep(STACK_WAIT_S)
    except OSError:
        pass
    try:
        kill(pid, signal.SIGTERM)
    except OSError:
        return False
    msg = (
        f"the pack writer (pid {pid}) wrote nothing for "
        f"{int(quiet.total_seconds() // 60)} min; stopped it (where it hung: "
        f"the stack at the end of {log_file.name}), the next tick resumes its "
        "saved progress"
    )
    note(paths, "stuck-writer", msg, now)
    log(f"self-repair: {msg}")
    return True


def runtime_up(paths: HubPaths) -> bool:
    from workgraph.agents.localmodels.backend import make_runtime
    from workgraph.agents.study.llm import MODEL_ERRORS

    try:
        make_runtime(paths).version()
    except MODEL_ERRORS:  # a) the runtime is down or refused: that is the answer
        return False
    except Exception:  # c) an unexpected error: down, and recorded
        from workgraph import report

        report.exception("study-repair", "ask the model runtime its version")
        return False
    return True


def start_runtime(paths: HubPaths, error: str) -> tuple[bool, str]:
    """The scheduler's allow-listed repair for this error (start-ollama)."""
    from workgraph.agents.schedule import remedies

    found = remedies.match(paths, error)
    if found is None or not found.repair:
        found = remedies.Remedy("local-model-runtime-down", "", "start-ollama")
    return remedies.run_repair(found)


WAIT_S = 5.0  # between checks while a started runtime begins to listen
WAIT_TRIES = 6


@featurelog.feature("runtime-check")
def before_write(
    paths: HubPaths,
    now: dt.datetime,
    log: Log = print,
    up: Callable[[HubPaths], bool] | None = None,
    start: Callable[[HubPaths, str], tuple[bool, str]] | None = None,
    wait: Callable[[float], None] | None = None,
) -> bool:
    """Make the model runtime reachable before a writer starts; False when
    it is still down (the tick tries again later and says why). The module's
    ``runtime_up``/``start_runtime`` are looked up at call time (tests)."""
    import time

    up = up or runtime_up
    if up(paths):
        return True
    _, msg = (start or start_runtime)(
        paths, "model runtime not running (127.0.0.1:11434)"
    )
    note(paths, "start-runtime", msg or "start-ollama", now)
    log(f"self-repair: the local model runtime was down; {msg or 'started it'}")
    for _ in range(WAIT_TRIES):  # the app needs a few seconds to listen
        (wait or time.sleep)(WAIT_S)
        if up(paths):
            return True
    return False


# -------------------------------------------------------------- needs you
def needs_you(
    paths: HubPaths, day: dt.date, error: str, post: Callable[[str, str], None]
) -> bool:
    """Tell the developer once a day what the run cannot fix itself."""
    data = _load(paths, day)
    if data.get("told") or data.get("failures", 0) < NOTIFY_AFTER:
        return False
    from workgraph.agents.schedule import remedies

    found = remedies.match(paths, error)
    advice = found.remedy if found else "See `workgraph agents study heal` for the log."
    post("Study needs you", f"{error[:120]} - {advice}"[:240])
    data["told"] = True
    write_json(_file(paths), data)
    note(paths, "told-you", error)
    return True


# ---------------------------------------------------------------- watchdog
def watchdog(
    paths: HubPaths,
    now: dt.datetime,
    cfg: StudyConfig,
    study_job: Callable[[], Any],
    run_tick: Callable[[], object],
    log: Log = print,
) -> str:
    """Called by the ``study-lock`` job (every 5 minutes): the study job is
    in the schedule and enabled, and it started in the last ``OVERDUE``;
    when not, it is put back and its tick runs here. "" when all was well.
    A job you removed (``study schedule remove``) or a paused study is left."""
    from workgraph.agents.schedule.model import load_jobs, load_state, save_jobs
    from workgraph.agents.study import runner

    state = runner.load_state(paths)
    if state.get("unscheduled") or state.get("paused") or cfg.in_quiet(now):
        return ""
    want = study_job()
    jobs = load_jobs(paths)
    if LOCK_JOB not in jobs:  # study scheduling was never set up here
        return ""
    job = jobs.get(want.name)
    done = ""
    if job is None or not job.enabled:
        jobs[want.name] = want
        save_jobs(paths, jobs)
        done = (
            "the study job was missing from the schedule; put it back"
            if job is None
            else "the study job was disabled; enabled it again"
        )
    row = load_state(paths)["jobs"].get(want.name) or {}
    try:
        last: dt.datetime | None = dt.datetime.fromisoformat(str(row.get("last_start")))
    except ValueError:
        last = None
    if not done and last is not None and now - last < OVERDUE:
        return ""
    msg = done or (
        "the study job has not started since "
        + (last.isoformat(timespec="minutes") if last else "it was added")
        + "; ran its tick from the lock job"
    )
    note(paths, "study-job", msg, now)
    log(f"self-repair: {msg}")
    run_tick()
    return msg

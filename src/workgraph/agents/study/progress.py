# SPDX-License-Identifier: Apache-2.0
"""Is the pack writer working, and how far along is it?

A pack is 10-20 minutes of local-model work, often minutes per call with no
output. Without this the only sign of life was ``tail -f`` on a log. The
snapshot joins what is already on disk: the writer lock (held and its pid),
the partial pack (answers done of total), the log (current step, last
activity) and the models Ollama has in memory.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study import background, runner
from workgraph.agents.study.config import study_dir

STALL_SECONDS = 15 * 60  # one model call with a revision took ~5 min at most
_STEP = re.compile(
    r"^\[(\d\d:\d\d:\d\d)\] (outline: .*|primer: .*|answer (\d+)/(\d+): .*)$"
)
_HEADER = "=== "


@dataclass
class Snapshot:
    running: bool
    pid: int | None = None
    day: str = ""
    concept: str = ""
    role: str = ""
    done: int = 0
    total: int = 0
    step: str = ""
    step_started: dt.datetime | None = None
    idle_s: float | None = None  # since the log last changed
    per_answer_s: float | None = None
    eta_s: float | None = None
    loaded: list[str] = field(default_factory=list)
    runtime_error: str = ""  # Ollama could not be asked
    log: Path | None = None
    last_lines: list[str] = field(default_factory=list)

    @property
    def stalled(self) -> bool:
        return self.running and self.idle_s is not None and self.idle_s > STALL_SECONDS

    def to_json(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "stalled": self.stalled,
            "pid": self.pid,
            "day": self.day,
            "concept": self.concept,
            "role": self.role,
            "answers_done": self.done,
            "answers_total": self.total,
            "step": self.step,
            "step_started": (
                self.step_started.isoformat(timespec="seconds")
                if self.step_started
                else None
            ),
            "idle_seconds": None if self.idle_s is None else round(self.idle_s),
            "seconds_per_answer": (
                None if self.per_answer_s is None else round(self.per_answer_s)
            ),
            "eta_seconds": None if self.eta_s is None else round(self.eta_s),
            "models_in_memory": self.loaded,
            "runtime_error": self.runtime_error,
            "log": str(self.log) if self.log else "",
        }


def _pid(paths: HubPaths) -> int | None:
    try:
        raw = (study_dir(paths) / ".generate.lock").read_text().strip()
        return int(raw) if raw else None
    except (OSError, ValueError):
        return None


def _latest_partial(paths: HubPaths) -> tuple[str, dict[str, Any]] | None:
    files = sorted((study_dir(paths) / "partial").glob("*.json"))
    for f in reversed(files):
        data = runner.load_partial(paths, dt.date.fromisoformat(f.stem))
        if data:
            return f.stem, data
    return None


def _last_run(log: Path) -> tuple[dt.date | None, list[str]]:
    """Lines of the last writer run (after the last ``===`` header)."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None, []
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith(_HEADER):
            try:
                day = dt.datetime.fromisoformat(lines[i][len(_HEADER) :].strip()).date()
            except ValueError:
                day = None
            return day, lines[i + 1 :]
    return None, lines


def _steps(
    day: dt.date | None, lines: list[str]
) -> list[tuple[dt.datetime, str, bool]]:
    """(time, text, is_answer) for each outline/answer line, in order."""
    out: list[tuple[dt.datetime, str, bool]] = []
    base = day or dt.date.today()
    prev: dt.datetime | None = None
    for line in lines:
        m = _STEP.match(line)
        if not m:
            continue
        t = dt.datetime.combine(base, dt.time.fromisoformat(m.group(1)))
        if prev and t < prev:  # crossed midnight
            base += dt.timedelta(days=1)
            t += dt.timedelta(days=1)
        prev = t
        out.append((t, m.group(2), m.group(3) is not None))
    return out


def snapshot(
    paths: HubPaths,
    now: dt.datetime | None = None,
    loaded: Callable[[], list[dict[str, Any]]] | None = None,
) -> Snapshot:
    now = now or dt.datetime.now()
    snap = Snapshot(running=runner.generation_running(paths))
    snap.pid = _pid(paths) if snap.running else None
    part = _latest_partial(paths)
    if part:
        snap.day, data = part
        snap.concept = str(data.get("concept") or "")
        snap.role = str(data.get("role") or "")
        outline = data.get("outline") if isinstance(data.get("outline"), dict) else {}
        snap.total = len((outline or {}).get("questions") or [])
        snap.done = len(data.get("answers") or [])
    log = background.log_path(paths)
    if log.is_file():
        snap.log = log
        snap.idle_s = max(0.0, now.timestamp() - log.stat().st_mtime)
        day, lines = _last_run(log)
        snap.last_lines = [ln for ln in lines if ln.strip()][-5:]
        steps = _steps(day, lines)
        if steps:
            snap.step_started, snap.step, _ = steps[-1]
        starts = [t for t, _, is_answer in steps if is_answer]
        gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(starts)]
        if gaps:
            snap.per_answer_s = statistics.median(gaps)
            if snap.running and snap.total:
                left = max(0, snap.total - snap.done)
                into = (now - starts[-1]).total_seconds() if starts else 0.0
                snap.eta_s = max(0.0, left * snap.per_answer_s - into)
    if snap.running and loaded is not None:
        try:
            snap.loaded = [str(m.get("name") or m.get("model")) for m in loaded()]
        except (RuntimeError, OSError, ValueError) as exc:
            snap.runtime_error = str(exc)[:200]
    return snap


def ago(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def memory(snap: Snapshot) -> str:
    if snap.runtime_error:
        return f"unknown, Ollama did not answer ({snap.runtime_error})"
    if snap.loaded:
        return ", ".join(snap.loaded)
    return "none right now (Ollama loads the next model between steps)"


def describe(snap: Snapshot, now: dt.datetime | None = None) -> list[str]:
    """Human lines for `study status` / `study progress`."""
    now = now or dt.datetime.now()
    what = f"{snap.concept} ({snap.role})" if snap.concept else "a pack"
    count = f"{snap.done}/{snap.total} answers" if snap.total else "outline not done"
    if snap.running:
        head = "STALLED? " if snap.stalled else ""
        lines = [f"writer: {head}running (pid {snap.pid or '?'}): {what}, {count}"]
        if snap.step:
            since = (
                (now - snap.step_started).total_seconds() if snap.step_started else None
            )
            lines.append(f"  now: {snap.step[:90]} (for {ago(since)})")
        mem = memory(snap)
        lines.append(f"  last activity {ago(snap.idle_s)} ago; models in memory: {mem}")
        if snap.eta_s is not None:
            lines.append(
                f"  about {ago(snap.eta_s)} left (~{ago(snap.per_answer_s)} per answer)"
            )
        if snap.stalled:
            lines.append(
                "  no log line for a long time; check Ollama (`ollama ps`). "
                "Killing the writer is safe: it resumes from the saved answers"
            )
        return lines
    if snap.concept:
        return [
            f"writer: stopped with {what} unfinished at {count}; it resumes on "
            "the next tick or `workgraph agents study generate`"
        ]
    return ["writer: idle (no pack being written)"]

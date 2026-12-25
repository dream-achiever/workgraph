# SPDX-License-Identifier: Apache-2.0
"""What happened, read from files only: scheduler runs and log blocks.

* runs: ``~/.agents/schedule/history.jsonl`` (one row per job run). A row's
  ``seconds`` is measured on a clock that stops while the Mac sleeps, so the
  wall-clock end comes from the job log when it can.
* job log blocks: ``~/Library/Logs/workgraph/jobs/<job>.log``. The runner writes
  ``=== <end time> $ <argv>``, the output, then ``=== exit N`` per step.
* writer blocks: ``~/.agents/study/logs/generate.log``, ``=== <start time>``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from workgraph.agents.context import HubPaths

_STEP = re.compile(r"^=== (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) \$ (.*)$")
_EXIT = re.compile(r"^=== exit (-?\d+)$")
_GEN = re.compile(r"^=== (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\s*$")


@dataclass
class Block:
    """One step's output in a job log, or one writer run in generate.log."""

    job: str
    at: dt.datetime  # job log: when the step ended; generate.log: started
    argv: str = ""
    body: str = ""
    exit: int | None = None


@dataclass
class Run:
    job: str
    status: str  # ok | incomplete | failed | deferred | review | skipped
    start: dt.datetime
    seconds: float
    reason: str = ""
    deferred: list[str] = field(default_factory=list)
    exit: int = 0
    tail: str = ""
    end: dt.datetime | None = None  # wall clock, from the job log
    remedy: str = ""
    contract: list[dict[str, str]] = field(default_factory=list)  # broken outputs
    gaps: list[str] = field(default_factory=list)  # expected inputs missing
    log: str = ""  # an incomplete run's log output (its steps kept no tail)

    @property
    def finish(self) -> dt.datetime:
        return self.end or self.start + dt.timedelta(seconds=self.seconds)


def history_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "schedule" / "history.jsonl"


def job_log_dir(paths: HubPaths) -> Path:
    return paths.home / "Library" / "Logs" / "workgraph" / "jobs"


def generate_log(paths: HubPaths) -> Path:
    return paths.agents_dir / "study" / "logs" / "generate.log"


def _stamp(raw: object) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def load_runs(paths: HubPaths, since: dt.datetime) -> list[Run]:
    out: list[Run] = []
    try:
        lines = history_path(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        start = _stamp(row.get("started"))
        if start is None or start < since:
            continue
        steps = [s for s in row.get("steps") or [] if isinstance(s, dict)]
        bad = next((s for s in steps if s.get("exit")), {})
        out.append(
            Run(
                job=str(row.get("job") or ""),
                status=str(row.get("status") or ""),
                start=start,
                seconds=float(row.get("seconds") or 0),
                reason=str(row.get("reason") or ""),
                deferred=[str(d) for d in row.get("deferred") or []],
                exit=int(bad.get("exit") or 0),
                tail=str(bad.get("tail") or ""),
                remedy=str((row.get("remedy") or {}).get("name") or ""),
                contract=[
                    {str(k): str(v) for k, v in b.items()}
                    for b in row.get("contract") or []
                    if isinstance(b, dict)
                ],
                gaps=[str(g) for g in row.get("gaps") or []],
            )
        )
    return out


def parse_job_log(job: str, text: str) -> list[Block]:
    blocks: list[Block] = []
    cur: Block | None = None
    body: list[str] = []
    for line in text.splitlines():
        m = _STEP.match(line)
        if m:
            cur, body = Block(job, dt.datetime.fromisoformat(m[1]), m[2]), []
            continue
        e = _EXIT.match(line)
        if e and cur is not None:
            cur.body, cur.exit = "\n".join(body), int(e[1])
            blocks.append(cur)
            cur = None
            continue
        if cur is not None:
            body.append(line)
    return blocks


def parse_generate_log(text: str) -> list[Block]:
    blocks: list[Block] = []
    cur: Block | None = None
    body: list[str] = []
    for line in text.splitlines():
        m = _GEN.match(line)
        if m:
            if cur is not None:
                cur.body = "\n".join(body)
                blocks.append(cur)
            cur, body = Block("generate", dt.datetime.fromisoformat(m[1])), []
            continue
        if cur is not None:
            body.append(line)
    if cur is not None:
        cur.body = "\n".join(body)
        blocks.append(cur)
    return blocks


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def load_blocks(paths: HubPaths, since: dt.datetime) -> list[Block]:
    """Every job log block and writer block at or after ``since``."""
    out: list[Block] = []
    folder = job_log_dir(paths)
    for log in sorted(folder.glob("*.log")) if folder.is_dir() else []:
        if log.stem.startswith("dispatcher"):
            continue
        out.extend(b for b in parse_job_log(log.stem, _read(log)) if b.at >= since)
    out.extend(
        b for b in parse_generate_log(_read(generate_log(paths))) if b.at >= since
    )
    return out


def attach_ends(runs: list[Run], blocks: list[Block]) -> None:
    """Give each run that ran a step the wall-clock end from its log block,
    and the failing step's output when history kept none (older rows)."""
    by_job: dict[str, list[Block]] = {}
    for b in blocks:
        by_job.setdefault(b.job, []).append(b)
    for r in runs:
        if r.status == "deferred":
            continue
        later = [b for b in by_job.get(r.job, []) if b.at >= r.start]
        if not later:
            continue
        # the last step that ended before this job's next start
        nxt = min(
            (o.start for o in runs if o.job == r.job and o.start > r.start),
            default=None,
        )
        cap = nxt or r.start + dt.timedelta(seconds=r.seconds, hours=12)
        mine = [b for b in later if b.at <= cap]
        if not mine:
            continue  # no log kept for this run
        r.end = mine[-1].at
        if r.status == "failed" and not r.tail:
            bad = next((b for b in mine if b.exit), mine[-1])
            r.tail = bad.body[-4000:]
        if r.status == "incomplete":
            r.log = "\n".join(b.body for b in mine)[-4000:]


def evidence(paths: HubPaths, since: dt.datetime) -> tuple[list[Run], list[Block]]:
    runs = load_runs(paths, since)
    blocks = load_blocks(paths, since)
    attach_ends(runs, blocks)
    return runs, blocks

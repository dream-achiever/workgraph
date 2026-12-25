# SPDX-License-Identifier: Apache-2.0
"""Phase 2: a named cause for each failure, from the job logs.

Every name comes from the scheduler's remedies table
(:mod:`workgraph.agents.schedule.remedies`: your ``~/.agents/remedies.json``
first, then the built-in rows), so a cause found here and a job's own report
use the same words and the same advice.

* a failed run: its output tail (history, else its log block);
* any log block: an HTTP 429 loop, or "offline" while the same run worked;
* site lines ``cannot resolve HOST``: a dead domain (days per host);
* a lock wait: "JOB waited N behind OTHER".
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from workgraph.agents.context import HubPaths
from workgraph.agents.health.evidence import Block, Run
from workgraph.agents.health.waits import Wait
from workgraph.agents.schedule import remedies

BLOCK_CAUSES = ("http-429-loop", "false-offline")
_DEAD = re.compile(r"sites: ([a-z0-9.-]+\.[a-z]{2,}): cannot resolve")
_429_HOST = re.compile(r"(?:https?://([^/\s:]+)[^\n]*?)?HTTP (?:Error )?429")
_ERROR_LINE = re.compile(r"\w*(?:Error|Exception)\b[^\n]*|\[timed out after \d+s\]")
# a line that reports success is never the cause of a failure
_SAYS_OK = re.compile(r"\b(?:OK|ok|passed|PASSED|no leaks found)\b")
# a line that says something failed, when no Error/Exception line names it
_SAYS_FAILED = re.compile(
    r"\b(?:blocked|fail(?:ed|s|ure)?|FAIL(?:ED)?|denied|refused|fatal|"
    r"cannot|can't|not found|missing|rejected?)\b",
    re.I,
)


_STAMP = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\]")
_OFFLINE = re.compile(r"\boffline\b|network down")
_WORKED = re.compile(r"\bpushed\)|: read [1-9]")
OFFLINE_WINDOW_S = 5 * 60  # work this close to "offline" proves it false


def _secs(line: str) -> int | None:
    m = _STAMP.match(line)
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def _contradicted(body: str) -> str | None:
    """The first "offline" line that a page read or a push within
    ``OFFLINE_WINDOW_S`` contradicts; None when every one was a real outage.

    A run can be long: on 2026-12-15 it said "offline" at 19:04 while the Mac
    slept on battery and pushed at 20:13 after it woke, which is not a false
    "offline". Lines without a time (older logs) count as close."""
    rows = [(_secs(ln), ln) for ln in body.splitlines()]
    work = [t for t, ln in rows if _WORKED.search(ln)]
    for t, ln in rows:
        if not _OFFLINE.search(ln):
            continue
        for w in work:
            if t is None or w is None:
                return ln
            gap = abs(w - t)
            if min(gap, 86400 - gap) <= OFFLINE_WINDOW_S:
                return ln
    return None


@dataclass
class Cause:
    day: dt.date
    at: dt.datetime
    job: str
    name: str  # remedies row name, or "unknown"
    evidence: str
    remedy: str = ""
    run: bool = False  # from a failed or incomplete run (its next ok run closes it)
    type: str = ""  # issue type when the evidence decides it (issues.TYPES)
    also: str = ""  # a grid cell's text that stands for the same failure

    @property
    def key(self) -> str:
        return f"{self.day}:{self.job}:{self.name}:{self.evidence[:60]}"


def _evidence(tail: str) -> str:
    hits = _ERROR_LINE.findall(tail)
    if hits:
        return str(hits[-1]).strip()[:200]
    # a line with no letter or digit (``` fences, ---) says nothing
    lines = [ln.strip() for ln in tail.splitlines() if any(c.isalnum() for c in ln)]
    if lines and _SAYS_OK.search(lines[-1]):
        # a later check passed after the real error (kit-refresh 2026-12-25:
        # "check_test_inventory: OK" after ggshield's "Commit blocked")
        not_ok = [ln for ln in lines if not _SAYS_OK.search(ln)]
        lines = [ln for ln in not_ok if _SAYS_FAILED.search(ln)] or not_ok or lines
    return lines[-1][:200] if lines else "(no output kept)"


def _named(paths: HubPaths, text: str) -> remedies.Remedy | None:
    try:
        return remedies.match(paths, text)
    except ValueError:  # an unreadable remedies.json: built-in rows only
        return next(
            (
                remedies.Remedy(str(r["name"]), str(r["remedy"]))
                for r in remedies.BUILTIN
                if remedies._row_hits(r, text)
            ),
            None,
        )


def failed_runs(paths: HubPaths, runs: list[Run]) -> list[Cause]:
    out = []
    for r in runs:
        if r.status != "failed":
            continue
        found = _named(paths, r.tail) if r.tail else None
        name = found.name if found else (r.remedy or "unknown")
        out.append(
            Cause(
                r.start.date(),
                r.start,
                r.job,
                name,
                _evidence(r.tail),
                found.remedy if found else "",
                run=True,
            )
        )
    return out


TIMEOUT_LOOP_RUNS = 3  # timed-out runs in a row that mean "no progress"
_TIMED_OUT = re.compile(r"\[timed out after (\d+)s\]")


def timeout_loops(paths: HubPaths, runs: list[Run]) -> list[Cause]:
    """A job stopped at its time limit ``TIMEOUT_LOOP_RUNS`` or more runs in
    a row (no ok run between): its work is not going on where it stopped
    (study-sites 2026-12-14: 8 runs killed at 720 s, each redoing a daily
    audit longer than the limit). One cause per streak."""
    row = remedies.named(paths, "timeout-loop")
    out: list[Cause] = []
    streak: dict[str, list[Run]] = {}

    def close(job: str) -> None:
        got = streak.pop(job, [])
        if len(got) < TIMEOUT_LOOP_RUNS:
            return
        last = got[-1]
        limit = _TIMED_OUT.search(last.tail)
        out.append(
            Cause(
                last.start.date(),
                last.start,
                job,
                "timeout-loop",
                f"{len(got)} runs in a row stopped at the time limit"
                + (f" ({limit.group(1)}s)" if limit else "")
                + f", {got[0].start:%Y-%m-%d %H:%M} to {last.start:%H:%M}",
                row.remedy if row else "",
                run=True,
            )
        )

    for r in sorted(runs, key=lambda r: r.start):
        if r.status == "failed" and _TIMED_OUT.search(r.tail or ""):
            streak.setdefault(r.job, []).append(r)
        elif r.status in ("ok", "failed", "incomplete"):
            close(r.job)
    for job in list(streak):
        close(job)
    return out


def _all(paths: HubPaths, text: str) -> list[remedies.Remedy]:
    try:
        return remedies.match_all(paths, text)
    except ValueError:
        return []


def log_blocks(paths: HubPaths, blocks: list[Block]) -> list[Cause]:
    """HTTP 429 loops and false "offline" in any run's log (failed or not)."""
    out = []
    for b in blocks:
        for found in _all(paths, b.body):
            if found.name not in BLOCK_CAUSES:
                continue
            if found.name == "http-429-loop":
                hosts = {h for h in _429_HOST.findall(b.body) if h}
                n = len(re.findall(r"HTTP (?:Error )?429", b.body))
                ev = f"{n} x HTTP 429" + (
                    f" from {', '.join(sorted(hosts)[:3])}" if hosts else ""
                )
            else:
                line = _contradicted(b.body)
                if line is None:
                    continue  # a real outage the run outlasted (Mac asleep)
                ev = f"said `{line.strip()[:90]}` in a run that read pages or pushed"
            out.append(Cause(b.at.date(), b.at, b.job, found.name, ev, found.remedy))
    return out


def dead_hosts(blocks: list[Block]) -> dict[str, set[dt.date]]:
    """Host -> days on which a run logged that it cannot resolve."""
    out: dict[str, set[dt.date]] = {}
    for b in blocks:
        for host in _DEAD.findall(b.body):
            out.setdefault(host, set()).add(b.at.date())
    return out


def dead_domains(paths: HubPaths, blocks: list[Block], min_days: int) -> list[Cause]:
    row = remedies.named(paths, "dead-domain")
    out = []
    for host, days in sorted(dead_hosts(blocks).items()):
        if len(days) < min_days:
            continue
        last = max(b.at for b in blocks if f"sites: {host}: cannot resolve" in b.body)
        out.append(
            Cause(
                last.date(),
                last,
                "study",
                "dead-domain",
                f"{host} did not resolve on {len(days)} day(s)",
                row.remedy if row else "",
            )
        )
    return out


def lock_waits(paths: HubPaths, found: list[Wait]) -> list[Cause]:
    out = []
    for w in found:
        text = w.text()
        row = _named(paths, text)
        out.append(
            Cause(
                w.started.date(),
                w.started,
                w.job,
                row.name if row else "lock-wait",
                text,
                row.remedy if row else "",
            )
        )
    return out


def scan(
    paths: HubPaths,
    runs: list[Run],
    blocks: list[Block],
    found_waits: list[Wait],
    dead_min_days: int,
) -> list[Cause]:
    causes = (
        failed_runs(paths, runs)
        + timeout_loops(paths, runs)
        + lock_waits(paths, found_waits)
        + log_blocks(paths, blocks)
        + dead_domains(paths, blocks, dead_min_days)
    )
    seen: set[str] = set()
    out = []
    for c in sorted(causes, key=lambda c: c.at, reverse=True):
        if c.key not in seen:
            seen.add(c.key)
            out.append(c)
    return out

# SPDX-License-Identifier: Apache-2.0
"""One adapter per queue: read its store, return inbox items (ADR-0109).

Every adapter is read-only and counts exactly what the queue's own command
counts (:data:`SOURCES` names that command). A missing store is an empty
queue; a broken one is reported as an error for that queue only.

``slow`` adapters (doctor, health) take seconds; the session-start hook takes
their items from the cache the last full ``agents inbox`` run wrote.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.agents.inbox.model import (
    DECISION,
    DEFECT,
    IDEA,
    REVIEW,
    STEP,
    Item,
    norm,
    title_key,
)

_STAMP_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")


def age_of(stamp: str, now: float) -> float:
    """Days since ``stamp`` (ISO, with or without zone; 0 when unreadable)."""
    stamp = (stamp or "").strip()
    if not stamp:
        return 0.0
    then: float | None = None
    try:
        then = dt.datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        for fmt in _STAMP_FORMATS:
            try:
                then = time.mktime(time.strptime(stamp[:19], fmt))
                break
            except ValueError:
                continue
    if then is None:
        return 0.0
    return max(0.0, (now - then) / 86400)


def _short(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:8]


# ---- adapters -----------------------------------------------------------------
def todo_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents.todo import list_items

    out = []
    for iid, item in list_items(paths):
        title = str(item.get("title", ""))
        run = str(item.get("command") or "").strip()
        then = f"workgraph agents todo done {iid}"
        command = (
            f"{run}  # then: {then}" if run else f"workgraph agents todo show {iid}"
        )
        out.append(
            Item(
                "todo",
                iid,
                title,
                STEP,
                age_of(str(item.get("created", "")), now),
                command,
                keys=(f"todo:{iid}", title_key(title)),
            )
        )
    return out


def lesson_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents.lessons import list_lessons

    out = []
    for lid, e in list_lessons(paths, "pending"):
        mistake = str(e.get("mistake", ""))
        out.append(
            Item(
                "lessons",
                lid,
                f"[{e.get('component', '')}] {mistake}",
                REVIEW,
                age_of(str(e.get("first_seen", "")), now),
                "workgraph agents lessons review",
                keys=(f"lesson:{lid}", title_key(mistake)),
            )
        )
    return out


def learn_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents.hub import learn_config

    cfg = learn_config.load(paths)
    if not cfg.sources:
        return []
    rows = feature_hooks.load("learn.report").waiting_rows(paths, cfg)
    out = []
    for row in rows:
        sha = str(row["sha"])[:9]
        out.append(
            Item(
                "learn",
                sha,
                f"{row['source']}: {row['subject']}",
                DECISION,
                age_of(str(row.get("date", "")), now),
                f"workgraph agents learn show {sha} --source {row['source']}",
                keys=(f"learn:{row['source']}:{sha}",),
            )
        )
    return out


def work_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents import worklog

    out = []
    for item in worklog.open_items(paths, everywhere=True):
        iid = str(item.get("id", ""))
        title = str(item.get("title", ""))
        blocked = item.get("status") == "blocked"
        why = f" (blocked: {item.get('blocked_reason')})" if blocked else ""
        out.append(
            Item(
                "work",
                iid,
                f"[{item.get('project', '')}] {title}{why}",
                STEP if blocked else REVIEW,
                age_of(str(item.get("updated") or item.get("created") or ""), now),
                f"workgraph agents work claim {iid}",
                keys=(f"work:{iid}", title_key(title)),
            )
        )
    return out


def evolve_items(paths: HubPaths, now: float) -> list[Item]:
    rows = feature_hooks.load("evolve.report").waiting_items(paths)
    out = []
    for row in rows:
        prio = IDEA if row["kind"] == "idea" else DEFECT
        out.append(
            Item(
                "evolve",
                str(row["id"]),
                str(row["title"]),
                prio,
                age_of(str(row.get("created", "")), now),
                str(row["command"]),
                keys=(title_key(str(row["title"])),),
            )
        )
    return out


def doctor_key(area: str, message: str) -> str:
    return f"doctor:{area}:{norm(message)}"


def doctor_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents.doctor import run_doctor

    del now
    out = []
    for f in run_doctor(paths):
        if f.level not in ("error", "warn"):
            continue
        out.append(
            Item(
                "doctor",
                f"{f.area}:{_short(f.message)}",
                f"[{f.area}] {f.message}",
                DEFECT if f.level == "error" else REVIEW,
                0.0,
                f.fix or "workgraph agents doctor",
                keys=(doctor_key(f.area, f.message),),
            )
        )
    return out


HEALTH_WINDOW_DAYS = 14  # `agents health status` default
_HEALTH_PRIORITY = {"defect": DEFECT, "decision": DECISION, "environment": STEP}
# health raises doctor findings as issues (one per doctor area, "(+N more)")
_FROM_DOCTOR = {"doctor-error": DEFECT, "doctor-warn": REVIEW}
_MORE = re.compile(r" \(\+\d+ more\)$")


def health_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents.health import status as health_status

    st = health_status.build(paths, days=HEALTH_WINDOW_DAYS)
    out = []
    for f in st.active():
        kind = st.type(f)
        command = (
            f"workgraph agents health brief {f.id}"
            if kind == "defect"
            else f"workgraph agents health status {f.feature}"
        )
        prio = _HEALTH_PRIORITY.get(kind, DEFECT)
        keys: tuple[str, ...] = ()
        if f.name in _FROM_DOCTOR:  # the doctor's own finding, at the doctor's level
            prio = _FROM_DOCTOR[f.name]
            keys = (doctor_key(f.feature, _MORE.sub("", f.text)),)
        out.append(
            Item(
                "health",
                f.id,
                f"{f.feature}: {f.name}: {f.text}",
                prio,
                max(0.0, (now - f.first.timestamp()) / 86400),
                command,
                keys=keys,
            )
        )
    return out


def job_items(paths: HubPaths, now: float) -> list[Item]:
    from workgraph.agents.schedule.model import failing, load_jobs, load_state

    state, jobs = load_state(paths), load_jobs(paths)
    out = []
    for name in sorted(jobs):
        js = state["jobs"].get(name, {})
        if not failing(jobs[name], js):
            continue
        start = str(js.get("last_start", ""))
        out.append(
            Item(
                "jobs",
                name,
                f"job {name} failed at {start} (exit {js.get('last_exit')})",
                DEFECT,
                age_of(start, now),
                f"workgraph agents schedule status {name}",
                keys=(f"job:{name}",),
            )
        )
    return out


def digest_path(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "feedback-digest.md"


_FEEDBACK_TOP = re.compile(r"^\d+\. `([^`]+)` (.*)$", re.M)
_FEEDBACK_ESC = re.compile(r"^- lesson `([^`]+)`(.*)$", re.M)
_LESSON_REF = re.compile(r"\blesson ([0-9a-f]{8,12})\b")
_DIGEST_DATE = re.compile(r"^# Feedback digest \((\d{4}-\d{2}-\d{2})\)", re.M)


def feedback_items(paths: HubPaths, now: float) -> list[Item]:
    """The digest's "for a human" lines and changes that did not hold: what
    ``feedback.session_line`` counts."""
    path = digest_path(paths)
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    date = _DIGEST_DATE.search(text)
    age = age_of(date.group(1), now) if date else 0.0
    out = []
    for target, rest in _FEEDBACK_TOP.findall(text):
        ref = _LESSON_REF.search(rest)
        out.append(
            Item(
                "feedback",
                target,
                f"{target} {rest}".strip(),
                DECISION,
                age,
                "workgraph agents feedback top",
                keys=(f"lesson:{ref.group(1)}" if ref else "",),
            )
        )
    for lid, rest in _FEEDBACK_ESC.findall(text):
        out.append(
            Item(
                "feedback",
                f"held:{lid}",
                f"change for lesson {lid} did not hold{rest}",
                DEFECT,
                age,
                "workgraph agents feedback status",
                keys=(f"lesson:{lid}",),
            )
        )
    return out


# ---- the hub review file --------------------------------------------------------
def review_file(paths: HubPaths) -> Path:
    """``review.review_path`` (not imported: review imports the inbox)."""
    return paths.agents_dir / "pending" / "hub-review.md"


_REVIEW_TOTAL = re.compile(r"\. (\d+) item\(s\)\.")
_TICK = re.compile(r"`([^`]+)`")
_DOCTOR_LINE = re.compile(r"^(error|warn) \[([^\]]+)\] (.*?)(?: -> `.*`)?$")
_JOB_LINE = re.compile(r"^job (\S+?):? ")
_DAYS_OLD = re.compile(r"\((\d+) days old\)")
REVIEW_TOP = "Top 5 by impact and age"
_REVIEW_SECTIONS: dict[str, tuple[int, str]] = {
    # section -> (priority, merge-key prefix of its first back-ticked id)
    "Steps waiting for the developer": (STEP, "todo"),
    "Lessons waiting for review": (REVIEW, "lesson"),
    "Blocked or stale work items": (REVIEW, "work"),
    "Scheduled jobs that failed or found gaps": (DEFECT, ""),
    "Secret files too open": (DEFECT, ""),
    "Clients to restart": (STEP, ""),
    "Backup": (STEP, ""),
}


def review_total(text: str) -> int:
    match = _REVIEW_TOTAL.search(text)
    return int(match.group(1)) if match else 0


def _review_item(section: str, line: str, age: float) -> Item:
    prio, prefix = _REVIEW_SECTIONS.get(section, (REVIEW, ""))
    head, _, tail = line.partition(" -> ")
    ticks = _TICK.findall(tail)
    command = ticks[-1] if ticks else "workgraph agents review"
    first = _TICK.match(line)
    keys: tuple[str, ...] = ()
    iid = _short(f"{section}|{line}")
    if prefix and first:
        iid = first.group(1)
        keys = (f"{prefix}:{iid}",)
        if prefix == "work" and "blocked:" in line:
            prio = STEP
    elif section == "Doctor findings":
        m = _DOCTOR_LINE.match(line)
        if m:
            prio = DEFECT if m.group(1) == "error" else REVIEW
            keys = (doctor_key(m.group(2), m.group(3)),)
    elif section.startswith("Scheduled jobs"):
        m = _JOB_LINE.match(line)
        if m and " failed at " in line:
            keys = (f"job:{m.group(1)}",)
    days = _DAYS_OLD.search(line)
    return Item(
        "hub-review",
        iid,
        f"{section}: {head.strip()}",
        prio,
        max(age, float(days.group(1)) if days else 0.0),
        command,
        keys=keys,
    )


def review_items(paths: HubPaths, now: float) -> list[Item]:
    """Every line of ``hub-review.md`` but its top 5 (the header's total)."""
    path = review_file(paths)
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    age = max(0.0, (now - path.stat().st_mtime) / 86400)
    out, section = [], ""
    for raw in text.splitlines():
        if raw.startswith("## "):
            section = re.sub(r" \(\d+\)$", "", raw[3:]).strip()
            continue
        if not raw.startswith("- ") or section in ("", REVIEW_TOP):
            continue
        line = raw[2:].strip()
        if line == "nothing":
            continue
        out.append(_review_item(section, line, age))
    return out


# ---- registry ---------------------------------------------------------------------
@dataclass(frozen=True)
class Source:
    name: str
    read: Callable[[HubPaths, float], list[Item]]
    own_command: str  # the queue's own command; its count must equal ours
    slow: bool = False


SOURCES: tuple[Source, ...] = (
    Source("health", health_items, "workgraph agents health status --json", slow=True),
    Source("jobs", job_items, "workgraph agents schedule status"),
    Source("evolve", evolve_items, "workgraph agents evolve status"),
    Source("feedback", feedback_items, "~/.agents/pending/feedback-digest.md"),
    Source("learn", learn_items, "workgraph agents learn status --json"),
    Source("todo", todo_items, "workgraph agents todo list"),
    Source("work", work_items, "workgraph agents work list --everywhere"),
    Source("lessons", lesson_items, "workgraph agents lessons list"),
    Source("doctor", doctor_items, "workgraph agents doctor --json", slow=True),
    Source("hub-review", review_items, "~/.agents/pending/hub-review.md"),
)
NAMES = tuple(s.name for s in SOURCES)
# a hub-review line names an item of one of these queues; when that queue was
# read (live or from the cache) and no longer has it, the line is stale
STALE_PREFIX: dict[str, str] = {
    "todo:": "todo",
    "lesson:": "lessons",
    "work:": "work",
    "doctor:": "doctor",
    "job:": "jobs",
}


@dataclass
class Read:
    """What one adapter gave: items, or the error that stopped it."""

    name: str
    items: list[Item]
    error: str = ""
    cached_at: str = ""  # set when the items come from the cache

    @property
    def count(self) -> int | None:
        return None if self.error else len(self.items)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "count": self.count,
            "error": self.error,
            "cached_at": self.cached_at,
        }


# what reading a missing, broken or half-written store raises (json, git,
# dataclass fields, a feature hook that is gone)
BROKEN: tuple[type[BaseException], ...] = (
    OSError,
    ValueError,
    LookupError,
    TypeError,
    AttributeError,
    RuntimeError,
    ImportError,
    subprocess.SubprocessError,
)


def read_one(source: Source, paths: HubPaths, now: float) -> Read:
    try:
        return Read(source.name, source.read(paths, now))
    except BROKEN as exc:  # a broken store must never hide the other queues
        return Read(source.name, [], error=f"{type(exc).__name__}: {exc}"[:300])

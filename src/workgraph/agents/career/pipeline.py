# SPDX-License-Identifier: Apache-2.0
"""Application pipeline (plan v5 G8.1): ``~/.agents/career/pipeline.json``.

Stages: lead, applied, screen, loop, offer, closed. Each job keeps its URL,
company, dates, notes, the next action and when it is due. ``career leads
promote`` adds a job at ``lead``; ``career jobs`` moves it along.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from workgraph.agents.career.store import (
    career_dir,
    now_iso,
    read_obj,
    short_id,
    write_obj,
)
from workgraph.agents.context import HubPaths

STAGES = ("lead", "applied", "screen", "loop", "offer", "closed")


def pipeline_path(paths: HubPaths) -> Path:
    return career_dir(paths) / "pipeline.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(pipeline_path(paths))
    jobs = data.get("jobs")
    data["jobs"] = (
        [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []
    )
    return data


def save(paths: HubPaths, data: dict[str, Any]) -> None:
    write_obj(pipeline_path(paths), data)


def find(data: dict[str, Any], jid: str) -> dict[str, Any]:
    hits = [j for j in data["jobs"] if str(j.get("id", "")).startswith(jid)]
    if len(hits) != 1:
        raise ValueError(
            f"{'no' if not hits else 'more than one'} job matches {jid!r} "
            "(`career jobs list`)"
        )
    job: dict[str, Any] = hits[0]
    return job


def add(
    paths: HubPaths,
    *,
    title: str,
    company: str,
    url: str = "",
    source: str = "",
    lead_id: str = "",
    stage: str = "lead",
    next_action: str = "",
    due: str = "",
) -> tuple[dict[str, Any], bool]:
    """(job, created). The same URL or lead id is never added twice."""
    if stage not in STAGES:
        raise ValueError(f"stage {stage!r}: one of {', '.join(STAGES)}")
    if not title.strip() or not company.strip():
        raise ValueError("a job needs --title and --company")
    if due:
        dt.date.fromisoformat(due)
    data = load(paths)
    for j in data["jobs"]:
        if (url and j.get("url") == url) or (lead_id and j.get("lead") == lead_id):
            return j, False
    now = now_iso()
    job = {
        "id": short_id(company.lower(), title.lower(), url),
        "title": title.strip(),
        "company": company.strip(),
        "url": url,
        "source": source,
        "lead": lead_id,
        "stage": stage,
        "created": now,
        "updated": now,
        "history": [{"stage": stage, "at": now}],
        "notes": [],
        "next_action": next_action,
        "due": due,
    }
    data["jobs"].append(job)
    save(paths, data)
    return job, True


def move(
    paths: HubPaths,
    jid: str,
    stage: str,
    next_action: str | None = None,
    due: str | None = None,
) -> dict[str, Any]:
    if stage not in STAGES:
        raise ValueError(f"stage {stage!r}: one of {', '.join(STAGES)}")
    data = load(paths)
    job = find(data, jid)
    now = now_iso()
    job["stage"], job["updated"] = stage, now
    job.setdefault("history", []).append({"stage": stage, "at": now})
    if next_action is not None:
        job["next_action"] = next_action
    if due is not None:
        if due:
            dt.date.fromisoformat(due)
        job["due"] = due
    save(paths, data)
    return job


def note(paths: HubPaths, jid: str, text: str) -> dict[str, Any]:
    data = load(paths)
    job = find(data, jid)
    job.setdefault("notes", []).append({"at": now_iso(), "text": text})
    job["updated"] = now_iso()
    save(paths, data)
    return job


def due(paths: HubPaths, today: dt.date) -> list[dict[str, Any]]:
    """Open jobs whose next action is due today or earlier."""
    out = []
    for j in load(paths)["jobs"]:
        if j.get("stage") == "closed" or not j.get("due"):
            continue
        try:
            if dt.date.fromisoformat(str(j["due"])) <= today:
                out.append(j)
        except ValueError:
            continue
    return out


def funnel(paths: HubPaths) -> dict[str, int]:
    """How many jobs ever reached each stage (from history)."""
    counts: dict[str, int] = dict.fromkeys(STAGES, 0)
    for j in load(paths)["jobs"]:
        for stage in {h.get("stage") for h in j.get("history") or []}:
            if stage in counts:
                counts[stage] += 1
    return counts

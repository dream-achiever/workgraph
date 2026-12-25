# SPDX-License-Identifier: Apache-2.0
"""The output contract of every job workgraph itself offers (ADR-0104).

Keyed by job name and used only for a job whose first step runs
``workgraph`` (a personal job that shares a name keeps its own ``writes``).
A ``writes`` entry the developer gave as a contract (a dict) wins over this
table; plain paths stored by an older install are replaced by it.

Windows count from the end of the run that wrote the output (the runner
checks right after a run; ``schedule status`` checks against the last run),
so a weekday-only job never looks stale on a Sunday. An output a job writes
only when something changed is held to "exists" (and "is JSON"), never to an
age: its liveness is health's job (never-ran, stopped).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.schedule.contract import Broken, Output, parse_all, verify
from workgraph.agents.schedule.model import Job

A = "~/.agents"
_STUDY_CHECK = "workgraph.agents.study.complete:due_pack"
_LEADS_CHECK = "workgraph.agents.career.complete:leads_run"
_RERANKER_CHECK = "workgraph.agents.localmodels.reranker:contract"

BUILTIN: dict[str, list[str | dict[str, Any]]] = {
    # the tick starts a background writer and returns: the proof is that the
    # latest study day that is due has its pack (pack.json + study.pdf)
    "study": [{"path": f"{A}/study", "check": _STUDY_CHECK}],
    # posts the day's cards only while the screen is locked: no file of its
    # own; the study folder it reads must be there
    "study-lock": [f"{A}/study"],
    "study-repair": [{"path": f"{A}/study/packs/*/pack.json", "json": True}],
    "study-sites": [
        {
            "path": f"{A}/study/siteindex/doctor/latest.md",
            "fresh_within": "2h",
            "min_bytes": 1,
        },
    ],
    "study-sites-alive": [
        {"path": f"{A}/study/siteindex/heal.md", "fresh_within": "2h", "min_bytes": 1},
        {
            "path": f"{A}/study/siteindex/alive.json",
            "fresh_within": "26h",
            "json": True,
        },
    ],
    "study-sites-status": [
        {
            "path": f"{A}/study/siteindex/doctor/latest.md",
            "fresh_within": "26h",
            "min_bytes": 1,
        },
    ],
    "study-talks": [{"path": f"{A}/study/talks-queue.json", "json": True}],
    # brag drafts (0-3) only from new evidence: the folder must be there
    "career": [f"{A}/career"],
    "career-leads": [
        {
            "path": f"{A}/career/leads/20??-??-??.json",
            "fresh_within": "2h",
            "json": True,
            "check": _LEADS_CHECK,
        },
        {
            "path": f"{A}/career/leads/20??-??-??.md",
            "fresh_within": "2h",
            "min_bytes": 1,
        },
    ],
    "career-leads-fresh": [f"{A}/career/leads"],
    # the apply queue (ADR-0106): each run stamps queue.json, drafts or not
    "career-leads-prepare": [
        {"path": f"{A}/career/leads/queue.json", "fresh_within": "2h", "json": True}
    ],
    "career-coding": [{"path": f"{A}/career/coding/state.json", "json": True}],
    "career-presence": [
        {
            "path": f"{A}/career/presence/README.preview.md",
            "fresh_within": "2h",
            "min_bytes": 1,
        },
    ],
    "health": [
        {"path": f"{A}/pending/health.md", "fresh_within": "2h", "min_bytes": 1},
        {"path": f"{A}/health/issues.json", "fresh_within": "2h", "json": True},
    ],
    "health-watch": [
        {
            "path": f"{A}/pending/health-periods.md",
            "fresh_within": "2h",
            "min_bytes": 1,
        },
        {"path": f"{A}/health/watch.json", "fresh_within": "2h", "json": True},
    ],
    # brief.md only when a slot is due; its state on every run
    "brief": [
        {"path": f"{A}/brief/state.json", "fresh_within": "2h", "json": True},
        f"{A}/pending/brief.md",
    ],
    "learn": [{"path": f"{A}/pending/learn.md", "fresh_within": "2h", "min_bytes": 1}],
    "evolve": [
        {"path": f"{A}/evolve/reports/latest.md", "fresh_within": "3h", "min_bytes": 1},
        {"path": f"{A}/evolve/runs/*.json", "fresh_within": "3h", "json": True},
    ],
    "improve-metrics": [f"{A}/improve/metrics.jsonl"],
    "office-queue": [{"path": f"{A}/office-queue.json", "json": True}],
    "runtime-bench": [
        {
            "path": f"{A}/models/runtime-bench/latest.md",
            "fresh_within": "3h",
            "min_bytes": 1,
        },
    ],
    # parks only when a skill went unused: the folder it works on must be there
    "skills-park": [f"{A}/skills"],
    "components-revalidate": [
        {"path": f"{A}/pending/components-stale.md", "fresh_within": "2h"},
    ],
    "feedback-loop": [
        {"path": f"{A}/pending/feedback-digest.md", "fresh_within": "2h"},
    ],
    "reranker": [{"path": "~/Library/LaunchAgents", "check": _RERANKER_CHECK}],
}


def workgraph_job(job: Job) -> bool:
    """The job runs workgraph itself (not a personal script)."""
    return (
        bool(job.steps)
        and bool(job.steps[0].argv)
        and (job.steps[0].argv[0] == "workgraph")
    )


def outputs(job: Job) -> list[Output]:
    """The contract the runner and ``schedule status`` hold ``job`` to."""
    own = parse_all(job.writes)
    if any(not o.plain for o in own):
        return own  # the developer's own contract wins
    if workgraph_job(job) and job.name in BUILTIN:
        return parse_all(BUILTIN[job.name])
    return own


def broken_since_last_run(
    job: Job, js: dict[str, Any], *, home: Path | None = None
) -> list[Broken] | None:
    """The job's outputs checked against its last run (read-only): a window
    counts from that run's end, so a weekday job is not stale on Sunday.
    ``None`` when there is nothing to check (no contract, or never ran).
    ``schedule status`` and the daily health both use it, so they agree."""
    outs = outputs(job)
    when = js.get("last_end") or js.get("last_success") or js.get("last_start")
    if not outs or not when:
        return None
    return verify(outs, clock.parse(str(when)), home=home)

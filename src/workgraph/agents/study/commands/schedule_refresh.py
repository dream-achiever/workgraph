"""Keep the installed study jobs in step with the installed workgraph.

``study schedule install`` writes the study jobs into ``~/.agents/schedule.json``
once. A new version that changes a job (a longer time limit, a new trigger)
did not reach that file until someone ran the command again: the site index
job kept its old 720 s limit after the code moved to 900 s, and was stopped
at 720 s (2026-12-14). ``refresh`` rewrites only the study jobs that are
already installed and differ from the code; it never adds or removes a job
and keeps each job's on/off switch. ``agents sync`` calls it, so every
install path (git hook, update checker, pip/uv upgrade) is covered.
"""

from __future__ import annotations

from typing import Any

from workgraph.agents.context import HubPaths


def wanted(paths: HubPaths) -> dict[str, Any]:
    """The study jobs as this version of workgraph defines them, by name."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.commands import cli
    from workgraph.agents.study.siteindex import run as siteindex_run
    from workgraph.agents.study.videos import talks_discover

    cfg = cfgmod.load(paths)
    jobs = [
        cli.study_job(cfg),
        cli.repair_job(),
        siteindex_run.schedule_job(),
        siteindex_run.alive_job(),
        talks_discover.schedule_job(),
    ]
    return {j.name: j for j in jobs}


def refresh(paths: HubPaths, dry_run: bool = False) -> list[str]:
    """Rewrite installed study jobs whose stored definition differs from the
    code; return their names. Nothing happens when the study job is not
    installed (``study schedule`` never ran, or it was removed)."""
    from workgraph.agents.schedule.model import load_jobs, save_jobs
    from workgraph.agents.study.commands import cli

    jobs = load_jobs(paths)
    if cli.JOB not in jobs:
        return []
    changed = []
    for name, job in wanted(paths).items():
        have = jobs.get(name)
        if have is None:
            continue  # not installed (turned off in config, or removed): leave it
        job.enabled = have.enabled  # the developer's on/off switch wins
        if job.to_json() != have.to_json():
            job.validate()
            jobs[name] = job
            changed.append(name)
    if changed and not dry_run:
        save_jobs(paths, jobs)
    return changed


def sync_jobs(ctx: Any) -> None:
    """``agents sync`` step: refresh the study jobs (never fails the sync)."""
    try:
        names = refresh(ctx.paths, dry_run=ctx.dry_run)
    except (OSError, ValueError, KeyError, ImportError) as exc:
        ctx.warn(f"study jobs not refreshed: {exc}")
        return
    if names:
        ctx.log(f"study jobs refreshed from this version: {', '.join(names)}")

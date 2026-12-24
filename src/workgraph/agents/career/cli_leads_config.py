# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads``: settings and schedule.

``sources``, ``stats``, ``config``, ``schedule`` and the job definitions.

Split out of :mod:`workgraph.agents.career.cli_leads` with no change in
behaviour; ``cli_leads`` still exposes every name. Shared helpers are read
through ``base`` (that module) at call time, so a test that replaces one
there still reaches this code.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import boards as board_state
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import queue as queuemod
from workgraph.agents.career.leads import (
    rank,
    resumes,
    runner,
    serve,
    sources,
)
from workgraph.agents.career.store import read_obj, read_rows
from workgraph.agents.context import HubPaths


def _sources(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    # bookmarked company boards are sources too (before 2026-12-19 `--off` of
    # one was refused as unknown and the list left them out)
    every = sources.all_sources(cfg, base.bookmarked_boards(paths, cfg))
    known = {s.name for s in every}
    rows = board_state.load(paths)
    for name in args.recheck:
        if name not in rows:
            raise ValueError(f"{name!r} is not a board marked not found")
        rows.pop(name)
        board_state.save(paths, rows)
        print(f"{name}: asked again on the next `career leads run`")
    changed = False
    for name, on in [(n, True) for n in args.on] + [(n, False) for n in args.off]:
        if name not in known:
            raise ValueError(f"no source {name!r}; see `career leads sources`")
        cfg.sources[name] = on
        changed = True
    if changed:
        lcfg.save(paths, cfg)
    status = runner.load_day(paths).get("status") or {}
    for s in every:
        on = cfg.sources.get(s.name, True)
        tag = " AI" if s.ai else ""
        print(
            f"{'on ' if on else 'off'}  {s.name:24} {s.kind:13} "
            f"{status.get(s.name, '-')}{tag}"
        )
    return 0


def _stats(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    folder = lcfg.leads_dir(paths)
    files = (
        sorted(folder.glob("????-??-??.json"))[-max(1, args.days) :]
        if folder.is_dir()
        else []
    )
    kept: Counter[str] = Counter()
    new: Counter[str] = Counter()
    labels: dict[str, str] = {}
    for f in files:
        data = read_obj(f)
        ids = set(data.get("new_ids") or [])
        for raw in data.get("leads") or []:
            kept[raw.get("source", "?")] += 1
            labels[raw.get("id", "")] = raw.get("source", "?")
            if raw.get("id") in ids:
                new[raw.get("source", "?")] += 1
    votes = read_rows(runner.votes_path(paths))
    up: Counter[str] = Counter()
    down: Counter[str] = Counter()
    for v in votes:
        (up if int(v.get("vote") or 0) > 0 else down)[
            labels.get(str(v.get("id")), "?")
        ] += 1
    promoted: Counter[str] = Counter(
        j.get("source") or "manual" for j in pipeline.load(paths)["jobs"]
    )
    print(f"last {len(files)} run(s)")
    print(f"{'source':24} {'kept':>6} {'new':>5} {'up':>4} {'down':>5} {'promoted':>9}")
    for s in sorted(set(kept) | set(promoted), key=lambda k: -new[k]):
        print(f"{s:24} {kept[s]:6} {new[s]:5} {up[s]:4} {down[s]:5} {promoted[s]:9}")
    funnel = pipeline.funnel(paths)
    print("pipeline: " + " → ".join(f"{k} {v}" for k, v in funnel.items()))
    return 0


def resume_skills(path: Path) -> list[str]:
    """Skill names from ``keywords.toml`` found in a résumé (its text is not kept)."""
    return resumes.find_terms(resumes.read_text(path), list(rank.words()["skills"]))


def _config(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    changed = False

    def setv(key: str, value: Any) -> None:
        nonlocal changed
        if value is not None:
            setattr(cfg, key, value)
            changed = True

    setv("window", args.window)
    setv("tz", args.tz)
    setv("min_overlap_hours", args.min_overlap)
    setv("country", args.country)
    setv("min_hourly_usd", args.min_hourly_usd)
    setv("at", args.at)
    setv("sort", args.sort)
    setv("tailor_dir", args.tailor_dir)
    if getattr(args, "days", None) is not None:
        from workgraph.agents.hub.study_config import parse_days

        days = parse_days(args.days)
        setv("days", [] if len(days) == 7 else days)
    setv("port", args.port)
    if args.search_provider is not None:
        cfg.search.provider = (
            "" if args.search_provider == "off" else args.search_provider
        )
        changed = True
    for flag, key in (
        ("search_key", "key"),
        ("search_cx", "cx"),
        ("search_per_day", "per_day"),
    ):
        if getattr(args, flag) is not None:
            setattr(cfg.search, key, getattr(args, flag))
            changed = True
    if args.chrome_profile is not None:
        if args.chrome_profile:
            serve.chrome_profile_dir(paths.home, args.chrome_profile)  # must exist
        setv("chrome_profile", args.chrome_profile)
    setv("max_per_day", args.max_per_day)
    setv("max_age_days", args.max_age_days)
    setv("fresh_minutes", args.fresh_minutes)
    setv("fresh_every_minutes", args.fresh_every_minutes)
    setv("queue_size", getattr(args, "queue_size", None))
    if args.site_queries is not None:
        queries = [q.strip() for q in args.site_queries.split(",") if q.strip()]
        setv("site_queries", queries)
    if args.types is not None:
        setv("types", [t.strip() for t in args.types.split(",") if t.strip()])
    for flag, key in (
        ("keep_unknown_type", "keep_unknown_type"),
        ("notify", "notify"),
        ("model", "use_model"),
        ("tailor", "tailor"),
        ("any_hours", "any_hours"),
        ("company_boards_any_age", "company_boards_any_age"),
        ("site_links", "site_links"),
        ("bookmark_boards", "bookmark_boards"),
        ("auto_source_off", "auto_source_off"),
        ("autofill", "autofill"),
        ("fresh_hold_during_study", "fresh_hold_during_study"),
    ):
        value = getattr(args, flag, None)
        if value:
            setv(key, value == "on")
    windows = getattr(args, "fresh_study_window", None)
    if windows is not None:
        setv("fresh_study_windows", [w.strip() for w in windows if w.strip()])

    def edit(key: str, add: list[str], remove: list[str], lower: bool = False) -> None:
        nonlocal changed
        items: list[str] = getattr(cfg, key)
        for a in add:
            a = a.strip().lower() if lower else a.strip()
            if a and a not in items:
                items.append(a)
                changed = True
        for r in remove:
            r = r.strip().lower() if lower else r.strip()
            if r in items:
                items.remove(r)
                changed = True

    edit("regions", args.add_region, args.remove_region)
    edit("skills", args.add_skill, args.remove_skill, lower=True)
    edit("include", args.include, [])
    edit("exclude", args.exclude, [])
    if getattr(args, "languages", None) is not None:
        cfg.languages = [
            v.strip().lower() for v in args.languages.split(",") if v.strip()
        ]
        changed = True
    edit("companies", args.add_company, args.remove_company)
    if args.goal is not None:
        cfg.goal.mode = args.goal
        changed = True
    if getattr(args, "goal_contracts", None):
        cfg.goal.contracts = args.goal_contracts == "on"
        changed = True
    for flag, key in (
        ("goal_roles", "roles"),
        ("goal_levels", "levels"),
        ("goal_skip_roles", "skip_roles"),
    ):
        value = getattr(args, flag, None)
        if value is not None:
            items = [v.strip().lower() for v in value.split(",") if v.strip()]
            setattr(cfg.goal, key, items)
            changed = True
    for a in args.add_goal_company:
        if a.strip() and a.strip() not in cfg.goal.companies:
            cfg.goal.companies.append(a.strip())
            changed = True
    for r in args.remove_goal_company:
        if r.strip() in cfg.goal.companies:
            cfg.goal.companies.remove(r.strip())
            changed = True
    if args.skills_from_resume:
        found = base.resume_skills(Path(args.skills_from_resume).expanduser())
        edit("skills", found, [], lower=True)
        print(
            f"found {len(found)} skill(s) in the résumé: {', '.join(found) or 'none'}"
        )
    if changed:
        lcfg.save(paths, cfg)
        print(f"saved {lcfg.config_path(paths)}")
    print(lcfg.dumps(cfg))
    return 0


def leads_job(cfg: lcfg.LeadsConfig) -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=base.JOB,
        steps=[
            Step(
                [
                    "workgraph",
                    "agents",
                    "career",
                    "leads",
                    "run",
                    "--notify",
                    "--quiet",
                ],
                2400,
            )
        ],
        at=[cfg.at],  # once a day; a missed time runs on wake the same day
        days=list(cfg.days),
        requires=["network"],
        once_per_day_after_success=True,
        quiet_hours=True,  # never a catch-up run in work hours
        notify="failure",
        writes=["~/.agents/career"],
        # ranks with local models: waits for the model hours, unless you work at
        # any hour; then it runs on time, rules only while the hours are closed
        models=not cfg.any_hours,
    )


def fresh_job(cfg: lcfg.LeadsConfig) -> Any:
    """The frequent "just posted" job: rules only, cheap boards, no model."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=base.FRESH_JOB,
        steps=[
            Step(
                [
                    "workgraph",
                    "agents",
                    "career",
                    "leads",
                    "fresh",
                    "--notify",
                    "--quiet",
                ],
                600,
            )
        ],
        every_minutes=cfg.fresh_every_minutes,
        days=list(cfg.days),
        requires=["network"],
        notify="failure",
        writes=["~/.agents/career"],
        # its own lane: a just-posted job is worth applying to in minutes, so
        # it must not wait behind a long main-lane job (on 2026-12-19 a tick
        # busy since 09:50 held it at "never ran"); rules only, no model
        lane=base.FRESH_LANE,
    )


def prepare_job(cfg: lcfg.LeadsConfig) -> Any:
    """The apply queue's drafting job (ADR-0106): local models, so it starts
    only inside the model hours; hourly, to finish what the daily run left."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=base.PREPARE_JOB,
        steps=[
            Step(
                [
                    "workgraph",
                    "agents",
                    "career",
                    "leads",
                    "prepare",
                    "--scheduled",
                    "--quiet",
                ],
                2400,
            )
        ],
        every_minutes=queuemod.PREPARE_EVERY_MINUTES,
        days=list(cfg.days),
        requires=["network", "memory"],
        notify="failure",
        writes=["~/.agents/career"],
        models=True,
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = base.leads_job(cfg)
    if args.action == "print":
        print(json.dumps(job.to_json(), indent=2))
        if cfg.fresh_minutes:
            print(json.dumps(base.fresh_job(cfg).to_json(), indent=2))
        if cfg.queue_size:
            print(json.dumps(base.prepare_job(cfg).to_json(), indent=2))
        return 0
    jobs = load_jobs(paths)
    if args.action == "remove":
        jobs.pop(base.JOB, None)
        jobs.pop(base.FRESH_JOB, None)
        jobs.pop(base.PREPARE_JOB, None)
        save_jobs(paths, jobs)
        print(f"removed job {base.JOB} (and {base.FRESH_JOB}, {base.PREPARE_JOB})")
        return 0
    job.validate()
    jobs[base.JOB] = job
    if cfg.fresh_minutes:
        fj = base.fresh_job(cfg)
        fj.validate()
        jobs[base.FRESH_JOB] = fj
    else:
        jobs.pop(base.FRESH_JOB, None)  # just posted turned off
    if cfg.queue_size:
        pj = base.prepare_job(cfg)
        pj.validate()
        jobs[base.PREPARE_JOB] = pj
    else:
        jobs.pop(base.PREPARE_JOB, None)  # the apply queue turned off
    save_jobs(paths, jobs)
    when = ",".join(cfg.days) if cfg.days else "daily"
    print(f"added job {base.JOB}: {when} at {cfg.at} (missed: on wake the same day)")
    if cfg.fresh_minutes:
        print(f"added job {base.FRESH_JOB}: every {cfg.fresh_every_minutes} min")
    if cfg.queue_size:
        print(
            f"added job {base.PREPARE_JOB}: every {queuemod.PREPARE_EVERY_MINUTES} min "
            "inside the model hours (drafts for the apply queue)"
        )
    return 0


# at the end: either module may be imported first (no partial-import error)
from workgraph.agents.career import cli_leads as base  # noqa: E402

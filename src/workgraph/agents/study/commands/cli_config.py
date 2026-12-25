# SPDX-License-Identifier: Apache-2.0
"""The study config (settings) command: show or change study settings, quiet hours
and pack-writing window.

Split out of :mod:`workgraph.agents.study.cli_manage` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import curriculum
from workgraph.agents.study import config as cfgmod


def _quiet_off_date(text: str, today: dt.date | None = None) -> str:
    text = text.strip().lower()
    if text in ("clear", "none", "off", ""):
        return ""
    today = today or clock.today()
    day = today if text == "today" else dt.date.fromisoformat(text)
    if day < today:
        raise ValueError(f"--quiet-off {text}: that day has passed")
    return day.isoformat()


def _config(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    changed = False
    if args.roles:
        known = curriculum.load_roles(paths)
        roles = [r.strip() for r in args.roles.split(",") if r.strip()]
        bad = [r for r in roles if r not in known]
        if bad:
            raise ValueError(f"unknown role(s) {bad}; known: {sorted(known)}")
        cfg.roles, changed = roles, True
    for attr, val in (("quiet_from", args.quiet_from), ("quiet_to", args.quiet_to)):
        if val:
            setattr(cfg, attr, val)
            changed = True
    if getattr(args, "prepare", None) is not None:
        text = args.prepare.strip().lower()
        if text in ("off", "none", ""):
            cfg.prepare_from = cfg.prepare_to = ""
        else:
            a, sep, b = text.partition("-")
            if not sep:
                print("--prepare: HH:MM-HH:MM or off", file=sys.stderr)
                return 2
            cfg.prepare_from, cfg.prepare_to = a.strip(), b.strip()
        cfg.validate()
        changed = True
    if getattr(args, "prepare_days", None) is not None:
        cfg.prepare_days, changed = cfgmod.parse_days(args.prepare_days), True
    if args.quiet_days is not None:
        cfg.quiet_days, changed = cfgmod.parse_days(args.quiet_days), True
    if args.quiet_off is not None:
        cfg.quiet_off_until, changed = _quiet_off_date(args.quiet_off), True
    for attr, val in (
        ("questions", args.questions),
        ("rotate_minutes", args.rotate_minutes),
        ("budget_minutes", args.budget_minutes),
        ("revise_rounds", args.revise_rounds),
    ):
        if val is not None:
            setattr(cfg, attr, val)
            changed = True
    if args.auto_eval:
        cfg.auto_eval, changed = args.auto_eval == "on", True
    if args.refs:
        cfg.refs_online, changed = args.refs == "on", True
    if getattr(args, "sites_catalog", None):
        cfg.sites_catalog, changed = args.sites_catalog == "on", True
    if getattr(args, "sites_auto", None):
        cfg.sites_auto, changed = args.sites_auto == "on", True
    if getattr(args, "site_pages_per_day", None) is not None:
        cfg.site_pages_per_day, changed = max(0, args.site_pages_per_day), True
    if getattr(args, "site_parallel_sites", None) is not None:
        n = min(6, max(1, args.site_parallel_sites))
        cfg.site_parallel_sites, changed = n, True
    if getattr(args, "bookmarks", None):
        cfg.bookmarks, changed = args.bookmarks == "on", True
    for role in ("writer", "reviewer", "judge", "embedder"):
        val = getattr(args, role)
        if val is not None:
            cfg.models[role], changed = val, True
    if args.notify:
        cfg.notify, changed = args.notify == "on", True
    if args.lock_notify:
        cfg.lock_notify, changed = args.lock_notify, True
    if args.review_cards is not None:
        cfg.review_cards, changed = args.review_cards, True
    if args.prefer_weak:
        cfg.prefer_weak, changed = args.prefer_weak == "on", True
    if getattr(args, "best_concept", None):
        cfg.best_concept, changed = args.best_concept == "on", True
    if args.auto_improve:
        cfg.auto_improve, changed = args.auto_improve == "on", True
    if args.reviewers is not None:
        text = args.reviewers.strip().lower()
        try:
            cfg.reviewers = 0 if text == "all" else int(text)
        except ValueError:
            print("--reviewers: a number or 'all'", file=sys.stderr)
            return 2
        changed = True
    if args.fixes_auto:
        cfg.fixes_auto, changed = args.fixes_auto == "on", True
    if args.primer:
        cfg.primer, changed = args.primer == "on", True
    if getattr(args, "goal_only", None):
        cfg.goal_only, changed = args.goal_only == "on", True
    if getattr(args, "talks_auto", None):
        cfg.talks_auto, changed = args.talks_auto == "on", True
    if getattr(args, "talks_channels", None):
        cfg.talks_channels, changed = args.talks_channels, True
    if getattr(args, "talks_unsubscribe", None):
        cfg.talks_unsubscribe, changed = args.talks_unsubscribe == "on", True
    if getattr(args, "talks_strict", None):
        cfg.talks_strict, changed = args.talks_strict == "on", True
    if getattr(args, "talks_catalog", None):
        cfg.talks_catalog, changed = args.talks_catalog == "on", True
    if getattr(args, "site_sources_auto", None):
        cfg.site_sources_auto, changed = args.site_sources_auto == "on", True
    if getattr(args, "site_doctor", None):
        cfg.site_doctor, changed = args.site_doctor == "on", True
    if getattr(args, "site_keep_awake", None):
        cfg.site_keep_awake, changed = args.site_keep_awake == "on", True
    if args.basics_every is not None:
        cfg.basics_every, changed = args.basics_every, True
    if getattr(args, "model_on_battery", None):
        cfg.model_on_battery, changed = args.model_on_battery == "on", True
    if getattr(args, "srs_scheduler", None):
        cfg.srs_scheduler, changed = args.srs_scheduler, True
    if getattr(args, "ladder", None):
        cfg.ladder, changed = args.ladder == "on", True
    if getattr(args, "kb_rerank", None):
        cfg.kb_rerank, changed = args.kb_rerank, True
    if getattr(args, "kb_rerank_url", None) is not None:
        cfg.kb_rerank_url, changed = args.kb_rerank_url.strip(), True
    if args.priority_roles is not None:
        text = args.priority_roles.strip()
        cfg.priority_roles = (
            [r.strip() for r in text.split(",") if r.strip()]
            if text.lower() != "none"
            else []
        )
        changed = True
    if args.fresh_days is not None:
        cfg.fresh_days, changed = args.fresh_days, True
    if args.news_topics:
        cfg.news_topics, changed = args.news_topics == "on", True
    if args.reader_dirs is not None:
        cfg.reader_dirs = (
            [d.strip() for d in args.reader_dirs.split(",") if d.strip()]
            if args.reader_dirs.strip().lower() != "none"
            else []
        )
        changed = True
    if changed:
        print(f"saved {cfgmod.save(paths, cfg)}")
        _resync_job_times(paths, cfg)
    print(json.dumps(cfg.to_json(), indent=2))
    return 0


def _resync_job_times(paths: HubPaths, cfg: cfgmod.StudyConfig) -> None:
    """The study job's times follow the quiet hours (``job_times``)."""
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    jobs = load_jobs(paths)
    job = jobs.get("study")
    if job is None or job.at == cfg.job_times():
        return
    job.at, job.every_minutes, job.on = cfg.job_times(), 0, []
    job.quiet_hours = True
    save_jobs(paths, jobs)
    print(f"study job now runs at {', '.join(job.at)}")

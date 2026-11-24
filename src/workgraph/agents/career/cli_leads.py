# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads`` (ADR-0083) and ``career jobs`` (G8.1)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import digest, fetch, rank, runner, sources
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.store import read_obj, read_rows
from workgraph.agents.context import HubPaths

JOB = "career-leads"


def _log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------ parsers


def add_parsers(sub: Any) -> None:
    p = sub.add_parser(
        "leads", help="Daily remote job leads in your hours, AI first (ADR-0083)"
    )
    ls = p.add_subparsers(dest="leads_command")
    r = ls.add_parser(
        "run", help="Fetch public boards, filter, rank, save today's list"
    )
    r.add_argument("--no-model", action="store_true", help="rules only, no local model")
    r.add_argument("--no-links", action="store_true", help="skip the dead-link check")
    r.add_argument(
        "--notify", action="store_true", help="post one notification (the daily job)"
    )
    r.add_argument("--quiet", action="store_true", help="print only the summary line")
    li = ls.add_parser(
        "list", help="The saved list (default: the latest run, new leads)"
    )
    li.add_argument("--day", help="YYYY-MM-DD")
    li.add_argument(
        "--all", action="store_true", help="every kept lead, not only new ones"
    )
    li.add_argument("--ai", action="store_true", help="AI leads only")
    li.add_argument("--json", action="store_true")
    o = ls.add_parser("open", help="Open the day's page in the browser")
    o.add_argument("--day")
    sh = ls.add_parser("show", help="One lead in full")
    sh.add_argument("id")
    pr = ls.add_parser("promote", help="Add a lead to your pipeline at stage 'lead'")
    pr.add_argument("id")
    pr.add_argument("--next", default="apply", help="next action (default: apply)")
    pr.add_argument("--due", default="", help="YYYY-MM-DD")
    v = ls.add_parser("vote", help="Up or down a lead; ranking learns from votes")
    v.add_argument("id")
    v.add_argument("vote", choices=["up", "down"])
    so = ls.add_parser("sources", help="Sources, their last status; turn one on or off")
    so.add_argument("--on", action="append", default=[], metavar="NAME")
    so.add_argument("--off", action="append", default=[], metavar="NAME")
    st = ls.add_parser(
        "stats", help="Leads, votes and promotions per source; pipeline funnel"
    )
    st.add_argument("--days", type=int, default=7)
    c = ls.add_parser("config", help="Show or change your hours and filters")
    c.add_argument("--window", help="HH:MM-HH:MM when you can work (e.g. 20:00-02:00)")
    c.add_argument("--tz", help="IANA zone (default: this Mac's)")
    c.add_argument(
        "--min-overlap", type=float, help="hours of overlap a post must leave you"
    )
    c.add_argument("--types", help="comma list of contract,part-time,full-time")
    c.add_argument("--keep-unknown-type", choices=["on", "off"])
    c.add_argument("--country", help="where you can be hired from")
    c.add_argument("--add-region", action="append", default=[])
    c.add_argument("--remove-region", action="append", default=[])
    c.add_argument("--add-skill", action="append", default=[])
    c.add_argument("--remove-skill", action="append", default=[])
    c.add_argument(
        "--skills-from-resume",
        metavar="FILE",
        help="read skill names from a .pdf/.txt/.md résumé",
    )
    c.add_argument(
        "--include", action="append", default=[], help="a word that boosts a lead"
    )
    c.add_argument(
        "--exclude", action="append", default=[], help="a word that drops a lead"
    )
    c.add_argument("--min-hourly-usd", type=float)
    c.add_argument(
        "--add-company",
        action="append",
        default=[],
        metavar="ATS:BOARD",
        help="greenhouse|lever|ashby:<board>",
    )
    c.add_argument("--remove-company", action="append", default=[], metavar="ATS:BOARD")
    c.add_argument("--at", help="HH:MM daily run time")
    c.add_argument("--max-per-day", type=int)
    c.add_argument("--max-age-days", type=int)
    c.add_argument("--notify", choices=["on", "off"])
    c.add_argument(
        "--model", choices=["on", "off"], help="local model reads unclear hours"
    )
    s = ls.add_parser("schedule", help="Add or remove the daily `career-leads` job")
    s.add_argument("action", choices=["install", "remove", "print"])

    j = sub.add_parser(
        "jobs",
        help="Application pipeline: lead, applied, screen, loop, offer, closed (G8)",
    )
    js = j.add_subparsers(dest="jobs_command")
    jl = js.add_parser("list")
    jl.add_argument("--all", action="store_true", help="include closed")
    jl.add_argument("--json", action="store_true")
    ja = js.add_parser("add")
    ja.add_argument("--title", required=True)
    ja.add_argument("--company", required=True)
    ja.add_argument("--url", default="")
    ja.add_argument("--stage", default="lead", choices=pipeline.STAGES)
    ja.add_argument("--next", default="")
    ja.add_argument("--due", default="")
    jm = js.add_parser("move")
    jm.add_argument("id")
    jm.add_argument("stage", choices=pipeline.STAGES)
    jm.add_argument("--next")
    jm.add_argument("--due")
    jn = js.add_parser("note")
    jn.add_argument("id")
    jn.add_argument("text")


# --------------------------------------------------------------------- leads


def _leads(args: argparse.Namespace, paths: HubPaths, career_cfg: Any) -> int:
    cfg = lcfg.load(paths)
    cmd = getattr(args, "leads_command", None) or "list"
    return {
        "run": _run,
        "list": _list,
        "open": _open,
        "show": _show,
        "promote": _promote,
        "vote": _vote,
        "sources": _sources,
        "stats": _stats,
        "config": _config,
        "schedule": _schedule,
    }[cmd](args, paths, cfg, career_cfg)


def _new_leads(data: dict[str, Any], show_all: bool = False) -> list[Lead]:
    leads = [Lead.from_json(x) for x in data.get("leads") or []]
    if show_all:
        return leads
    new = set(data.get("new_ids") or [])
    return [x for x in leads if x.id in new]


def write_outputs(
    paths: HubPaths, cfg: lcfg.LeadsConfig, day: dt.date
) -> tuple[Path, Path, list[Lead]]:
    data = runner.load_day(paths, day)
    leads = _new_leads(data)
    md = runner.day_path(paths, day, "md")
    html = runner.day_path(paths, day, "html")
    for path, text in (
        (md, digest.markdown(day.isoformat(), cfg, leads, data)),
        (html, digest.page(day.isoformat(), cfg, leads, data)),
    ):
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
    return md, html, leads


def _run(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    from workgraph.agents.career import cli as career_cli

    model = None
    if cfg.use_model and not args.no_model:
        m = career_cli.try_models(paths, career_cfg)
        model = (m[0], m[1]) if m else None
    res = runner.run(
        paths,
        cfg,
        model=model,
        alive=None if args.no_links else fetch.alive,
        log=_log,
    )
    day = dt.date.fromisoformat(res.day)
    md, html, leads = write_outputs(paths, cfg, day)
    errors = [k for k, v in res.status.items() if v.startswith("error")]
    ai = sum(1 for x in leads if digest.is_ai(x))
    summary = (
        f"{res.day}: {res.fetched} fetched, {res.unique} unique, {len(res.kept)} kept, "
        f"{len(leads)} new ({ai} AI); "
        f"model {res.model or 'none'} read {res.model_read}; "
        f"{res.dead} dead link(s); {len(errors)} source error(s)"
    )
    if args.quiet:
        print(summary)
    else:
        print(md.read_text(encoding="utf-8"))
        print(summary)
        print(f"page: {html}")
    if args.notify and cfg.notify:
        note = digest.notification(leads)
        if note:
            from workgraph.agents.study import notifier

            try:
                notifier.post(paths, [note], open_target=[html])
            except (RuntimeError, OSError) as exc:
                _log(f"notification failed: {exc}")
    ok = len(errors) < max(1, len(res.status))
    return 0 if ok else 1  # fail only when every source failed


def _list(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    day = dt.date.fromisoformat(args.day) if args.day else runner.latest_day(paths)
    if day is None:
        print("no leads yet; run `workgraph agents career leads run`")
        return 0
    data = runner.load_day(paths, day)
    leads = _new_leads(data, args.all)
    if args.ai:
        leads = [x for x in leads if digest.is_ai(x)]
    if args.json:
        print(json.dumps([x.to_json() for x in leads], indent=2, ensure_ascii=False))
        return 0
    print(digest.markdown(day.isoformat(), cfg, leads, data))
    return 0


def _open(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    day = dt.date.fromisoformat(args.day) if args.day else runner.latest_day(paths)
    if day is None:
        raise ValueError("no leads yet; run `workgraph agents career leads run`")
    page = runner.day_path(paths, day, "html")
    if not page.is_file():
        page = write_outputs(paths, cfg, day)[1]
    print(page)
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", str(page)], check=False)
    return 0


def _show(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    print(f"{x.id}  {x.title} — {x.company}  (via {x.label})")
    print(f"  url: {x.url}")
    print(
        f"  posted: {x.posted or '?'}  location: {x.location or '-'}  "
        f"pay: {x.pay or '-'}"
    )
    print(
        f"  hours: {x.night} — {x.night_why}"
        + (f" [model {x.model}]" if x.model else "")
    )
    print(f"  eligible: {x.eligible_why}")
    print(
        f"  type: {'/'.join(x.engagement) or 'not posted'}  "
        f"AI: {x.ai:g}  score: {x.score:g}"
    )
    print(f"  why: {'; '.join(x.reasons)}")
    print(f"\n{x.text[:1500]}")
    return 0


def _promote(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    job, created = pipeline.add(
        paths,
        title=x.title,
        company=x.company,
        url=x.url,
        source=x.source,
        lead_id=x.id,
        next_action=args.next,
        due=args.due,
    )
    print(
        f"{'added' if created else 'already in pipeline'}: {job['id']} "
        f"[{job['stage']}] {job['title']} — {job['company']}"
    )
    return 0


def _vote(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.vote(paths, args.id, args.vote == "up")
    print(f"voted {args.vote}: {x.title} — {x.company}")
    return 0


def _sources(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    known = {s.name for s in sources.all_sources(cfg)}
    changed = False
    for name, on in [(n, True) for n in args.on] + [(n, False) for n in args.off]:
        if name not in known:
            raise ValueError(f"no source {name!r}; see `career leads sources`")
        cfg.sources[name] = on
        changed = True
    if changed:
        lcfg.save(paths, cfg)
    status = runner.load_day(paths).get("status") or {}
    for s in sources.all_sources(cfg):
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
    if not path.is_file():
        raise ValueError(f"no file {path}")
    if path.suffix.lower() == ".pdf":
        tool = shutil.which("pdftotext")
        if not tool:
            raise ValueError(
                "reading a PDF needs pdftotext (brew install poppler); "
                "or pass a .txt export"
            )
        text = subprocess.run(
            [tool, "-q", str(path), "-"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).stdout
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
    out = []
    for s in rank.words()["skills"]:
        rx = s if any(c in s for c in "\\|()[]?+*") else rf"\b{re.escape(s)}\b"
        if re.search(rx, text, re.I):
            out.append(s)
    return out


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
    setv("max_per_day", args.max_per_day)
    setv("max_age_days", args.max_age_days)
    if args.types is not None:
        setv("types", [t.strip() for t in args.types.split(",") if t.strip()])
    for flag, key in (
        ("keep_unknown_type", "keep_unknown_type"),
        ("notify", "notify"),
        ("model", "use_model"),
    ):
        value = getattr(args, flag)
        if value:
            setv(key, value == "on")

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
    edit("companies", args.add_company, args.remove_company)
    if args.skills_from_resume:
        found = resume_skills(Path(args.skills_from_resume).expanduser())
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
        name=JOB,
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
        at=[cfg.at],
        on=["wake", "login"],
        requires=["network"],
        once_per_day_after_success=True,
        notify="failure",
        writes=["~/.agents/career"],
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = leads_job(cfg)
    if args.action == "print":
        print(json.dumps(job.to_json(), indent=2))
        return 0
    jobs = load_jobs(paths)
    if args.action == "remove":
        jobs.pop(JOB, None)
        save_jobs(paths, jobs)
        print(f"removed job {JOB}")
        return 0
    job.validate()
    jobs[JOB] = job
    save_jobs(paths, jobs)
    print(f"added job {JOB}: daily at {cfg.at} (or the next wake/login)")
    return 0


# ---------------------------------------------------------------------- jobs


def _jobs(args: argparse.Namespace, paths: HubPaths, career_cfg: Any) -> int:
    cmd = getattr(args, "jobs_command", None) or "list"
    if cmd == "add":
        job, created = pipeline.add(
            paths,
            title=args.title,
            company=args.company,
            url=args.url,
            stage=args.stage,
            next_action=args.next,
            due=args.due,
            source="manual",
        )
        print(
            f"{'added' if created else 'already in pipeline'}: "
            f"{job['id']} [{job['stage']}]"
        )
        return 0
    if cmd == "move":
        job = pipeline.move(paths, args.id, args.stage, args.next, args.due)
        print(f"{job['id']} -> {job['stage']}")
        return 0
    if cmd == "note":
        job = pipeline.note(paths, args.id, args.text)
        print(f"noted on {job['id']}")
        return 0
    jobs = pipeline.load(paths)["jobs"]
    if not args.all:
        jobs = [j for j in jobs if j.get("stage") != "closed"]
    if args.json:
        print(json.dumps(jobs, indent=2, ensure_ascii=False))
        return 0
    if not jobs:
        print(
            "no jobs in the pipeline; `career leads promote <id>` or `career jobs add`"
        )
    for j in jobs:
        nxt = (
            f"  next: {j.get('next_action')}"
            + (f" by {j['due']}" if j.get("due") else "")
            if j.get("next_action")
            else ""
        )
        print(f"{j['id']}  {j['stage']:8} {j['title']} — {j['company']}{nxt}")
        if j.get("url"):
            print(f"          {j['url']}")
    return 0


HANDLERS = {"leads": _leads, "jobs": _jobs}

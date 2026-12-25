# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career``: brag log, debriefs and mock rounds (ADR-0081).

This file holds the parser, the brag log, config, schedule and status;
``cli_practice.py`` holds debriefs, rounds, the question bank, mocks and
review.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import brag, debrief, mock, review
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import career_config as cfgmod
from workgraph.agents.hub import feature_hooks
from workgraph.agents.schedule.action import add_action_argument

JOB = "career"


def add_career_parser(asub: Any) -> None:
    p = asub.add_parser(
        "career",
        help="Brag log, debriefs, mocks, job leads and pipeline, private and local",
    )
    sub = p.add_subparsers(dest="career_command")

    b = sub.add_parser("brag", help="Work evidence: draft, review, confirm (G6)")
    bs = b.add_subparsers(dest="brag_command")
    c = bs.add_parser("collect", help="Draft 0-3 entries from today's evidence")
    c.add_argument("--since", help="YYYY-MM-DD (default: the last collect)")
    c.add_argument("--no-model", action="store_true", help="plain drafts, no model")
    bs.add_parser("review", help="Confirm, edit or drop each draft")
    a = bs.add_parser("add", help="Add a confirmed entry yourself")
    a.add_argument("--title", required=True)
    a.add_argument("--action", required=True, help="what you did")
    for f in ("situation", "task", "result", "number", "link"):
        a.add_argument(f"--{f}", default="")
    a.add_argument("--tags", default="", help=f"comma list of: {', '.join(brag.TAGS)}")
    ls = bs.add_parser("list", help="Entries (default: drafts and confirmed)")
    ls.add_argument("--all", action="store_true")
    ls.add_argument("--json", action="store_true")
    for name in ("show", "confirm", "drop"):
        x = bs.add_parser(name)
        x.add_argument("id")
    ex = bs.add_parser("export", help="Confirmed entries as Markdown")
    ex.add_argument("--out", help="write to this file (default: print)")

    from workgraph.agents.career import cli_practice

    cli_practice.add_parsers(sub)

    from workgraph.agents.career import cli_leads

    cli_leads.add_parsers(sub)

    from workgraph.agents.career import cli_coding

    cli_coding.add_parsers(sub)

    from workgraph.agents.career import (
        calibration,
        cli_lab,
        cli_prep,
        cli_presence,
        cli_stories,
    )

    cli_stories.add_parsers(sub)
    cli_lab.add_parsers(sub)
    cli_prep.add_parsers(sub)
    cli_presence.add_parsers(sub)
    from workgraph.agents.career import cli_fde, cli_lld

    cli_lld.add_parsers(sub)
    cli_fde.add_parsers(sub)
    calibration.add_parser(sub)

    sub.add_parser("collect", help="The daily job: brag drafts, debrief reminders")
    sub.add_parser("status", help="What is in the career data, what waits for you")
    cf = sub.add_parser("config", help="Show or change settings")
    cf.add_argument("--add-repo", action="append", default=[])
    cf.add_argument("--remove-repo", action="append", default=[])
    cf.add_argument("--add-author", action="append", default=[], metavar="EMAIL")
    cf.add_argument("--add-rca-dir", action="append", default=[], metavar="DIR")
    cf.add_argument(
        "--add-private-term",
        action="append",
        default=[],
        metavar="TERM[=WORDS]",
        help="a name stories must never show (employer, system, person)",
    )
    cf.add_argument(
        "--add-redact-term",
        action="append",
        default=[],
        metavar="KIND:TERM",
        help="a name exports replace with a pseudonym; KIND: company, customer, "
        "person, service, team, product, project, location, name",
    )
    cf.add_argument("--remove-redact-term", action="append", default=[])
    cf.add_argument(
        "--add-redact-domain",
        action="append",
        default=[],
        metavar="DOMAIN",
        help="a domain exports always redact (your employer's), even if public",
    )
    cf.add_argument("--remove-redact-domain", action="append", default=[])
    cf.add_argument(
        "--redact-exports",
        choices=["on", "off"],
        help="redact stories and brag entries on export (default on)",
    )
    cf.add_argument("--at", help="HH:MM daily job time (default 19:00)")
    cf.add_argument("--drafts-per-day", type=int)
    cf.add_argument("--role", help="mock role (a study curriculum role)")
    cf.add_argument("--level", choices=cfgmod.LEVELS)
    cf.add_argument("--notify", choices=["on", "off"])
    s = sub.add_parser("schedule", help="Add or remove the daily `career` job")
    add_action_argument(s)


def _log(msg: str) -> None:
    print(f"[{clock.local():%H:%M:%S}] {msg}", flush=True)


def cmd_career(args: argparse.Namespace, paths: HubPaths) -> int:
    from workgraph.agents.career import (
        calibration,
        cli_coding,
        cli_fde,
        cli_lab,
        cli_leads,
        cli_lld,
        cli_practice,
        cli_prep,
        cli_presence,
        cli_stories,
    )

    command = getattr(args, "career_command", None) or "status"
    handlers = {
        "brag": _brag,
        "collect": _collect,
        "status": _status,
        "config": _config,
        "schedule": _schedule,
        **cli_practice.HANDLERS,
        **cli_leads.HANDLERS,
        **cli_prep.HANDLERS,
        **cli_presence.HANDLERS,
        **cli_lab.HANDLERS,
        **cli_lld.HANDLERS,
        **cli_fde.HANDLERS,
        "coding": cli_coding.cmd_coding,
        "stories": cli_stories.cmd_stories,
        "calibration": calibration.cmd,
    }
    try:
        cfg = cfgmod.load(paths)
        return handlers[command](args, paths, cfg)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"career: {exc}", file=sys.stderr)
        return 1


# ------------------------------------------------------------------ models


def models(
    paths: HubPaths, cfg: cfgmod.CareerConfig
) -> tuple[Any, str, list[dict[str, Any]]]:
    """(chat, writer, installed) from the local runtime; raises when none."""
    from workgraph.agents.localmodels.backend import make_runtime

    study_models = feature_hooks.load("study.models")
    _chat = feature_hooks.load("study.cli")._chat

    rt = make_runtime(paths)
    installed = rt.installed()
    roles = study_models.pick(
        installed, {k: v for k, v in cfg.models.items() if k == "writer"}
    )
    return _chat(rt), roles.writer, installed


def try_models(
    paths: HubPaths, cfg: cfgmod.CareerConfig
) -> tuple[Any, str, list[dict[str, Any]]] | None:
    try:
        return models(paths, cfg)
    except (ValueError, RuntimeError, OSError) as exc:
        _log(f"no local model ({str(exc)[:120]}); continuing without one")
        return None


# -------------------------------------------------------------------- input


def ask_lines(prompt: str) -> str:
    """Multi-line answer; an empty line (after text) or end of input ends it."""
    print(prompt)
    lines: list[str] = []
    try:
        while True:
            line = input()
            if not line.strip():
                if lines:
                    break
                continue
            lines.append(line)
    except EOFError:
        pass
    return "\n".join(lines)


def ask_line(prompt: str, default: str = "") -> str:
    try:
        got = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default
    return got or default


# --------------------------------------------------------------------- brag


def _brag(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    cmd = getattr(args, "brag_command", None) or "list"
    if cmd == "collect":
        return _brag_collect(paths, cfg, args.since, args.no_model)
    if cmd == "review":
        return _brag_review(paths)
    if cmd == "add":
        eid = brag.add_manual(
            paths,
            {
                "title": args.title,
                "action": args.action,
                "situation": args.situation,
                "task": args.task,
                "result": args.result,
                "number": args.number,
                "link": args.link,
                "tags": [t.strip() for t in args.tags.split(",") if t.strip()],
            },
        )
        print(f"added {eid} (confirmed)")
        return 0
    if cmd == "list":
        data = brag.load(paths)
        rows = (
            brag.entries(data)
            if args.all
            else [e for e in data["entries"] if e.get("status") != "dropped"]
        )
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return 0
        if not rows:
            print("no brag entries yet; `workgraph agents career brag collect`")
        for e in rows:
            flag = (
                " (check numbers: " + ", ".join(e["unsourced"]) + ")"
                if e.get("unsourced")
                else ""
            )
            print(
                f"{e['id']}  {e['status']:9}  {str(e.get('created'))[:10]}  "
                f"{e.get('title')}{flag}"
            )
        return 0
    if cmd == "show":
        print(_show_entry(brag.find(brag.load(paths), args.id)))
        return 0
    if cmd == "confirm":
        e = brag.confirm(paths, args.id)
        print(f"confirmed {e['id']}")
        return 0
    if cmd == "drop":
        e = brag.drop(paths, args.id)
        print(f"dropped {e['id']}")
        return 0
    if cmd == "export":
        from workgraph.agents.career import redact

        text = redact.export_text(
            cfg,
            brag.to_markdown(brag.entries(brag.load(paths), "confirmed")),
            lambda m: print(m, file=sys.stderr),
        )
        if args.out:
            out = Path(args.out).expanduser()
            out.write_text(text + "\n", encoding="utf-8")
            print(f"wrote {out}")
        else:
            print(text)
        return 0
    raise ValueError(f"unknown brag command {cmd}")


def _brag_collect(
    paths: HubPaths, cfg: cfgmod.CareerConfig, since: str | None, no_model: bool
) -> int:
    now = clock.local()
    start = dt.datetime.fromisoformat(since) if since else None
    m = None if no_model else try_models(paths, cfg)
    res = brag.collect(
        paths,
        cfg.repo_paths(paths),
        cfg.author_emails(),
        [Path(d).expanduser() for d in cfg.rca_dirs],
        now=now,
        n=cfg.drafts_per_day,
        since=start,
        model=(m[0], m[1]) if m else None,
    )
    print(
        f"evidence since {res.since[:16]}: {res.evidence} found, {res.new} new; "
        f"{len(res.drafted)} draft(s) ({res.model or 'none'})"
    )
    if not cfg.author_emails():
        print("  no author email: commits skipped (`career config --add-author EMAIL`)")
    if res.drafted:
        print("review them: workgraph agents career brag review")
    return 0


def _show_entry(e: dict[str, Any]) -> str:
    out = [f"{e['id']} [{e.get('status')}] {e.get('title')}"]
    for key in ("situation", "task", "action", "result", "number"):
        if e.get(key):
            out.append(f"  {key}: {e[key]}")
    if e.get("tags"):
        out.append(f"  tags: {', '.join(e['tags'])}")
    for ev in e.get("evidence") or []:
        out.append(
            f"  evidence [{ev.get('kind')}]: {ev.get('text')} ({ev.get('link')})"
        )
    if e.get("unsourced"):
        out.append(
            "  CHECK: these numbers are in no evidence: " + ", ".join(e["unsourced"])
        )
    return "\n".join(out)


def _brag_review(paths: HubPaths) -> int:
    drafts = brag.entries(brag.load(paths), "draft")
    if not drafts:
        print("no drafts waiting")
        return 0
    print(
        f"{len(drafts)} draft(s). For each: [c]onfirm, [e]dit then confirm, "
        "[d]rop, [s]kip, [q]uit"
    )
    for e in drafts:
        print("\n" + _show_entry(e))
        choice = ask_line("c/e/d/s/q", "s").lower()[:1]
        if choice == "q":
            break
        if choice == "c":
            brag.confirm(paths, e["id"])
            print("  confirmed")
        elif choice == "d":
            brag.drop(paths, e["id"])
            print("  dropped")
        elif choice == "e":
            edits: dict[str, Any] = {}
            for key in brag.FIELDS:
                new = ask_line(f"  {key}", str(e.get(key) or ""))
                if new != str(e.get(key) or ""):
                    edits[key] = new
            tags = ask_line(
                f"  tags ({', '.join(brag.TAGS)})", ",".join(e.get("tags") or [])
            )
            edits["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
            brag.confirm(paths, e["id"], edits)
            print("  edited and confirmed")
    return 0


# ---------------------------------------------------------- job and status


def _collect(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    """Daily job: draft brag entries, then one notification for what waits."""
    rc = _brag_collect(paths, cfg, None, False)
    today = clock.today()
    lines = reminders(paths, today)
    for line in lines:
        print(f"remind: {line}")
    if lines and cfg.notify:
        from workgraph.agents.hub import notifier

        try:
            if not notifier.post(
                paths, [("Career", " · ".join(lines))]
            ) and notifier.in_quiet(paths):
                _log("quiet hours: the reminder is posted when they end")
        except (RuntimeError, OSError) as exc:
            _log(f"notification failed: {exc}")
    return rc


def reminders(paths: HubPaths, today: dt.date) -> list[str]:
    out = []
    for r in debrief.missing_debriefs(paths, today):
        out.append(
            f"debrief your {r['round']} round with {r['company']} "
            f'(workgraph agents career debrief "{r["company"]}" --round {r["round"]})'
        )
    drafts = len(brag.entries(brag.load(paths), "draft"))
    if drafts:
        out.append(f"{drafts} brag draft(s) wait (workgraph agents career brag review)")
    from workgraph.agents.career import pipeline

    for j in pipeline.overdue_first(pipeline.due(paths, today), today):
        when = pipeline.due_text(j, today)
        out.append(
            f"follow up: {j.get('next_action') or 'next step'} for {j.get('title')} "
            f"at {j.get('company')}{', ' + when if when else ''} "
            "(workgraph agents career jobs list)"
        )
    due = len(review.due(review.load(paths), today, 100))
    if due:
        out.append(f"{due} career review item(s) due (workgraph agents career review)")
    return out


def _status(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    data = brag.load(paths)
    counts = {s: len(brag.entries(data, s)) for s in brag.STATUSES}
    print(
        f"brag log: {counts['confirmed']} confirmed, {counts['draft']} draft(s), "
        f"{counts['dropped']} dropped; "
        f"last collect {str(data.get('last_collect') or 'never')[:16]}"
    )
    rows = debrief.debriefs(paths)
    bank = debrief.load_bank(paths)["questions"]
    print(f"debriefs: {len(rows)}; question bank: {len(bank)}")
    for kind in mock.KINDS:
        hist = [r for r in mock.history(paths, kind) if r.get("overall") is not None]
        if hist:
            last = hist[-5:]
            trend = " ".join(f"{r['overall']:.1f}" for r in last)
            print(f"{kind} mocks: {len(hist)} scored; last {len(last)}: {trend}")
        else:
            print(f"{kind} mocks: none scored yet")
    from workgraph.agents.career import pipeline
    from workgraph.agents.career.leads import config as leads_cfgmod
    from workgraph.agents.career.leads import runner as leads_runner

    leads_day = leads_runner.load_day(paths)
    if leads_day:
        print(
            f"job leads: last run {leads_day.get('day')}, "
            f"{len(leads_day.get('new_ids') or [])} new, "
            f"{len(leads_day.get('leads') or [])} kept"
        )
    funnel = pipeline.funnel(paths)
    if any(funnel.values()):
        print("pipeline: " + " → ".join(f"{k} {v}" for k, v in funnel.items()))
    leads_cfg = _leads_cfg(paths)
    today = leads_cfgmod.today(leads_cfg) if leads_cfg else clock.today()
    if leads_cfg is not None and (leads_day or any(funnel.values())):
        from workgraph.agents.career.leads import applytime

        print(
            "applying: "
            + applytime.summary(paths, leads_cfg, pipeline.load(paths)["jobs"])
        )
    if leads_cfg is not None and leads_cfg.queue_size:
        from workgraph.agents.career.leads import board as leads_board

        print(leads_board.build(paths, leads_cfg).queue_line)
    for line in reminders(paths, today):
        print(f"waiting: {line}")
    return 0


def _leads_cfg(paths: HubPaths) -> Any:
    """The leads config (its zone gives "today"), or None when it is broken."""
    from workgraph.agents.career.leads import config as leads_cfgmod

    try:
        return leads_cfgmod.load(paths)
    except ValueError:  # a broken leads config never breaks `career status`
        return None


def _config(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig) -> int:
    changed = False
    for r in args.add_repo:
        if r not in cfg.repos:
            cfg.repos.append(r)
            changed = True
    for r in args.remove_repo:
        if r in cfg.repos:
            cfg.repos.remove(r)
            changed = True
    for a in args.add_author:
        if a.lower() not in cfg.authors:
            cfg.authors.append(a.lower())
            changed = True
    for d in args.add_rca_dir:
        if d not in cfg.rca_dirs:
            cfg.rca_dirs.append(d)
            changed = True
    for t in args.add_private_term:
        if t not in cfg.private_terms:
            cfg.private_terms.append(t)
            changed = True
    for name in ("redact_terms", "redact_domains"):
        have: list[str] = getattr(cfg, name)
        for t in getattr(args, f"add_{name[:-1]}", None) or []:
            if t.strip() and t not in have:
                have.append(t.strip())
                changed = True
        for t in getattr(args, f"remove_{name[:-1]}", None) or []:
            if t in have:
                have.remove(t)
                changed = True
    if getattr(args, "redact_exports", None):
        cfg.redact_exports, changed = args.redact_exports == "on", True
    for key in ("at", "role", "level", "drafts_per_day"):
        value = getattr(args, key, None)
        if value is not None:
            setattr(cfg, key, value)
            changed = True
    if args.notify:
        cfg.notify, changed = args.notify == "on", True
    if changed:
        cfgmod.save(paths, cfg)
        print(f"saved {cfgmod.config_path(paths)}")
    print(cfgmod.dumps(cfg))
    return 0


def career_job(cfg: cfgmod.CareerConfig) -> Any:
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=JOB,
        steps=[Step(["workgraph", "agents", "career", "collect"], 1800)],
        at=[cfg.at],
        on=["wake", "login"],
        requires=["ac-power", "memory"],
        once_per_day_after_success=True,
        notify="failure",
        writes=["~/.agents/career"],
        models=True,  # waits for the model hours (ADR-0087)
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.CareerConfig
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = career_job(cfg)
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
    print(
        f"added job {JOB}: daily at {cfg.at} (or the next wake/login), on mains power"
        "; local models: in model hours, once enough memory is free"
    )
    return 0

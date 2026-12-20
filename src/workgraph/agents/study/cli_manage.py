# SPDX-License-Identifier: Apache-2.0
"""Settings and knowledge commands: ``config`` (``settings``), ``notes``,
``sources``, ``roles``, ``basics``, ``fixes`` and ``coverage``.

Split from ``cli.py`` so each command module stays small. Shared helpers
(``_models``, ``_log``, ...) are looked up on ``cli`` at call time, so a test
or caller that replaces them there is honoured here too.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import curriculum
from workgraph.agents.study import basics as basics_mod
from workgraph.agents.study import config as cfgmod
from workgraph.agents.study import runner


def add_parsers(s: Any) -> None:
    c = s.add_parser("config", aliases=["settings"], help="Show or change settings")
    c.add_argument(
        "--roles", help="comma list, e.g. backend-senior,ai-engineer,forward-deployed"
    )
    c.add_argument("--quiet-from", help="HH:MM: cards off from (default 11:00)")
    c.add_argument("--quiet-to", help="HH:MM: cards on again at (default 18:00)")
    c.add_argument(
        "--prepare",
        help="HH:MM-HH:MM: write packs only in this window (e.g. office hours on "
        "mains power), ahead for days without one (Friday writes the weekend); "
        "off = just before cards show (default)",
    )
    c.add_argument(
        "--prepare-days", help="days the --prepare window applies: mon-fri (default)"
    )
    c.add_argument(
        "--quiet-days",
        help="days quiet hours apply: mon-fri (default), all, none or mon,wed,...",
    )
    c.add_argument(
        "--quiet-off",
        metavar="today|YYYY-MM-DD|clear",
        help="cards all day, quiet hours off up to and including this day "
        "(e.g. to test); they come back on their own the day after",
    )
    c.add_argument("--questions", type=int, help="questions per pack (default 5)")
    c.add_argument(
        "--budget-minutes",
        type=int,
        help="minutes a pack may take; behind it the rest get one reviewer "
        "(default 25, 0 = no budget)",
    )
    c.add_argument("--rotate-minutes", type=int)
    c.add_argument(
        "--refs",
        choices=["on", "off"],
        help="check answers against reference texts fetched for each concept "
        "(specs, official docs, Wikipedia, arXiv; only the concept name is sent)",
    )
    c.add_argument(
        "--sites-catalog",
        choices=["on", "off"],
        help="read the built-in learning-site catalog (and sites it links to) "
        "for each concept; only public pages, a few per concept",
    )
    c.add_argument(
        "--sites-auto",
        choices=["on", "off"],
        help="find learning sites in your browser bookmarks each week and "
        "repair or retire broken and unused ones on their own",
    )
    c.add_argument(
        "--site-pages-per-day",
        type=int,
        metavar="N",
        help="pages the website index reads per day (default 2000); "
        "0 = no daily limit: it reads around the clock while you are online",
    )
    c.add_argument(
        "--bookmarks",
        choices=["on", "off"],
        help="read the study pages you bookmarked (and their sites' sections) "
        "every day and make problems, cards and a reading path from them",
    )
    c.add_argument(
        "--revise-rounds",
        type=int,
        help="revisions per answer while writing a pack (default 2, 0-5)",
    )
    c.add_argument("--writer")
    c.add_argument("--reviewer")
    c.add_argument(
        "--judge",
        help="model that rules on reviewer claims (default: best in `study eval`, "
        "else the largest model of another family than the writer)",
    )
    c.add_argument("--embedder")
    c.add_argument(
        "--auto-eval",
        choices=["on", "off"],
        help="measure installed models on planted errors in the background",
    )
    c.add_argument("--notify", choices=["on", "off"])
    c.add_argument(
        "--lock-notify",
        choices=list(cfgmod.LOCK_NOTIFY),
        help="all cards as notifications each time the screen locks, to scroll "
        "through there (auto: only when your organization locks the wallpaper)",
    )
    c.add_argument("--review-cards", type=int, help="spaced-review cards per day")
    c.add_argument(
        "--prefer-weak",
        choices=["on", "off"],
        help="study concepts your notes cover least first",
    )
    c.add_argument(
        "--best-concept",
        choices=["on", "off"],
        help="each day the best concept left for your goal over every role "
        "of the day's kind (off: the rotation's next role only)",
    )
    c.add_argument(
        "--auto-improve",
        choices=["on", "off"],
        help="re-check older answers in the background (on mains power)",
    )
    c.add_argument(
        "--reviewers",
        help="how many installed chat models check every answer, other families "
        "first: a number, or 'all' (unreliable reviewers are benched on their own)",
    )
    c.add_argument(
        "--priority-roles",
        help="comma list of roles that get every other study day (e.g. "
        "ai-engineer,agentic-engineering); 'none' to clear",
    )
    c.add_argument(
        "--fresh-days",
        type=int,
        help="use the last N days of public AI/engineering items as silent "
        "evidence to correct and extend the AI answers you studied; 0 = off",
    )
    c.add_argument(
        "--news-topics",
        choices=["on", "off"],
        help="once an AI role's curriculum is done, take its new concepts from "
        "those recent items (off: the writer model proposes them)",
    )
    c.add_argument(
        "--primer",
        choices=["on", "off"],
        help="open every pack with the basics: plain words, prerequisites, "
        "glossary, mental model",
    )
    c.add_argument(
        "--goal-only",
        choices=["on", "off"],
        help="keep only site pages, bookmarks and videos that fit your goal "
        "(preview first: study bookmarks fit). Default off",
    )
    c.add_argument(
        "--talks-auto",
        choices=["on", "off"],
        help="follow free YouTube talk channels: queue new videos that fit your "
        "goals, set aside ones that no longer fit (then: study schedule). "
        "Default off",
    )
    c.add_argument(
        "--talks-channels",
        choices=["defaults", "subscriptions"],
        help="channels talks_auto follows: a built-in list (default) or your "
        "YouTube subscriptions (read with your browser's sign-in)",
    )
    c.add_argument(
        "--talks-unsubscribe",
        choices=["on", "off"],
        help="unsubscribe from YouTube channels a local model finds off your "
        "goals (study talks review shows them first). Default off",
    )
    c.add_argument(
        "--talks-strict",
        choices=["on", "off"],
        help="talks_auto keeps a video only when a local model finds its "
        "meaning fits your goals (a goal word alone is not enough; queued in "
        "the model hours) and skips YouTube Shorts. Default off",
    )
    c.add_argument(
        "--talks-catalog",
        choices=["on", "off"],
        help="follow a built-in list of goal channels (distributed systems, "
        "inference, agentic AI, interviews); one you unfollow stays off. "
        "Default off",
    )
    c.add_argument(
        "--site-sources-auto",
        choices=["on", "off"],
        help="approve or reject websites your sites cite by meaning (local "
        "model, model hours); news, social and file hosts are rejected. "
        "Default off: study site sources --approve HOST",
    )
    c.add_argument(
        "--site-keep-awake",
        choices=["on", "off"],
        help="no idle sleep while the site index runs online (macOS "
        "caffeinate, lapses by itself; no system setting changes). Default off",
    )
    c.add_argument(
        "--site-doctor",
        choices=["on", "off"],
        help="daily site doctor: status report, failures that do not heal "
        "queued again, junk and off-goal indexed pages out of search "
        "(study site doctor). Default on",
    )
    c.add_argument(
        "--on-battery",
        dest="model_on_battery",
        choices=["on", "off"],
        help="run local-model work on battery too, in model hours (you take care "
        "of charging; Low Power Mode still pauses it). Default off: mains only",
    )
    c.add_argument(
        "--srs-scheduler",
        choices=["fsrs", "leitner"],
        help="how reviews are spaced: fsrs (FSRS-5 memory model, default) or "
        "leitner (fixed boxes 1-120 days)",
    )
    c.add_argument(
        "--ladder",
        choices=["on", "off"],
        help="foundation, then intermediate, then expert per role: new packs go "
        "no deeper than the tier your graded answers reached (default on)",
    )
    c.add_argument(
        "--basics-every",
        type=int,
        help="a prerequisite you lack becomes the day's concept (a beginner pack) "
        "at most every N study days; 0 = off (default 2)",
    )
    c.add_argument(
        "--fixes-auto",
        choices=["on", "off"],
        help="apply note fixes every local model agreed on and commit them to "
        "your notes repo (off: they wait for `study fixes apply`)",
    )
    c.add_argument(
        "--reader-dirs",
        help="comma-separated synced folders (Google Drive, Dropbox, OneDrive) that "
        "get the large-print 'Workgraph Study.pdf' to read on another device; "
        "'none' to clear (iCloud Drive is used on its own when this Mac has it)",
    )
    c.add_argument(
        "--kb-rerank",
        choices=["off", "server", "model"],
        help="rerank the top notes search hits: a loopback llama.cpp server "
        "started with --reranking, or the local chat model (default off)",
    )
    c.add_argument(
        "--kb-rerank-url",
        help="the reranking server, e.g. http://127.0.0.1:8080 (loopback only; "
        "WORKGRAPH_RERANK_URL wins)",
    )
    s.add_parser("roles", help="Study roles and how many concepts each has left")
    bs = s.add_parser(
        "basics",
        help="Basics first: the prerequisites your concepts need, and which you lack",
    )
    bsub = bs.add_subparsers(dest="basics_command")
    bl = bsub.add_parser("list", help="Prerequisites and their status (default)")
    bl.add_argument("--status", choices=list(basics_mod.STATUSES))
    bl.add_argument("--json", action="store_true")
    bsub.add_parser(
        "rate", help="Say for each unrated prerequisite whether you know it"
    )
    for name, text in (
        ("gap", "You do not know these: a beginner pack teaches each one first"),
        ("known", "You know these: never scheduled"),
    ):
        b = bsub.add_parser(name, help=text)
        b.add_argument("names", nargs="+", help="prerequisite names (quote spaces)")
    so = s.add_parser(
        "sources",
        help="Where fresh concepts come from: tier, health, newest item, quality",
    )
    so.add_argument(
        "--check",
        action="store_true",
        help="read every source now (all topics) and update its health",
    )
    nt = s.add_parser(
        "notes", help="Your own notes folders: searched per concept, packs written back"
    )
    nsub = nt.add_subparsers(dest="notes_command", required=True)
    nadd = nsub.add_parser(
        "add", help="Add a notes folder (the first one gets the daily notes)"
    )
    nadd.add_argument("path")
    nadd.add_argument(
        "--commit",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="git commit the notes written (default: keep the current setting)",
    )
    nadd.add_argument(
        "--push",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="also git push after each commit (default: keep the current setting)",
    )
    nadd.add_argument(
        "--pdf",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="also save each pack's PDF next to its note "
        "(default: keep the current setting)",
    )
    nrm = nsub.add_parser("remove", help="Stop using a notes folder")
    nrm.add_argument("path")
    nsub.add_parser("list", help="Notes folders and index size")
    nsub.add_parser("index", help="Build or refresh the notes index now")
    nsub.add_parser(
        "pdfs",
        help="Save every pack's PDF to the notes folder now (new or changed "
        "ones), committed and pushed like the notes",
    )
    nsearch = nsub.add_parser("search", help="Search your notes by meaning")
    nsearch.add_argument("query")
    nsearch.add_argument("-k", type=int, default=6)
    nsearch.add_argument(
        "--no-pages", action="store_true",
        help="do not add the goal pages of your website index",
    )  # fmt: skip
    fx = s.add_parser(
        "fixes", help="Fixes for your notes found by the reviewer: review and apply"
    )
    fsub = fx.add_subparsers(dest="fixes_command", required=True)
    fl = fsub.add_parser("list", help="Staged fixes (pending by default)")
    fl.add_argument("--all", action="store_true", help="also applied and rejected")
    fsh = fsub.add_parser("show", help="Show a fix as a diff")
    fsh.add_argument("id")
    fap = fsub.add_parser("apply", help="Apply fixes to your notes and commit them")
    fap.add_argument("ids", nargs="+", help="fix ids")
    frj = fsub.add_parser("reject", help="Drop fixes")
    frj.add_argument("ids", nargs="+")
    cov = s.add_parser(
        "coverage", help="How well your notes cover each concept in your roles"
    )
    cov.add_argument("--json", action="store_true")
    cov.add_argument(
        "--write",
        action="store_true",
        help="also write COVERAGE.md and MAP.md into the notes folder and commit",
    )


def _base() -> Any:
    from workgraph.agents.study import cli as base

    return base


def _basics(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    today = clock.today()
    data = basics_mod.load(paths)
    cmd = getattr(args, "basics_command", None) or "list"
    if cmd in ("gap", "known"):
        for name in args.names:
            basics_mod.mark(data, name, cmd, today)
        basics_mod.save(paths, data)
        print(f"{len(args.names)} marked {cmd}")
        if cmd == "gap" and cfg.basics_every:
            print("the next basics day teaches the gap most of your concepts need")
        return 0
    if cmd == "rate":
        return _rate_basics(paths, data, today)
    rows = sorted(
        data["items"].values(),
        key=lambda v: (
            basics_mod.STATUSES.index(v.get("status", "new")),
            -len(v.get("packs", [])),
        ),
    )
    if getattr(args, "status", None):
        rows = [r for r in rows if r.get("status") == args.status]
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        n = len(r.get("packs", []))
        print(f"{r.get('status', 'new'):8} {n:>3} pack(s)  {r['name']}")
    c = basics_mod.counts(data)
    print(
        ", ".join(f"{n} {k}" for k, n in c.items())
        + f"; basics day at most every {cfg.basics_every} day(s)"
        + ("" if cfg.basics_every else " (off)")
        + ("" if cfg.primer else "; primer off")
    )
    if c["new"]:
        print("rate the new ones: workgraph agents study basics rate")
    return 0


def _rate_basics(paths: HubPaths, data: dict[str, Any], today: dt.date) -> int:
    new = [v for v in data["items"].values() if v.get("status", "new") == "new"]
    if not new:
        print("nothing to rate; new prerequisites appear with each day's pack")
        return 0
    print("Can you explain it to someone? y = yes, n = no, s = skip, q = quit")
    marked = 0
    for v in sorted(new, key=lambda v: -len(v.get("packs", []))):
        try:
            answer = input(f"{v['name']} [y/n/s/q] ").strip().lower()[:1]
        except EOFError:
            break
        if answer == "q":
            break
        if answer in ("y", "n"):
            basics_mod.mark(data, v["name"], "known" if answer == "y" else "gap", today)
            marked += 1
    basics_mod.save(paths, data)
    print(f"{marked} rated")
    return 0


def _fixes(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from pathlib import Path

    from workgraph.agents.study import fixes

    cmd = args.fixes_command
    if cmd == "list":
        rows = fixes.list_fixes(paths, None if args.all else "pending")
        for r in rows:
            print(
                f"{r['id']}  {r['status']:8} {r['day']}  {Path(r['file']).name} > "
                f"{r['heading'].split(' > ')[-1]}\n          {r['problem']}"
            )
        if not rows:
            print("no staged fixes")
        return 0
    if cmd == "show":
        r = fixes.get(paths, args.id)
        print(f"{r['file']}\n{r['problem']}\n")
        print(fixes.diff(r))
        return 0
    if cmd == "reject":
        for pid in args.ids:
            fixes.reject(paths, pid)
            print(f"rejected {pid}")
        return 0
    done = runner.apply_fixes(paths, cfg, list(args.ids), _base()._log)
    return 0 if done else 1


def _coverage(
    args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig
) -> int:
    from workgraph.agents.study import coverage, linkmap

    rt, roles = _base()._models(paths, cfg)
    if not roles.embedder:
        raise ValueError("no embedding model installed (e.g. qwen3-embedding:0.6b)")
    all_roles = curriculum.load_roles(paths)
    rows = coverage.compute(
        paths, all_roles, cfg.roles, _base()._embedder(rt, roles.embedder)
    )
    if args.json:
        print(json.dumps([r.__dict__ | {"level": r.level} for r in rows], indent=1))
    else:
        for r in sorted(rows, key=lambda x: (x.role, x.score)):
            print(f"{r.level:8} {r.score:.2f}  {r.role:18} {r.concept}")
    if args.write:
        day = clock.today()  # a report: the calendar date, not the study day
        packs = linkmap.load_packs(runner.packs_dir(paths))
        extra = runner.side_files(
            paths,
            cfg,
            all_roles,
            _base()._embedder(rt, roles.embedder),
            packs,
            day,
            _base()._log,
        )
        roots = [r for r in cfgmod.notes_roots(cfg) if r.is_dir()]
        if roots:
            from workgraph.agents.study import notes_out

            side = notes_out.write_extra(roots[0], cfg.notes_dir, extra)
            status = "written"
            if cfg.notes_commit:
                status = notes_out.commit(
                    roots[0],
                    side,
                    "docs(study): notes coverage and concept map",
                    cfg.notes_push,
                )
            print(f"{', '.join(p.name for p in side)}: {status}")
    return 0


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


def _notes(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from pathlib import Path

    from workgraph.agents.study import kb

    cmd = args.notes_command
    if cmd in ("add", "remove"):
        target = str(Path(args.path).expanduser().resolve())
        if cmd == "add":
            if not Path(target).is_dir():
                raise ValueError(f"{target} is not a folder")
            if target not in cfg.notes_paths:
                cfg.notes_paths.append(target)
            if args.commit is not None:  # unchanged unless asked: a second
                cfg.notes_commit = args.commit  # folder must not flip them
            if args.push is not None:
                cfg.notes_push = args.push
            if args.pdf is not None:
                cfg.notes_pdf = args.pdf
        else:
            cfg.notes_paths = [p for p in cfg.notes_paths if p != target]
        cfgmod.save(paths, cfg)
        print(json.dumps(cfg.to_json()["notes"], indent=2))
        return 0
    if cmd == "pdfs":
        if not cfg.notes_pdf:
            print(
                "saving PDFs to the notes is off; turn it on with: workgraph "
                "agents study notes add <folder> --pdf"
            )
            return 1
        got = runner.publish_pdfs(paths, cfg, _base()._log)
        if not got:
            print("no notes folder: add one with `workgraph agents study notes add`")
            return 1
        print(f"{len(got['copied'])} PDF(s) saved ({got['status']})")
        return 0
    meta, _ = kb.load_index(paths)
    if cmd == "list":
        for p in cfg.notes_paths:
            print(p)
        print(f"index: {len(meta['files'])} files, {len(meta['chunks'])} chunks")
        return 0
    rt, roles = _base()._models(paths, cfg)
    if not roles.embedder:
        raise ValueError("no embedding model installed (e.g. qwen3-embedding:0.6b)")

    def embed(texts: list[str]) -> list[list[float]]:
        return list(rt.embed(roles.embedder, texts, timeout=300))

    roots = cfgmod.notes_roots(cfg)
    if not roots:
        raise ValueError(
            "no notes folder; add one: workgraph agents study notes add PATH"
        )
    if cmd == "index":
        from workgraph.agents.study import kb_context

        context = (  # one line about each changed file (contextual retrieval)
            kb_context.summarizer(_base()._RuntimeChat(rt), roles.writer, _base()._log)
            if roles.writer
            else None
        )
        counts = kb.build(
            paths,
            roots,
            {roots[0] / cfg.notes_dir},
            roles.embedder,
            embed,
            _base()._log,
            resize=True,  # an older, smaller index moves to kb.DIMS here
            context=context,
        )
        print(json.dumps(counts))
        return 0
    from workgraph.agents.study import kb_rerank

    rerank = kb_rerank.from_config(
        cfg.kb_rerank, cfg.kb_rerank_url, _base()._chat(rt), roles.writer, paths=paths
    )
    extra: dict[str, Any] = {"rerank": rerank, "log": _base()._log} if rerank else {}
    hits = kb.search(paths, args.query, embed, k=args.k, **extra)
    for h in hits:
        print(f"{h.score:.3f}  {h.file} > {h.heading}")
    if not getattr(args, "no_pages", False):
        from workgraph.agents.study import index_source

        found = index_source.pages(paths, args.query)
        if found:
            print("From your indexed pages (goal):")
            for pg in found:
                print(f"  {index_source.line(pg)}")
    return 0


def _sources(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    from workgraph.agents.study import sources

    today = clock.today()
    if args.check:
        sources.collect(
            paths, {"ai", "backend"}, today, max(cfg.fresh_days, 14), _base()._log
        )
    for line in sources.report(paths, today):
        print(line)
    window = f"last {cfg.fresh_days} days" if cfg.fresh_days else "off"
    print(
        f"fresh concepts: {window}; priority roles: "
        f"{', '.join(cfg.priority_roles) or '-'}; add or drop sources in "
        f"{cfgmod.study_dir(paths) / 'sources.toml'}"
    )
    return 0


def _roles(args: argparse.Namespace, paths: HubPaths, cfg: cfgmod.StudyConfig) -> int:
    done = {
        h.get("concept", "").lower()
        for h in runner.load_state(paths).get("history", [])
    }
    for rid, role in sorted(curriculum.load_roles(paths).items()):
        left = sum(1 for c in role.concepts if c.lower() not in done)
        mark = "*" if rid in cfg.roles else " "
        print(f"{mark} {rid:20} {left:3}/{len(role.concepts)} left  {role.title}")
    print(
        "* = in your rotation; add roles or concepts in",
        cfgmod.study_dir(paths) / "curriculum.toml",
    )
    return 0


HANDLERS = {
    "config": _config,
    "settings": _config,
    "notes": _notes,
    "sources": _sources,
    "roles": _roles,
    "basics": _basics,
    "fixes": _fixes,
    "coverage": _coverage,
}

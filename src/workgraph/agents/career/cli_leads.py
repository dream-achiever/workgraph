# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads`` (ADR-0083) and ``career jobs`` (G8.1)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import pipeline
from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import (
    applylink,
    board,
    digest,
    fetch,
    jobsites,
    rank,
    resumes,
    runner,
    serve,
    sources,
    tailor,
)
from workgraph.agents.career.leads import boards as board_state
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import fresh as freshmod
from workgraph.agents.career.leads import queue as queuemod
from workgraph.agents.career.leads.normalize import Lead, minutes_since
from workgraph.agents.career.store import read_obj, read_rows
from workgraph.agents.context import HubPaths
from workgraph.state import write_text_atomic

JOB = "career-leads"
FRESH_JOB = "career-leads-fresh"
FRESH_LANE = "leads"  # the fresh job's own schedule lane (Job.lane)
PREPARE_JOB = queuemod.PREPARE_JOB  # the apply queue's drafting job (ADR-0106)


def _log(msg: str) -> None:
    print(f"[{clock.local():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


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
    fr = ls.add_parser(
        "fresh",
        help="Just posted: read the cheap boards now, announce jobs posted minutes "
        "ago (the frequent job)",
    )
    fr.add_argument(
        "--notify", action="store_true", help="banner for jobs posted minutes ago"
    )
    fr.add_argument("--quiet", action="store_true", help="print only the summary line")
    pq = ls.add_parser(
        "prepare",
        help="Prepare the apply queue: the board's top leads with form, résumé, "
        "answers and (in model hours) drafts (ADR-0106)",
    )
    pq.add_argument(
        "--no-model", action="store_true", help="cheap pieces only, no drafts"
    )
    pq.add_argument(
        "--scheduled",
        action="store_true",
        help="run by the schedule: model work obeys the model hours",
    )
    pq.add_argument("--quiet", action="store_true", help="print only the summary")
    li = ls.add_parser(
        "list", help="The saved list (default: the latest run, new leads)"
    )
    li.add_argument("--day", help="YYYY-MM-DD")
    li.add_argument(
        "--all", action="store_true", help="every kept lead, not only new ones"
    )
    li.add_argument("--ai", action="store_true", help="AI leads only")
    li.add_argument("--json", action="store_true")
    ls.add_parser(
        "open",
        help="Open the board (one fixed URL to pin) in your Chrome profile",
    )
    sv = ls.add_parser("serve", help="Run the board server in the foreground")
    sv.add_argument("--port", type=int, help="default: config port")
    bd = ls.add_parser(
        "board", help="Keep the board server running at login (LaunchAgent)"
    )
    bd.add_argument("action", choices=["install", "remove", "status"])
    rv = ls.add_parser(
        "resolve", help="Find each lead's direct application form (ATS, employer)"
    )
    rv.add_argument("id", nargs="?", help="one lead (default: the board's leads)")
    rv.add_argument("--refresh", action="store_true", help="look again")
    fl = ls.add_parser("fill", help="A lead's form fields and what to type in each")
    fl.add_argument("id")
    fl.add_argument("--json", action="store_true")
    ap = ls.add_parser("applied", help="Mark a lead applied (the board's button)")
    ap.add_argument("id")
    ap.add_argument("--resume", default="", help="name of the résumé you sent")
    rs = ls.add_parser("resume", help="Your résumés; the board suggests one per lead")
    rss = rs.add_subparsers(dest="resume_command")
    ra = rss.add_parser("add", help="Add or replace a résumé")
    ra.add_argument("name")
    ra.add_argument("file", help=".pdf, .docx, .md or .txt")
    ra.add_argument(
        "--fits",
        default="",
        help="comma list of role words it is written for (e.g. evaluation,interview)",
    )
    ra.add_argument("--default", action="store_true", help="list it first")
    rss.add_parser("list", help="Résumés and the skills found in each")
    rr = rss.add_parser("remove")
    rr.add_argument("name")
    rg = rss.add_parser("suggest", help="Which résumé to send for one lead, and why")
    rg.add_argument("id")
    tl = ls.add_parser(
        "tailor",
        help="One-page A4 résumé PDFs per company and role family (one lead or "
        "the day's new leads)",
    )
    tl.add_argument("id", nargs="?", default="", help="lead id (default: all new)")
    tl.add_argument("--day", default="", help="YYYY-MM-DD (default: latest run)")
    tl.add_argument(
        "--resume", default="", help="base résumé name (default: suggested)"
    )
    sh = ls.add_parser("show", help="One lead in full")
    sh.add_argument("id")
    pr = ls.add_parser("promote", help="Add a lead to your pipeline at stage 'lead'")
    pr.add_argument("id")
    pr.add_argument("--next", default="apply", help="next action (default: apply)")
    pr.add_argument("--due", default="", help="YYYY-MM-DD")
    v = ls.add_parser(
        "vote",
        help="Up or down a lead (down = Not for me: that job only); "
        "'clear' takes a down vote back",
    )
    v.add_argument("id")
    v.add_argument("vote", choices=["up", "down", "clear"])
    so = ls.add_parser("sources", help="Sources, their last status; turn one on or off")
    so.add_argument("--on", action="append", default=[], metavar="NAME")
    so.add_argument("--off", action="append", default=[], metavar="NAME")
    so.add_argument(
        "--recheck",
        action="append",
        default=[],
        metavar="NAME",
        help="ask a board marked moved (HTTP 404/410) again on the next run",
    )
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
    c.add_argument(
        "--languages",
        help="comma list of languages you work in; a job title asking for another "
        "(Fluent in German, Spanish speakers) is dropped; '' = no check",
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
    c.add_argument(
        "--chrome-profile",
        help="Chrome profile for `leads open`: signed-in email or folder ('' = none)",
    )
    c.add_argument("--port", type=int, help="board port on 127.0.0.1")
    c.add_argument(
        "--search-provider",
        choices=["google", "brave", "off"],
        help="web search API for leads with no direct form (ADR-0086)",
    )
    c.add_argument(
        "--search-key",
        help="keychain:SERVICE/ACCOUNT or env:NAME holding the API key",
    )
    c.add_argument("--search-cx", help="Google Programmable Search engine id")
    c.add_argument("--search-per-day", type=int, help="query cap per day")
    c.add_argument("--at", help="HH:MM daily run time")
    c.add_argument("--days", help="run days: mon-fri, all (default) or mon,wed,...")
    c.add_argument("--max-per-day", type=int)
    c.add_argument("--max-age-days", type=int)
    c.add_argument("--notify", choices=["on", "off"])
    c.add_argument(
        "--queue-size",
        type=int,
        help='the board opens with "Today\'s N", the top N leads prepared to '
        "apply (0 = off)",
    )
    c.add_argument(
        "--autofill",
        choices=["on", "off"],
        help="the board offers a bookmark that fills an employer's application "
        "form from your answers and stops before Submit",
    )
    c.add_argument(
        "--tailor-dir",
        help="folder for tailored résumés, a folder per company ('' = the hub)",
    )
    c.add_argument(
        "--tailor",
        choices=["on", "off"],
        help="the daily run keeps a one-page A4 résumé per company and role family",
    )
    c.add_argument(
        "--model", choices=["on", "off"], help="local model reads unclear hours"
    )
    c.add_argument(
        "--any-hours",
        choices=["on", "off"],
        help="you work at any hour: posted hours never drop a lead",
    )
    c.add_argument(
        "--company-boards-any-age",
        choices=["on", "off"],
        help="a post still listed on a company's own board (Greenhouse, Lever, Ashby) "
        "is kept however old: the board lists open roles only",
    )
    c.add_argument(
        "--goal-contracts",
        choices=["on", "off"],
        help="AI-company contract work on code (coding, SWE, AI evaluation of code) "
        "passes the goal; non-tech gigs stay out",
    )
    c.add_argument(
        "--sort",
        choices=["goal", "pay"],
        help="goal: goal fit, AI, score (default); pay: best posted pay first",
    )
    c.add_argument(
        "--goal",
        choices=["off", "rank", "filter"],
        help="goal fit: rank goal-fit leads first, or filter out the rest",
    )
    c.add_argument(
        "--goal-roles",
        help="comma list of role families, '' = any "
        "(ai-engineer,agentic-ai,inference,forward-deployed,"
        "distributed-systems,software-engineer)",
    )
    c.add_argument(
        "--goal-levels", help="comma list of junior,mid,senior,staff,principal"
    )
    c.add_argument(
        "--goal-skip-roles",
        help="comma list of other jobs that are off-goal even when the title says "
        "software engineer, '' = none (frontend,mobile,test,crm,product-manager,"
        "people-manager,embedded,desktop,game-3d)",
    )
    c.add_argument(
        "--fresh-minutes",
        type=int,
        help="a job posted at most this many minutes ago goes first and is announced; "
        "0 = off (adds the frequent `career-leads-fresh` job on `schedule install`)",
    )
    c.add_argument(
        "--fresh-every-minutes", type=int, help="how often the fresh job runs (>= 5)"
    )
    c.add_argument(
        "--site-links",
        choices=["on", "off"],
        help="board links to searches on sign-in job sites (LinkedIn, Indeed, "
        "Glassdoor, Naukri, ...), opened in your browser, never fetched",
    )
    c.add_argument(
        "--site-queries",
        help="comma list of role searches for those links ('' = your include words)",
    )
    c.add_argument(
        "--bookmark-boards",
        choices=["on", "off"],
        help="company boards (Greenhouse, Lever, Ashby) in your --chrome-profile "
        "bookmarks become lead sources",
    )
    c.add_argument(
        "--auto-source-off",
        choices=["on", "off"],
        help="let the daily health check turn off a source that failed on each "
        "of the last 5 lists (default off: it only raises an issue and a todo)",
    )
    c.add_argument("--add-goal-company", action="append", default=[], metavar="NAME")
    c.add_argument("--remove-goal-company", action="append", default=[], metavar="NAME")
    s = ls.add_parser("schedule", help="Add or remove the daily `career-leads` job")
    s.add_argument("action", choices=["install", "remove", "print"])

    pf = sub.add_parser(
        "profile", help="Your facts for application forms (name, links, rate, ...)"
    )
    pfs = pf.add_subparsers(dest="profile_command")
    pfs.add_parser("show")
    pset = pfs.add_parser("set", help="Set one field ('' clears it)")
    pset.add_argument("key", choices=list(profmod.FIELDS))
    pset.add_argument("value")
    pfr = pfs.add_parser(
        "from-resume", help="Fill empty fields from a résumé (name, email, links)"
    )
    pfr.add_argument("file")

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
        "fresh": _fresh,
        "prepare": _prepare,
        "list": _list,
        "open": _open,
        "serve": _serve,
        "board": _board,
        "applied": _applied,
        "resolve": _resolve,
        "fill": _fill,
        "resume": _resume,
        "tailor": _tailor,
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
) -> tuple[Path, list[Lead]]:
    """The day's Markdown digest; the browser view is the board (ADR-0084)."""
    data = runner.load_day(paths, day)
    leads = _new_leads(data)
    md = runner.day_path(paths, day, "md")
    write_text_atomic(md, digest.markdown(day.isoformat(), cfg, leads, data))
    md.chmod(0o600)
    return md, leads


def models_open(paths: HubPaths, now: dt.datetime | None = None) -> bool:
    """Local models may run now: inside the model hours, not a WFH day or
    a holiday."""
    from workgraph.agents.hub import model_hours as hours

    now = now or clock.local()
    if hours.day_off(paths, now.date()):
        return False
    return hours.load_safe(paths).open_at(now)


def _run(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    from workgraph.agents.career import cli as career_cli

    model = None
    if cfg.use_model and not args.no_model and not models_open(paths):
        _log("model hours closed: rules only (no local model is asked)")
    elif cfg.use_model and not args.no_model:
        m = career_cli.try_models(paths, career_cfg)
        model = (m[0], m[1]) if m else None
    # boards found while looking up direct forms join today's sources
    cfg.companies = list(dict.fromkeys([*cfg.companies, *applylink.discovered(paths)]))
    res = runner.run(
        paths,
        cfg,
        model=model,
        alive=None if args.no_links else fetch.alive,
        log=_log,
        boards=bookmarked_boards(paths, cfg),
    )
    day = dt.date.fromisoformat(res.day)
    md, leads = write_outputs(paths, cfg, day)
    if leads and not args.no_links:
        get = fetch.cached(lcfg.leads_dir(paths) / "cache", 7 * 86400)
        found = applylink.resolve_many(paths, leads, get, searcher=searcher(paths, cfg))
        direct = sum(1 for x in found.values() if x.direct)
        _log(f"direct application forms: {direct} of {len(leads)}")
    if cfg.tailor and leads:
        made = tailor_leads(paths, cfg, leads)
        out = tailored_dir(paths, cfg)
        _log(f"tailored résumés: {len(made)} of {len(leads)} in {out}")
    if cfg.queue_size:  # drafts too when the model hours are open
        queue_step(paths, cfg, models=not args.no_model)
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
        print(f"board: {serve.url(cfg)} (`career leads open`)")
    if args.notify and cfg.notify:
        note = digest.notification(leads)
        if note:
            from workgraph.agents.hub import notifier

            try:
                if not notifier.post(paths, [note]) and notifier.in_quiet(paths):
                    _log("quiet hours: the notification is posted when they end")
            except (RuntimeError, OSError) as exc:
                _log(f"notification failed: {exc}")
    ok = len(errors) < max(1, len(res.status))
    return 0 if ok else 1  # fail only when every source failed


def prepare_queue(
    paths: HubPaths,
    cfg: lcfg.LeadsConfig,
    *,
    models: bool,
    now: dt.datetime | None = None,
) -> queuemod.Result:
    """Prepare the apply queue (ADR-0106). Drafts only when ``models`` and
    the model hours are open now (not a WFH day or a holiday)."""
    from workgraph.agents.career import cli as career_cli
    from workgraph.agents.career import config as career_config
    from workgraph.agents.hub import model_hours as hours
    from workgraph.agents.schedule import deadline

    now = now or clock.local()
    if not models or not cfg.use_model:
        is_open, why = False, "rules only (no model asked)"
    else:
        is_open = models_open(paths, now)
        why = (
            ""
            if is_open
            else (hours.day_off(paths, now.date()) or "model hours closed")
        )

    def get_model() -> tuple[Any, str] | None:
        m = career_cli.try_models(paths, career_config.load(paths))
        return (m[0], m[1]) if m else None

    get = fetch.cached(lcfg.leads_dir(paths) / "cache", cfg.refetch_hours * 3600)
    return queuemod.prepare(
        paths,
        cfg,
        fetch=get,
        models_open=is_open,
        closed_why=why,
        get_model=get_model,
        now=now,
        seconds_left=deadline.seconds_left,
        log=_log,
    )


def queue_step(paths: HubPaths, cfg: lcfg.LeadsConfig, *, models: bool) -> None:
    """The queue inside another run: its failure is reported, never fails
    that run (the leads are saved already)."""
    try:
        _log(prepare_queue(paths, cfg, models=models).line())
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        from workgraph import report

        report.exception(
            "career-leads", "prepare the apply queue", exc,
            handled=report.Handled.ISOLATE,
        )  # fmt: skip


def _prepare(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if not cfg.queue_size:
        print("the apply queue is off: `career leads config --queue-size 10`")
        return 0
    if args.scheduled:
        from workgraph.agents.hub import model_hours as hours

        hours.mark_background()
    res = prepare_queue(paths, cfg, models=not args.no_model)
    b = board.build(paths, cfg)
    print(res.line())
    print(b.queue_line)
    if not args.quiet:
        for i, it in enumerate(b.queue, 1):
            only = " (job-board link only)" if it.entry.get("board_only") else ""
            print(
                f"  {i:>2}. {it.status:8} {it.card.lead.title[:50]} — "
                f"{it.card.lead.company[:24]}{only}"
            )
    for p in res.problems:
        print(f"  not prepared: {p}")
    return 1 if res.problems and not res.prepared else 0


def bookmarked_boards(paths: HubPaths, cfg: lcfg.LeadsConfig) -> list[str]:
    """Company boards in your bookmarks (setting ``bookmark_boards``); [] when
    off or the bookmarks cannot be read."""
    if not cfg.bookmark_boards:
        return []
    try:
        return jobsites.from_bookmarks(cfg, paths.home)[0]
    except (OSError, ValueError) as exc:
        _log(f"bookmarks not read: {exc}")
        return []


def _fresh(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if not cfg.fresh_minutes:
        print("just posted is off: `career leads config --fresh-minutes 10`")
        return 0
    cfg.companies = list(dict.fromkeys([*cfg.companies, *applylink.discovered(paths)]))
    now = dt.datetime.now(dt.UTC)
    res = freshmod.run(
        paths, cfg, boards=bookmarked_boards(paths, cfg), now=now, log=_log
    )
    if res.new:
        get = fetch.cached(lcfg.leads_dir(paths) / "cache", 7 * 86400)
        applylink.resolve_many(paths, res.new, get)  # free steps; no web search
        if cfg.queue_size:  # a just-posted lead tops the queue: cheap pieces now
            queue_step(paths, cfg, models=False)
    errors = [k for k, v in res.status.items() if v.startswith("error")]
    print(
        f"{res.day}: {res.fetched} fetched from {len(res.status)} source(s), "
        f"{len(res.new)} just posted, {len(res.hot)} in the last "
        f"{cfg.fresh_minutes + cfg.fresh_every_minutes} min; "
        f"{len(errors)} source error(s)"
    )
    if not args.quiet:
        for x in res.new:
            age = freshmod.ago(minutes_since(x, now) or 0)
            print(f"  {age:>10}  {x.title} — {x.company}  {x.url}")
    if args.notify and cfg.notify:
        note = freshmod.notification(res.hot, now)
        if note:
            from workgraph.agents.hub import notifier

            try:
                notifier.post(paths, [note], click=serve.url(cfg))
            except (RuntimeError, OSError) as exc:
                _log(f"notification failed: {exc}")
    return 0 if len(errors) < max(1, len(res.status)) else 1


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
    link = serve.url(cfg)
    if not serve.running(cfg):
        started = serve.start_detached(cfg)
        if not started:
            raise ValueError(
                f"the board did not start on {link}; try "
                "`workgraph agents career leads serve` to see why"
            )
        if not serve.agent_installed(paths):
            print(
                "started the board for this login; keep it running with "
                "`workgraph agents career leads board install`"
            )
    cmd = serve.open_command(paths.home, cfg)
    print(link)
    if sys.platform == "darwin":
        subprocess.run(cmd, check=False, timeout=30)
    print("Pin it once: right-click the tab > Pin. It reloads itself after each run.")
    return 0


def searcher(paths: HubPaths, cfg: lcfg.LeadsConfig) -> Any:
    """The web-search step for leads with no direct form, or None when off."""
    if not cfg.search.provider:
        return None
    from workgraph.agents.career.leads import websearch

    try:
        search = websearch.make_search(cfg.search)
    except ValueError as exc:
        _log(f"web search skipped: {exc}")
        return None
    return lambda leads: websearch.find(
        paths, leads, search, cfg.search.per_day, _log, key_ref=cfg.search.key
    )


def board_leads(paths: HubPaths) -> list[Lead]:
    """The open leads the board lists (new in the last runs)."""
    cfg = lcfg.load(paths)
    b = board.build(paths, cfg)
    return [c.lead for c in (*b.new, *b.earlier, *b.board_only)]


def _resolve(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    leads = [runner.find_lead(paths, args.id)] if args.id else board_leads(paths)
    get = fetch.cached(lcfg.leads_dir(paths) / "cache", 7 * 86400)
    found = applylink.resolve_many(
        paths, leads, get, refresh=args.refresh, searcher=searcher(paths, cfg)
    )
    direct = 0
    for x in leads:
        link = found.get(x.id)
        if link is None:
            continue
        direct += link.direct
        mark = link.label() if link.direct else "board only"
        print(f"{x.id}  {mark:16} {x.title[:50]} — {x.company[:24]}")
        print(f"          {link.url}  ({link.how})")
    print(f"direct forms: {direct} of {len(leads)}")
    return 0


def _fill(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    data = serve.fill_data(paths, x.id)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    a = data["apply"]
    print(f"{x.title} — {x.company}")
    print(f"apply: {a['url']}  ({a['label']}; {a['how']})")
    resume = data.get("resume") or {}
    print(f"résumé: {resume.get('name', '-')}  {resume.get('path', '')}")
    print(f"fields: {data['source']}")
    for f in data["fields"]:
        star = " *" if f["required"] else ""
        answer = f["answer"] or ("[draft on the board]" if f["kind"] == "draft" else "")
        print(f"  {f['label'][:70]}{star}")
        print(f"      → {answer}" + (f"   ({f['note']})" if f["note"] else ""))
    if data["profile_missing"]:
        print(
            "profile missing: "
            + ", ".join(data["profile_missing"])
            + "  (workgraph agents career profile set KEY VALUE)"
        )
    return 0


def _profile(args: argparse.Namespace, paths: HubPaths, career_cfg: Any) -> int:
    cmd = getattr(args, "profile_command", None) or "show"
    if cmd == "set":
        profmod.set_value(paths, args.key, args.value)
    elif cmd == "from-resume":
        f = Path(args.file).expanduser()
        pdf = f.read_bytes() if f.suffix.lower() == ".pdf" else b""
        added = profmod.merge_seed(
            paths, profmod.from_resume(resumes.read_text(f), pdf)
        )
        print(f"added from the résumé: {', '.join(added) or 'nothing new'}")
    prof = profmod.load(paths)
    for key, what in profmod.FIELDS.items():
        print(f"{key:16} {prof.get(key, '-'):40}  {what}")
    print(f"file: {profmod.profile_path(paths)}")
    return 0


def _serve(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    serve.serve(paths, args.port or cfg.port, log=_log)
    return 0


def _board(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if args.action == "install":
        plist = serve.install_agent(paths)
        print(f"installed {plist}; board on {serve.url(cfg)}")
    elif args.action == "remove":
        gone = serve.remove_agent(paths)
        print("removed the board LaunchAgent" if gone else "no board LaunchAgent")
    else:
        agent = "installed" if serve.agent_installed(paths) else "not installed"
        live = "answers" if serve.running(cfg) else "does not answer"
        print(f"LaunchAgent: {agent}; {serve.url(cfg)} {live}")
    return 0


def _applied(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    x = runner.find_lead(paths, args.id)
    res = serve.act(paths, "applied", {"id": x.id, "resume": args.resume})
    print(f"applied: {res['job']} {x.title} — {x.company}")
    return 0


def _resume(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    cmd = getattr(args, "resume_command", None) or "list"
    if cmd == "add":
        f = Path(args.file).expanduser().resolve()
        resumes.read_text(f)  # fails early on a missing file or reader
        fits = [w.strip().lower() for w in args.fits.split(",") if w.strip()]
        new = resumes.Resume(args.name.strip(), str(f), fits)
        rest = [r for r in cfg.resumes if r.name.lower() != new.name.lower()]
        cfg.resumes = [new, *rest] if args.default or not rest else [*rest, new]
        lcfg.save(paths, cfg)
        print(f"saved résumé {new.name}: {f}")
        cmd = "list"
    if cmd == "remove":
        before = len(cfg.resumes)
        cfg.resumes = [r for r in cfg.resumes if r.name != args.name]
        if len(cfg.resumes) == before:
            raise ValueError(f"no résumé named {args.name!r}")
        lcfg.save(paths, cfg)
        print(f"removed résumé {args.name}")
        return 0
    words = board.vocab(cfg)
    terms = board.resume_terms(paths, cfg, words)
    if cmd == "suggest":
        x = runner.find_lead(paths, args.id)
        s = resumes.suggest(x, cfg.resumes, terms, words)
        if s is None:
            print("no résumés yet: `career leads resume add NAME FILE`")
            return 0
        print(f"{x.title} — {x.company}")
        print(f"  apply with: {s.name}  (score {s.score})  {s.path}")
        print(f"  role words: {', '.join(s.fits) or '-'}")
        print(f"  matches:    {', '.join(s.matched) or '-'}")
        print(f"  post asks, résumé lacks: {', '.join(s.missing) or '-'}")
        for name, score in s.others:
            print(f"  other: {name} (score {score})")
        return 0
    if not cfg.resumes:
        print("no résumés yet: `career leads resume add NAME FILE [--fits a,b]`")
    for i, r in enumerate(cfg.resumes):
        found = [resumes.label(t) for t in terms.get(r.name, [])]
        flag = " (default)" if i == 0 else ""
        ok = "" if r.file().is_file() else "  MISSING FILE"
        print(f"{r.name}{flag}: {r.path}{ok}")
        print(f"  fits: {', '.join(r.fits) or '-'}")
        print(f"  skills found ({len(found)}): {', '.join(found) or '-'}")
    return 0


def tailored_dir(paths: HubPaths, cfg: lcfg.LeadsConfig | None = None) -> Path:
    """The folder of tailored résumés (``config.tailored_dir``)."""
    return lcfg.tailored_dir(paths, cfg)


def tailor_leads(
    paths: HubPaths,
    cfg: lcfg.LeadsConfig,
    leads: list[Lead],
    resume: str = "",
) -> dict[str, Path]:
    """Tailored one-page PDFs, one per company and role family, from the
    résumé suggested for the first post (or the one named)."""
    words = board.vocab(cfg)
    terms = board.resume_terms(paths, cfg, words)
    named = next((r for r in cfg.resumes if r.name == resume), None)
    if resume and named is None:
        raise ValueError(f"no résumé named {resume!r}")

    def pick(lead: Lead) -> resumes.Suggestion | None:
        if named is not None:
            return resumes.Suggestion(named.name, named.path, [], [], [], 0, [])
        return resumes.suggest(lead, cfg.resumes, terms, words)

    if cfg.goal.on:  # no résumé for a post outside the goal
        leads = [x for x in leads if not x.goal_why.startswith("off-goal")]
    return tailor.make_many(leads, pick, words, tailored_dir(paths, cfg), _log)


def _tailor(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    if not cfg.resumes:
        print("no résumés yet: `career leads resume add NAME FILE`")
        return 1
    if args.id:
        leads = [runner.find_lead(paths, args.id)]
        day = lcfg.today(cfg)
    else:
        found = (
            dt.date.fromisoformat(args.day) if args.day else runner.latest_day(paths)
        )
        if found is None:
            print("no leads yet: `career leads run`")
            return 1
        day = found
        leads = _new_leads(runner.load_day(paths, day))
    made = tailor_leads(paths, cfg, leads, args.resume)
    for lead in leads:
        f = made.get(lead.id)
        print(f"{'ok  ' if f else 'skip'} {lead.title} — {lead.company}: {f or '-'}")
    print(f"{len(made)} of {len(leads)} written to {tailored_dir(paths, cfg)}")
    return 0 if made or not leads else 1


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
    if args.vote == "clear":
        x = runner.find_lead(paths, args.id)
        n = runner.unvote(paths, x.id)
        print(f"cleared {n} down vote(s): {x.title} — {x.company}")
        return 0
    x = runner.vote(paths, args.id, args.vote == "up")
    print(f"voted {args.vote}: {x.title} — {x.company}")
    return 0


def _sources(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    # bookmarked company boards are sources too (before 2026-12-19 `--off` of
    # one was refused as unknown and the list left them out)
    every = sources.all_sources(cfg, bookmarked_boards(paths, cfg))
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
    ):
        value = getattr(args, flag, None)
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
        name=FRESH_JOB,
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
        lane=FRESH_LANE,
    )


def prepare_job(cfg: lcfg.LeadsConfig) -> Any:
    """The apply queue's drafting job (ADR-0106): local models, so it starts
    only inside the model hours; hourly, to finish what the daily run left."""
    from workgraph.agents.schedule.model import Job, Step

    return Job(
        name=PREPARE_JOB,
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
        requires=["network"],
        notify="failure",
        writes=["~/.agents/career"],
        models=True,
    )


def _schedule(
    args: argparse.Namespace, paths: HubPaths, cfg: lcfg.LeadsConfig, career_cfg: Any
) -> int:
    from workgraph.agents.schedule.model import load_jobs, save_jobs

    job = leads_job(cfg)
    if args.action == "print":
        print(json.dumps(job.to_json(), indent=2))
        if cfg.fresh_minutes:
            print(json.dumps(fresh_job(cfg).to_json(), indent=2))
        if cfg.queue_size:
            print(json.dumps(prepare_job(cfg).to_json(), indent=2))
        return 0
    jobs = load_jobs(paths)
    if args.action == "remove":
        jobs.pop(JOB, None)
        jobs.pop(FRESH_JOB, None)
        jobs.pop(PREPARE_JOB, None)
        save_jobs(paths, jobs)
        print(f"removed job {JOB} (and {FRESH_JOB}, {PREPARE_JOB})")
        return 0
    job.validate()
    jobs[JOB] = job
    if cfg.fresh_minutes:
        fj = fresh_job(cfg)
        fj.validate()
        jobs[FRESH_JOB] = fj
    else:
        jobs.pop(FRESH_JOB, None)  # just posted turned off
    if cfg.queue_size:
        pj = prepare_job(cfg)
        pj.validate()
        jobs[PREPARE_JOB] = pj
    else:
        jobs.pop(PREPARE_JOB, None)  # the apply queue turned off
    save_jobs(paths, jobs)
    when = ",".join(cfg.days) if cfg.days else "daily"
    print(f"added job {JOB}: {when} at {cfg.at} (missed: on wake the same day)")
    if cfg.fresh_minutes:
        print(f"added job {FRESH_JOB}: every {cfg.fresh_every_minutes} min")
    if cfg.queue_size:
        print(
            f"added job {PREPARE_JOB}: every {queuemod.PREPARE_EVERY_MINUTES} min "
            "inside the model hours (drafts for the apply queue)"
        )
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
    today = _today(paths)
    for j in pipeline.overdue_first(jobs, today):
        late = pipeline.due_text(j, today).startswith("overdue")
        nxt = (
            f"  next: {j.get('next_action')}"
            + (
                f", {pipeline.due_text(j, today)}"
                if late
                else (f" by {j['due']}" if j.get("due") else "")
            )
            if j.get("next_action")
            else ""
        )
        print(f"{j['id']}  {j['stage']:8} {j['title']} — {j['company']}{nxt}")
        if j.get("url"):
            print(f"          {j['url']}")
    return 0


def _today(paths: HubPaths) -> dt.date:
    """The developer's date in the leads config's zone (laptop clock)."""
    try:
        return lcfg.today(lcfg.load(paths))
    except ValueError:  # a broken leads config: the laptop's own date
        return clock.today()


HANDLERS = {"leads": _leads, "jobs": _jobs, "profile": _profile}

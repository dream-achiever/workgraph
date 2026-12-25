# SPDX-License-Identifier: Apache-2.0
"""``workgraph agents career leads`` (ADR-0083) and ``career jobs`` (G8.1)."""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import pipeline
from workgraph.agents.career import profile as profmod
from workgraph.agents.career.leads import (
    applylink as applylink,
)
from workgraph.agents.career.leads import (
    board,
    digest,
    fetch,
    jobsites,
    runner,
)
from workgraph.agents.career.leads import boards as board_state  # noqa: F401
from workgraph.agents.career.leads import config as lcfg
from workgraph.agents.career.leads import fresh as freshmod  # noqa: F401
from workgraph.agents.career.leads import queue as queuemod
from workgraph.agents.career.leads import (
    rank as rank,
)
from workgraph.agents.career.leads import (
    resumes as resumes,
)
from workgraph.agents.career.leads import (
    serve as serve,
)
from workgraph.agents.career.leads import (
    sources as sources,
)
from workgraph.agents.career.leads import (
    tailor as tailor,
)
from workgraph.agents.career.leads.normalize import Lead
from workgraph.agents.career.leads.normalize import minutes_since as minutes_since
from workgraph.agents.career.store import read_obj as read_obj
from workgraph.agents.career.store import read_rows as read_rows
from workgraph.agents.context import HubPaths
from workgraph.agents.schedule.action import add_action_argument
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
    c.add_argument(
        "--fresh-hold-during-study",
        choices=["on", "off"],
        help='hold "just posted" banners during your study windows and send '
        "one grouped banner when a window ends (the board shows the jobs at once)",
    )
    c.add_argument(
        "--fresh-study-window",
        action="append",
        metavar="WINDOW",
        help='a study window, repeatable; replaces the list: "HH:MM-HH:MM" every '
        'day or "Mon-Fri 09:00-17:30" ("" clears)',
    )
    c.add_argument("--add-goal-company", action="append", default=[], metavar="NAME")
    c.add_argument("--remove-goal-company", action="append", default=[], metavar="NAME")
    s = ls.add_parser("schedule", help="Add or remove the daily `career-leads` job")
    add_action_argument(s)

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


# ---------------------------------------------------------------------- jobs


def _today(paths: HubPaths) -> dt.date:
    """The developer's date in the leads config's zone (laptop clock)."""
    try:
        return lcfg.today(lcfg.load(paths))
    except ValueError:  # a broken leads config: the laptop's own date
        return clock.today()


# The commands live in a module per group (run, board, apply, config, jobs);
# this module keeps every name, so old imports and patches keep working. At the
# end: each group module reads this one at call time (no import cycle).
from workgraph.agents.career import (  # noqa: E402
    cli_leads_apply,
    cli_leads_board,
    cli_leads_config,
    cli_leads_jobs,
    cli_leads_run,
)

_run = cli_leads_run._run
_prepare = cli_leads_run._prepare
_fresh = cli_leads_run._fresh
_list = cli_leads_board._list
_open = cli_leads_board._open
_serve = cli_leads_board._serve
_board = cli_leads_board._board
_applied = cli_leads_board._applied
_show = cli_leads_board._show
_promote = cli_leads_board._promote
_vote = cli_leads_board._vote
_resolve = cli_leads_apply._resolve
_fill = cli_leads_apply._fill
_resume = cli_leads_apply._resume
tailored_dir = cli_leads_apply.tailored_dir
tailor_leads = cli_leads_apply.tailor_leads
_tailor = cli_leads_apply._tailor
_sources = cli_leads_config._sources
_stats = cli_leads_config._stats
resume_skills = cli_leads_config.resume_skills
_config = cli_leads_config._config
leads_job = cli_leads_config.leads_job
fresh_job = cli_leads_config.fresh_job
prepare_job = cli_leads_config.prepare_job
_schedule = cli_leads_config._schedule
_jobs = cli_leads_jobs._jobs
_profile = cli_leads_jobs._profile

HANDLERS = {"leads": _leads, "jobs": _jobs, "profile": _profile}

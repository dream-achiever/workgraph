# SPDX-License-Identifier: Apache-2.0
"""The one leads page a pinned browser tab keeps open (ADR-0084).

Built fresh on every request from the saved runs, the pipeline and the votes:

* **New today**: the latest run's new leads you have not acted on;
* **Still open**: new leads from the last ``EARLIER_DAYS`` runs, same rule;
* **Applied**: leads you marked applied, with the résumé you sent.

Each open lead names the résumé to send (``resumes.suggest``). Post text is
a stranger's and is escaped; the page's buttons carry a per-server token.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
from dataclasses import dataclass, field
from typing import Any, cast

from workgraph.agents.career import pipeline
from workgraph.agents.career.leads import (
    applylink,
    applytime,
    fresh,
    jobsites,
    rank,
    resumes,
    runner,
    websearch,
)
from workgraph.agents.career.leads import config as cfgmod
from workgraph.agents.career.leads import gone as gonemod
from workgraph.agents.career.leads.board_assets import _CSS as _CSS
from workgraph.agents.career.leads.board_assets import _JS as _JS
from workgraph.agents.career.leads.board_assets import _QUEUE_CSS as _QUEUE_CSS
from workgraph.agents.career.leads.board_assets import _QUEUE_JS as _QUEUE_JS
from workgraph.agents.career.leads.digest import is_ai, line
from workgraph.agents.career.leads.normalize import Lead, minutes_since
from workgraph.agents.career.store import career_dir, read_obj
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

EARLIER_DAYS = gonemod.DAYS  # 7: the runs whose open leads the board shows
APPLIED_SHOWN = 30


@dataclass
class Card:
    lead: Lead
    day: str  # the run that first listed it
    suggestion: resumes.Suggestion | None = None
    job: dict[str, Any] | None = None
    link: applylink.ApplyLink | None = None  # the employer's form, when found
    skipped: bool = False  # marked "Not for me"; shown only to bring it back
    questions: bool = False  # website index on: "Interview questions" section
    # a "just posted" lead with no direct form: kept in its section, applied
    # to on the job board (the fresh run looks no form up)
    on_board: bool = False


@dataclass
class Board:
    day: str = ""
    generated: str = ""
    today: str = ""
    new: list[Card] = field(default_factory=list)
    earlier: list[Card] = field(default_factory=list)
    applied: list[Card] = field(default_factory=list)
    board_only: list[Card] = field(default_factory=list)  # no direct form found
    skipped: list[Card] = field(default_factory=list)  # "Not for me", can come back
    resumes: list[resumes.Resume] = field(default_factory=list)
    search_problem: str = ""  # why web search stopped early in the last run
    just_posted: list[Card] = field(default_factory=list)  # today's fresh run
    fresh_generated: str = ""  # when the fresh run last added a lead
    sites: list[jobsites.SiteLinks] = field(default_factory=list)  # sign-in sites
    now: dt.datetime | None = None  # for "posted N min ago"
    pace: str = ""  # minutes per application and this week's count (applytime)
    # the prepared apply queue (queue.py, ADR-0106); empty when queue_size = 0
    queue: list[Any] = field(default_factory=list)  # queue.Item, board order
    queue_line: str = ""  # ready / waiting for model hours / next drafting run
    queue_stamp: str = ""  # queue.json "updated"

    def stamp(self) -> str:
        """Changes when the page would: a new run, a new "just posted" lead,
        a new day, or (queue on) a newly prepared lead."""
        base = f"{self.day}|{self.generated}|{self.today}|{self.fresh_generated}"
        return f"{base}|{self.queue_stamp}" if self.queue_stamp else base


def vocab(cfg: cfgmod.LeadsConfig) -> list[str]:
    base = [str(s) for s in rank.words()["skills"]]
    return list(dict.fromkeys([*base, *(s.lower() for s in cfg.skills)]))


def resume_terms(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, words: list[str]
) -> dict[str, list[str]]:
    cache = career_dir(paths) / "resume-terms.json"
    return {r.name: resumes.terms_for(r, words, cache) for r in cfg.resumes}


def build(
    paths: HubPaths, cfg: cfgmod.LeadsConfig, now: dt.datetime | None = None
) -> Board:
    board = Board(today=cfgmod.today(cfg, now).isoformat(), resumes=cfg.resumes)
    board.now = now or dt.datetime.now(dt.UTC)
    board.pace = applytime.summary(paths, cfg, pipeline.load(paths)["jobs"], board.now)
    if cfg.site_links:
        board.sites = jobsites.links(cfg, jobsites.from_bookmarks(cfg)[1])
    if cfg.search.provider:
        board.search_problem = websearch.problem(paths)
    folder = cfgmod.leads_dir(paths)
    files = (
        sorted(folder.glob("????-??-??.json"), reverse=True)[:EARLIER_DAYS]
        if folder.is_dir()
        else []
    )
    fresh_dir = cfgmod.fresh_dir(paths)
    fresh = (
        sorted(fresh_dir.glob("????-??-??.json"), reverse=True)[:EARLIER_DAYS]
        if fresh_dir.is_dir()
        else []
    )
    if not files and not fresh:
        return board
    latest = read_obj(files[0]) if files else {}
    if files:
        board.day, board.generated = files[0].stem, str(latest.get("generated", ""))
    # today's "just posted" leads first; earlier days' join "Still open"
    ordered = [
        *((f, board.just_posted) for f in fresh if f.stem == board.today),
        *((f, board.new if f == files[0] else board.earlier) for f in files),
        *((f, board.earlier) for f in fresh if f.stem != board.today),
    ]
    hidden = runner.rejected_ids(paths)
    deleted = gonemod.load(paths)  # deleted openings are never shown
    jobs = pipeline.by_lead(paths)
    links = applylink.load(paths)
    words = vocab(cfg)
    terms = resume_terms(paths, cfg, words)
    shown: set[str] = set()
    for f, section in ordered:
        data = latest if files and f == files[0] else read_obj(f)
        if section is board.just_posted:
            board.fresh_generated = str(data.get("generated", ""))
        new_ids = set(data.get("new_ids") or [])
        for raw in data.get("leads") or []:
            lead = Lead.from_json(raw)
            if lead.id not in new_ids or lead.id in shown or lead.id in deleted:
                continue
            shown.add(lead.id)
            if lead.id in hidden:
                board.skipped.append(Card(lead, f.stem, skipped=True))
                continue
            link = links.get(lead.id)
            if rank.off_now(lead, cfg, link.where if link else ""):
                continue  # today's rules (goal, words, employer's location) drop it
            job = jobs.get(lead.id)
            if job and job.get("stage") != "lead":
                continue  # listed under Applied, from the pipeline
            card = Card(
                lead,
                f.stem,
                resumes.suggest(lead, cfg.resumes, terms, words),
                link=links.get(lead.id),
            )
            if card.link is not None and not card.link.direct:
                if section is board.just_posted:  # fast beats a direct form
                    card.on_board = True
                    section.append(card)
                else:  # the daily-run sections, as before
                    board.board_only.append(card)
            else:  # direct, or not looked up yet (`career leads resolve`)
                section.append(card)
    board.just_posted.sort(key=lambda c: c.lead.posted_at, reverse=True)
    for job in sorted(
        (j for j in jobs.values() if j.get("stage") != "lead"),
        key=lambda j: str(j.get("updated", "")),
        reverse=True,
    )[:APPLIED_SHOWN]:
        stub = Lead(
            source=str(job.get("source", "")),
            label=str(job.get("source", "")),
            url=str(job.get("url", "")),
            title=str(job.get("title", "")),
            company=str(job.get("company", "")),
            id=str(job.get("lead", "")),
        )
        board.applied.append(Card(stub, str(job.get("created", ""))[:10], job=job))
    if index_on(paths):
        for c in (*board.just_posted, *board.new, *board.earlier, *board.applied,
                  *board.board_only):  # fmt: skip
            c.questions = True
    if cfg.queue_size:
        from workgraph.agents.career.leads import queue as queuemod

        board.queue = queuemod.items(paths, cfg, board)
        board.queue_line = queuemod.line(paths, board.queue, board.now)
        board.queue_stamp = queuemod.updated(paths)
    return board


def index_on(paths: HubPaths) -> bool:
    """The website index is on and has sites (``study.index_source``)."""
    index_source = feature_hooks.load("study.index_source")

    try:
        return cast(bool, index_source.enabled(paths))
    except Exception:  # c) the index is optional: the board never breaks on it
        from workgraph import report

        report.exception(
            "career-board",
            "check the website index",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return False


# ------------------------------------------------------------------ render


def _resume_block(card: Card, rs: list[resumes.Resume]) -> str:
    e = html.escape
    s = card.suggestion
    if not rs:
        return (
            '<div class="cv">No résumés yet: <code>workgraph agents career leads '
            "resume add NAME FILE</code></div>"
        )
    if s is None:
        return ""
    bits = [f"Apply with <b>{e(s.name)}</b>"]
    if s.fits:
        bits.append(f"role: {e(', '.join(s.fits))}")
    if s.matched:
        bits.append(f"matches {e(', '.join(s.matched[:8]))}")
    if not s.matched and not s.fits:
        bits.append("no skill overlap; your default")
    out = " · ".join(bits)
    if s.missing:
        out += (
            f' · <span class="miss">post asks, résumé lacks: '
            f"{e(', '.join(s.missing))}</span>"
        )
    return f'<div class="cv">{out}</div>'


def _select(card: Card, rs: list[resumes.Resume]) -> str:
    if not rs:
        return ""
    e = html.escape
    pick = card.suggestion.name if card.suggestion else rs[0].name
    opts = "".join(
        f'<option value="{e(r.name, quote=True)}"'
        f"{' selected' if r.name == pick else ''}>{e(r.name)}</option>"
        for r in rs
    )
    return (
        f'<select aria-label="résumé sent">{opts}</select>'
        '<button data-act="reveal" title="Show the file in Finder to attach it">'
        "Show file</button>"
    )


_COPY_OF = re.compile(r"^\s*copy of\s+", re.I)


def shown_title(title: str) -> str:
    """The title as the board shows it: without a recruiter's "Copy of" prefix.

    Display only; the stored title (and so the job id) never changes.
    """
    return _COPY_OF.sub("", title) or title


def _posted(card: Card, now: dt.datetime | None, hot_minutes: int) -> str:
    """ " · posted 7 min ago" (bold when inside the "just posted" window)."""
    age = minutes_since(card.lead, now) if now else None
    if age is None:
        return ""
    text = f"posted {fresh.ago(age)}"
    if hot_minutes and age <= hot_minutes:
        return f' · <b class="hot">{html.escape(text)} — apply first</b>'
    return f" · {html.escape(text)}"


def _card(
    card: Card,
    rs: list[resumes.Resume],
    now: dt.datetime | None = None,
    hot_minutes: int = 0,
) -> str:
    e = html.escape
    x = card.lead
    ai = '<span class="ai">AI</span>' if is_ai(x) else ""
    fit = ' class="fit"' if x.night in ("async", "fit") else ""
    link = card.link
    target = link.url if link and link.direct else x.url
    title = e(shown_title(x.title))
    head = (
        f'<a class="t" href="{e(target, quote=True)}" rel="noopener noreferrer" '
        f'target="_blank">{title}</a> <span class="co">— {e(x.company)}</span>{ai}'
    )
    if card.skipped:
        return (
            f'<div class="card" data-id="{e(x.id, quote=True)}">{head}'
            f'<div class="row"><span class=meta>listed {e(card.day)}</span>'
            '<button data-act="unskip">Bring back</button></div></div>'
        )
    if card.job is not None:
        j = card.job
        used = f" with {e(str(j['resume']))}" if j.get("resume") else ""
        undo = (
            '<button data-act="undo">Undo</button>'
            if j.get("stage") == "applied"
            else ""
        )
        return (
            f'<div class="card" data-id="{e(x.id, quote=True)}">{head}'
            f'<div class="row"><span class="done">{e(str(j.get("stage", "")))}'
            f"</span><span class=meta>{e(card.day)}{used}</span>{undo}</div>"
            f"{_questions_block(card)}</div>"
        )
    return (
        f'<div class="card" data-id="{e(x.id, quote=True)}">{head}'
        f'<div class="meta"><span{fit}>{e(line(x))}</span> · via {e(x.label)}'
        f" · listed {e(card.day)}{_posted(card, now, hot_minutes)}</div>"
        f'<div class="meta">{e("; ".join(x.reasons))}</div>'
        f"{_apply_block(card)}"
        f"{_resume_block(card, rs)}"
        f"{_questions_block(card)}"
        '<details class="fill"><summary>What to fill in</summary>'
        '<div class="fillbody">Loading…</div></details>'
        f'<div class="row">{_select(card, rs)}'
        '<button class="go" data-act="applied">I applied</button>'
        '<button data-act="skip">Not for me</button></div></div>'
    )


def _questions_block(card: Card) -> str:
    """Questions the company asked, for this role first, loaded when opened
    (``GET /api/questions``, from the website index); "" without an index."""
    x = card.lead
    if not card.questions or not x.company.strip():
        return ""
    e = html.escape
    return (
        f'<details class="iq" data-company="{e(x.company, quote=True)}" '
        f'data-role="{e(x.title, quote=True)}"><summary>Interview questions at '
        f'{e(x.company)}</summary><div class="iqbody">Loading…</div></details>'
    )


def _apply_block(card: Card) -> str:
    e = html.escape
    link, x = card.link, card.lead
    if link is None:
        return (
            '<div class="cv miss">Direct form not looked up yet '
            "(<code>career leads resolve</code>)</div>"
        )
    if not link.direct and card.on_board:
        return (
            f'<div class="cv"><a class="apply" data-open="1" href="'
            f'{e(x.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"Apply on the job board ({e(x.label)}) ↗</a>"
            ' <span class="meta">no direct form looked up yet</span></div>'
        )
    if not link.direct:
        return (
            f'<div class="cv miss">No direct form found: <a data-open="1" href="'
            f'{e(x.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{e(x.label)} page</a></div>"
        )
    return (
        f'<div class="cv"><a class="apply" data-open="1" '
        f'href="{e(link.url, quote=True)}" '
        f'target="_blank" rel="noopener noreferrer">Apply on {e(link.label())} ↗</a>'
        f' <span class="meta">{e(link.how)}</span></div>'
    )


def _section(
    title: str,
    cards: list[Card],
    rs: list[resumes.Resume],
    empty: str,
    now: dt.datetime | None = None,
    hot_minutes: int = 0,
) -> str:
    body = "".join(_card(c, rs, now, hot_minutes) for c in cards) or (
        f'<p class="empty">{empty}</p>'
    )
    return f"<h2>{html.escape(title)} ({len(cards)})</h2>{body}"


def _sites(rows: list[jobsites.SiteLinks]) -> str:
    """Searches on job sites that need your sign-in: links only, opened in
    this browser; workgraph never reads these sites."""
    if not rows:
        return ""
    e = html.escape
    out = []
    for row in rows:
        links = " · ".join(
            f'<a href="{e(url, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer">{e(text)}</a>'
            for text, url in row.links
        )
        notes = [n for n in (row.newest, row.site.note) if n]
        if row.bookmarked:
            notes.append(f"{row.bookmarked} in your bookmarks")
        meta = f' <span class="meta">({e("; ".join(notes))})</span>' if notes else ""
        out.append(f"<li><b>{e(row.site.label)}</b>: {links}{meta}</li>")
    return (
        '<details class="sites" open><summary>Search job sites that need your '
        f'sign-in ({len(rows)})</summary><ul class="sites">{"".join(out)}</ul>'
        '<p class="meta">Links only: they open in this browser, signed in as you. '
        "workgraph never reads these sites.</p></details>"
    )


def render(board: Board, cfg: cfgmod.LeadsConfig, token: str) -> str:
    e = html.escape
    rs = board.resumes
    hot = cfg.fresh_minutes
    just = (
        _section(
            f"Just posted (last {fresh.WINDOW_HOURS} h, newest first)",
            board.just_posted,
            rs,
            "Nothing new since the last daily run.",
            board.now,
            hot,
        )
        if hot or board.just_posted
        else ""
    )
    sites = _sites(board.sites)
    if not board.day and not board.just_posted:
        main = (
            '<p class="empty">No runs yet: <code>workgraph agents career leads run'
            "</code></p>" + sites
        )
    else:
        stale = (
            f' · <span class="miss">last run {e(board.day or "none")}, not today</span>'
            if board.day != board.today
            else ""
        )
        main = (
            f'<p class="sub">Window {e(cfg.window)} ({e(cfg.zone_name())}) · '
            f"latest run {e(board.day)}{stale} · {len(board.new)} new · "
            f"{sum(1 for c in board.new if is_ai(c.lead))} AI</p>"
            + (f'<p class="sub pace">{e(board.pace)}</p>' if board.pace else "")
            + (_queue_section(board, rs) if cfg.queue_size else "")
            + '<p class="hint"><b>Apply on …</b> opens the employer\'s own form. '
            "<b>What to fill in</b> lists its fields with your answers to copy. "
            "<b>Interview questions</b> shows what the company asked, this role "
            "first, from interview pages in your website index. Then click "
            "<b>I applied</b>: it moves to Applied and into "
            "<code>career jobs</code> with a follow-up in 7 days.</p>"
            + (_fill_bookmark(cfg) if cfg.autofill else "")
            + just
            + sites
            + _section(
                "New today", board.new, rs, "Nothing new in this run.", board.now, hot
            )
            + _section(
                "Still open",
                board.earlier,
                rs,
                f"Nothing left from the last {EARLIER_DAYS} runs.",
                board.now,
                hot,
            )
            + _section("Applied", board.applied, rs, "Nothing marked applied yet.")
            + (
                f'<p class="miss">Web search for direct forms stopped: '
                f"{e(board.search_problem)}</p>"
                if board.search_problem
                else ""
            )
            + (
                f'<details class="later"><summary>Board page only '
                f"({len(board.board_only)}): no direct form found</summary>"
                + "".join(_card(c, rs) for c in board.board_only)
                + "</details>"
                if board.board_only
                else ""
            )
            + (
                f'<details class="skipped"><summary>Not for me '
                f"({len(board.skipped)}): only these jobs are hidden, never their "
                "company</summary>"
                + "".join(_card(c, rs) for c in board.skipped)
                + "</details>"
                if board.skipped
                else ""
            )
        )
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f'<meta name="board-token" content="{e(token, quote=True)}">'
        f'<meta name="board-stamp" content="{e(board.stamp(), quote=True)}">'
        f'<meta name="board-poll" content="{60 if hot else 600}">'
        '<link rel=icon href="data:,">'
        f"<title>Job leads</title><style>{_CSS}</style></head><body>"
        f'<h1>Job leads</h1><main id="board">{main}</main>'
        f"<script>{_JS}</script>"
        + (f"<script>{_QUEUE_JS}</script>" if cfg.queue_size else "")
        + "</body></html>\n"
    )


def _fill_bookmark(cfg: cfgmod.LeadsConfig) -> str:
    """The one-click fill bookmark (ADR-0107): drag it to the bookmarks bar."""
    from workgraph.agents.career.leads import autofill

    href = autofill.bookmarklet(f"http://127.0.0.1:{cfg.port}")
    return (
        '<p class="hint fill">Fill forms in one click: drag '
        f'<a class="bmk" href="{html.escape(href, quote=True)}" '
        'style="font-weight:600;padding:2px 8px;border:1px solid var(--acc);'
        'border-radius:6px;text-decoration:none" '
        'title="Drag me to the bookmarks bar">Fill with workgraph</a> to your '
        "bookmarks bar. On a Greenhouse, Lever or Ashby application page (or an "
        "employer's own form) click it: it fills your answers and the résumé, "
        "outlines each field green (filled) or orange (left for you, with the "
        "reason) and <b>never submits</b>. Check the form, submit it yourself, "
        "then <b>Mark as applied</b> in the small workgraph window.</p>"
    )


# ------------------------------------------------------------ apply queue


def _queue_status(status: str, entry: dict[str, Any], qline: str) -> str:
    e = html.escape
    if status == "ready":
        return '<div class="qst ready">Ready: everything below is filled in.</div>'
    if status == "waiting":
        nxt = qline.rsplit("next drafting run: ", 1)[-1] if qline else ""
        return (
            '<div class="qst wait">Free-text drafts wait for model hours'
            + (f" (next drafting run: {e(nxt)})" if nxt else "")
            + "; the rest is ready.</div>"
        )
    return (
        '<div class="qst hand">First found on an earlier day: no model draft; '
        "write the free-text answers yourself (or use the card below).</div>"
    )


def _queue_fields(entry: dict[str, Any], status: str) -> str:
    e = html.escape
    rows = []
    for f in entry.get("fields") or []:
        label = str(f.get("label", "")) + (" *" if f.get("required") else "")
        answer = str(f.get("answer", ""))
        note = str(f.get("note", ""))
        cell = f'<div class="a">{e(answer)}</div>' if answer else ""
        if answer:
            cell += ' <button data-copy="1">Copy</button>'
        elif f.get("kind") == "draft":
            cell += (
                '<div class="n">draft waiting for model hours</div>'
                if status == "waiting"
                else '<div class="n">write it yourself</div>'
            )
        if f.get("options") and not answer:
            cell += f'<div class="n">options: {e(" · ".join(f["options"]))}</div>'
        if note and (answer or f.get("kind") != "draft"):  # no button here
            warn = " warn" if note.startswith("check:") else ""
            cell += f'<div class="n{warn}">{e(note)}</div>'
        rows.append(f'<tr><td class="l">{e(label)}</td><td>{cell}</td></tr>')
    return f'<table class="ff">{"".join(rows)}</table>' if rows else ""


def _queue_card(
    item: Any, i: int, rs: list[resumes.Resume], now: dt.datetime | None, qline: str
) -> str:
    e = html.escape
    card, entry, status = item.card, item.entry, item.status
    x = card.lead
    ai = '<span class="ai">AI</span>' if is_ai(x) else ""
    link = card.link
    target = link.url if link and link.direct else x.url
    head = (
        f'<a class="t" href="{e(target, quote=True)}" rel="noopener noreferrer" '
        f'target="_blank">{e(shown_title(x.title))}</a> '
        f'<span class="co">— {e(x.company)}</span>{ai}'
    )
    only = (
        '<div class="qst wait">Job-board link only: no direct employer form '
        "was found; apply on the job board's page.</div>"
        if entry.get("board_only")
        else ""
    )
    cv = entry.get("resume") or {}
    kind = "tailored PDF" if cv.get("tailored") else f"résumé {cv.get('name', '')}"
    resume = (
        f'<div class="cv">Upload ({e(kind)}): <span class="a"><code>'
        f"{e(str(cv.get('file', '')))}</code></span> "
        '<button data-copy="1">Copy path</button></div>'
    )
    source = f'<div class="n meta">{e(str(entry.get("source", "")))}</div>'
    missing = entry.get("profile_missing") or []
    prof = (
        f'<div class="n meta">Not in your profile yet: {e(", ".join(missing))} '
        "(<code>workgraph agents career profile set KEY VALUE</code>)</div>"
        if missing
        else ""
    )
    hidden = " hidden" if i else ""
    return (
        f'<div class="card qcard" data-id="{e(x.id, quote=True)}"{hidden}>{head}'
        f'<div class="meta">{e(line(x))} · via {e(x.label)} · listed '
        f"{e(card.day)}{_posted(card, now, 0)}</div>"
        f'<div class="meta">{e("; ".join(x.reasons))}</div>'
        f"{_queue_status(status, entry, qline)}{only}{_apply_block(card)}{resume}"
        f"{source}{prof}{_queue_fields(entry, status)}"
        f'<div class="row">{_select(card, rs)}'
        '<button data-qnext="1">Next</button>'
        '<button class="go" data-act="applied">I applied</button>'
        '<button data-act="skip">Not for me</button></div></div>'
    )


def _queue_section(board: Board, rs: list[resumes.Resume]) -> str:
    """ "Today's N": one prepared job at a time, in board order; the full
    board stays below it."""
    e = html.escape
    n = len(board.queue)
    pos = f' <span class="meta" id="qpos">1 of {n}</span>' if n else ""
    body = "".join(
        _queue_card(it, i, rs, board.now, board.queue_line)
        for i, it in enumerate(board.queue)
    ) or (
        '<p class="empty">Nothing prepared yet: '
        "<code>workgraph agents career leads prepare</code></p>"
    )
    return (
        f"<style>{_QUEUE_CSS}</style>"
        f'<p class="sub queue">{e(board.queue_line)}</p>'
        f"<h2>Today's {n}{pos}</h2>{body}"
    )


def state(board: Board) -> str:
    return json.dumps(
        {
            "stamp": board.stamp(),
            "day": board.day,
            "new": len(board.new),
            "earlier": len(board.earlier),
            "just_posted": len(board.just_posted),
            "applied": len(board.applied),
        }
    )

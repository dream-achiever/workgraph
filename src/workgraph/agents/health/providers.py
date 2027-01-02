# SPDX-License-Identifier: Apache-2.0
"""What each feature found wrong, as :class:`issues.Found` rows.

A feature is a scheduled job. Its findings come from:

* its runs: failed runs and log-block causes, named by the remedies table;
* the health grid: a day whose real result was missing;
* deep checks inside the feature, where a job exits 0 but parts failed:
  site-index pages by failure kind, talks that failed, job-leads sources
  whose last list was an error.

Adding a feature's deep check = one function in :data:`DEEP`.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.health import issues, liveness
from workgraph.agents.health.causes import Cause
from workgraph.agents.health.checks import Cell
from workgraph.agents.health.issues import Entry, Found, normalise
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

# health grid feature -> the job that makes its result
CELL_JOB = {
    "study-pack": "study",
    "job-leads": "career-leads",
    "site-index": "study-sites",
    "career-coding": "career-coding",
    "career-presence": "career-presence",
    "scheduler": "scheduler",
}
# log names that are not job names
LOG_JOB = {"generate": "study"}

# site-index page states that are a failure (the crawl tries them again);
# duplicate, robots, skipped, signin and gone are by design
PAGE_FAILS = {
    "blocked": "The site answered a bot check, 403 or 429. Blocked pages are "
    "tried again weekly (the Internet Archive copy when the block holds); a "
    "site that blocks every page needs a reader (feed, headless) or a sign-in "
    "(`workgraph study site signin`).",
    "short": "The page text was too short to index: a script-rendered page "
    "the plain reader cannot see, or an index/teaser page. Many on one site "
    "means its reader is wrong.",
    "network": "The fetch failed (DNS, reset, timeout). Tried again after 1, 7 "
    "and 30 days.",
    "premium": "The page is behind a paywall for this account.",
}
# a site's routine failures that are not yet an issue: fewer pages than
# PAGE_MIN, or all within fewer than PAGE_DAYS days. One short page is
# mostly a listing or teaser page; several mean the site's reader is wrong.
# premium: any page.
PAGE_MIN = {"blocked": 3, "network": 5, "short": 3}
PAGE_DAYS = {"blocked": 3, "network": 3}


def _dt(raw: object) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def job_of(name: str) -> str:
    return LOG_JOB.get(name, name)


def from_causes(causes: list[Cause]) -> list[Found]:
    """Named causes (failed runs, 429 loops, lock waits, dead domains)."""
    groups: dict[tuple[str, str, str], list[Cause]] = {}
    for c in causes:
        key = (job_of(c.job), c.name, normalise(c.evidence))
        groups.setdefault(key, []).append(c)
    out = []
    for (job, name, _), cs in groups.items():
        cs.sort(key=lambda c: c.at)
        cells = {c.also for c in cs if c.also}
        out.append(
            Found(
                job,
                name,
                cs[-1].evidence,
                len(cs),
                cs[0].at,
                cs[-1].at,
                f"~/Library/Logs/workgraph/jobs/{cs[-1].job}.log",
                cs[-1].remedy,
                type=cs[-1].type,
                run=any(c.run for c in cs),
                replaces=_cell_issue(job, cells) if cells else None,
            )
        )
    return out


def _cell_issue(job: str, cells: set[str]) -> Callable[[Entry], bool]:
    """The grid's ``<feature>-missing`` issue for the same broken output: one
    issue for one cause (career-presence 17ea2c and d9a37d, 2026-12-25)."""
    return lambda e: (
        e.feature == job and e.name.endswith("-missing") and e.text in cells
    )


def from_cells(cells: list[Cell]) -> list[Found]:
    """Days whose real result was missing (the health grid's ❌)."""
    groups: dict[tuple[str, str], list[Cell]] = {}
    for c in cells:
        # by_run: the run's own issue (contracts.incomplete) says it already
        if c.status == "fail" and not c.by_run:
            groups.setdefault((c.feature, normalise(_sig(c.why))), []).append(c)
    out = []
    for (feature, _), cs in groups.items():
        cs.sort(key=lambda c: c.day)
        first = dt.datetime.combine(cs[0].day, dt.time())
        last = dt.datetime.combine(cs[-1].day, dt.time(23, 59))
        days = ", ".join(str(c.day)[5:] for c in cs[-5:])
        out.append(
            Found(
                CELL_JOB.get(feature, feature),
                f"{feature}-missing",
                cs[-1].why,
                len(cs),
                first,
                last,
                f"days {days}; grid: ~/.agents/pending/health.md",
                sig=_sig(cs[-1].why),
                back=cs[-1].back,
                replaces=_same_cell(feature, cs[-1].why),
            )
        )
    return out


def grid_checks(cells: list[Cell]) -> set[str]:
    """The grid's issue names it can answer for now: an issue it no longer
    shows is over (``issues.update`` ``live``). A feature whose every day is
    a skip has no evidence (no history read), so it closes nothing."""
    return {f"{c.feature}-missing" for c in cells if c.status != "skip"}


def _same_cell(feature: str, why: str) -> Callable[[Entry], bool]:
    """An older issue of the same cell filed with "back at ..." in its id
    (before ``_sig``; scheduler 2ed5e7, 2026-12-25)."""
    name, key = f"{feature}-missing", normalise(_sig(why))
    return lambda e: e.name == name and normalise(_sig(e.text)) == key


def _sig(why: str) -> str:
    """A cell's text without "back at ...": a stopped job that came back is
    the same issue as while it was stopped (liveness.stopped)."""
    return liveness.BACK.sub("", why)


# ------------------------------------------------------------ deep checks
def site_pages(paths: HubPaths, since: dt.date) -> list[Found]:
    """One issue per site and failure kind, with a sample page. ``blocked``
    and ``network`` are routine on a single day (the crawl backs off and
    tries again): they count only from ``PAGE_MIN`` pages spread over
    ``PAGE_DAYS`` days. A site is never removed here or anywhere
    automatically; a site you kept (``review-kept.json``) is never even
    proposed for removal."""
    review = feature_hooks.load("study.siteindex_review")
    store = feature_hooks.load("study.siteindex_store")

    kept = review.kept(paths)
    out = []
    marks = ",".join("?" * len(PAGE_FAILS))
    for host in store.hosts(paths):
        try:
            con = _state.connect(store.db_path(paths, host), readonly=True, timeout_s=5)
            rows = con.execute(
                "SELECT status, COUNT(*), MIN(fetched), MAX(fetched) FROM pages "
                f"WHERE status IN ({marks}) AND fetched >= ? GROUP BY status",
                (*PAGE_FAILS, since.isoformat()),
            ).fetchall()
            sample = {
                st: con.execute(
                    "SELECT url FROM pages WHERE status=? AND fetched >= ? "
                    "ORDER BY fetched DESC, url LIMIT 1",
                    (st, since.isoformat()),
                ).fetchone()[0]
                for st, *_ in rows
            }
            con.close()
        except sqlite3.Error:
            continue
        for status, n, lo, hi in rows:
            first = _dt(lo) or dt.datetime.combine(since, dt.time())
            last = _dt(hi) or first
            days = (last.date() - first.date()).days + 1
            if n < PAGE_MIN.get(status, 1) or days < PAGE_DAYS.get(status, 1):
                continue
            why = PAGE_FAILS[status] + (
                f" You kept {host}: it is never removed."
                if host in kept
                else " A site is never removed automatically: only on your command."
            )
            out.append(
                Found(
                    "study-sites",
                    f"pages-{status}",
                    f"{n} page(s) of {host} ended as `{status}` over {days} day(s)",
                    n,
                    first,
                    last.replace(hour=23, minute=59),
                    f"{host}: e.g. {sample[status]}; read again now: "
                    f"`workgraph study site retry {host}` then "
                    f"`workgraph study site index {host}`",
                    why,
                    sig=f"pages {status} {host}",
                )
            )
    return out


NOTHING_FOUND = (
    "The site's crawl finished but not one page is in the index. Before "
    "2026-12-25 such a site showed 100% done. Out of scope: the site's scope "
    "rule misses where its posts live (a blog's post root); read but fit no "
    "goal: the site is off-goal (leave it out) or its pages read too thin; "
    "failed or gone: the site blocks or moved. No URLs found: no start page, "
    "sitemap or link gave a page."
)


# why a finished site is empty, when that is not workgraph's fault: its real
# pages were read and none fits the goal (you decide), or the site refuses, is
# gone, has no text or wants a login. Any other reason is a defect.
NOTHING_TYPE = {
    "offgoal": "decision",
    "robots": "environment",
    "gone": "environment",
    "blocked": "environment",
    **dict.fromkeys(("signin", "notext"), "environment"),
}


def sites_nothing_found(paths: HubPaths, since: dt.date) -> list[Found]:
    """One issue per reason (``query.finish`` kind) for sites whose crawl
    finished with 0 indexed pages, so a site cannot hide behind "100%".
    The issue stays while one such site is left; its text carries the
    count and the hosts."""
    query = feature_hooks.load("study.siteindex_query")
    rows = query.nothing_found(paths)
    labels = dict(query.EMPTY_KINDS) | {"none": query.NO_URLS}
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(str(r["kind"]), []).append(r)
    now = clock.local().replace(tzinfo=None)
    first = dt.datetime.combine(since, dt.time())
    out = []
    for kind, rs in sorted(by.items()):
        rs.sort(key=lambda r: (-int(r["tried"]), r["host"]))
        hosts = ", ".join(f"{r['host']} ({r['why']})" for r in rs[:12])
        more = f" and {len(rs) - 12} more" if len(rs) > 12 else ""
        out.append(
            Found(
                "study-sites",
                "sites-nothing-found",
                f"{len(rs)} site(s) finished with nothing found: "
                f"{labels.get(kind, kind)}",
                len(rs),
                first,
                now,
                hosts + more + "; each: `workgraph agents study site status HOST`",
                NOTHING_FOUND,
                sig=f"nothing found {kind}",
                type=NOTHING_TYPE.get(kind, "defect"),
            )
        )
    return out


INVARIANT = "site-invariant"
INVARIANT_WHY = (
    "A count of the website index broke one of its own rules "
    "(siteindex_invariants, checked after each site run and by the daily site "
    "doctor). I1 crawl 100% with pages waiting; I2 an indexed page also "
    "queued as waiting (counted as not read yet) or a status outside the "
    "page lifecycle; I3 indexed pages scored for an older goal version (the "
    "daily goal audit rescores a site); I4 an error, sign-in or listing page "
    "kept as an indexed goal page; I5 site status and site doctor totals "
    "differ. The issue closes by itself once a fresh daily check passes."
)


def site_invariants(paths: HubPaths, since: dt.date) -> list[Found]:
    """One issue per broken index invariant (I1-I5), from the last check's
    ``siteindex/invariants.json``; :func:`live_checks` closes it once the
    daily check passes again."""
    inv = feature_hooks.load("study.siteindex_invariants")
    data = inv.current(paths)
    if not data:
        return []
    try:
        at = dt.datetime.fromisoformat(str(data.get("checked") or ""))
    except ValueError:
        at = clock.local().replace(tzinfo=None)
    at = at.replace(tzinfo=None)
    out = []
    for check, got in sorted(inv.broken(data).items()):
        hosts = ", ".join(got["hosts"][:8]) + (
            f" and {len(got['hosts']) - 8} more" if len(got["hosts"]) > 8 else ""
        )
        out.append(
            Found(
                "study-sites",
                INVARIANT,
                f"{check} {inv.CHECKS[check]}: {got['count']}",
                int(got["count"]),
                at,
                at,
                (hosts + "; " if hosts else "")
                + "e.g. "
                + "; ".join(got["samples"][:3])
                + (inv.stale_text(data) if data.get("stale") else "")
                + "; check now: `workgraph agents study site doctor`",
                INVARIANT_WHY,
                sig=f"site invariant {getattr(inv, 'WORDS', {}).get(check, check)}",
            )
        )
    return out


def live_checks(paths: HubPaths) -> set[str]:
    """Issue names whose last check is the whole truth now, so a missing
    finding closes the issue (``issues._verify`` ``live``): the index
    invariants once a full check ran within a day."""
    try:
        inv = feature_hooks.load("study.siteindex_invariants")
        data = inv.current(paths)
        return {INVARIANT} if inv.fresh(data, clock.local()) else set()
    except (OSError, ValueError, feature_hooks.MissingHook):
        return set()


def summaries(paths: HubPaths) -> dict[str, str]:
    """Feature -> one line of what it holds (``health status FEATURE``)."""
    out: dict[str, str] = {}
    try:
        inv = feature_hooks.load("study.siteindex_invariants")
        line = inv.totals_line(paths)
        if line and (late := inv.stale_text(inv.current(paths))):
            line += f"; checks I1-I5{late}"
    except (OSError, ValueError, feature_hooks.MissingHook):
        line = ""
    if line:
        out["study-sites"] = line
    return out


def talks(paths: HubPaths, since: dt.date) -> list[Found]:
    talks_mod = feature_hooks.load("study.talks")

    groups: dict[str, list[dict[str, object]]] = {}
    for row in talks_mod.load(paths):
        if row.get("state") != "failed":
            continue
        groups.setdefault(normalise(str(row.get("reason") or "")), []).append(row)
    out = []
    for rows in groups.values():
        stamps = sorted(t for r in rows if (t := _dt(r.get("updated"))))
        if not stamps or stamps[-1].date() < since:
            continue
        out.append(
            Found(
                "study-talks",
                "talk-failed",
                str(rows[-1].get("reason") or "(no reason kept)"),
                len(rows),
                stamps[0],
                stamps[-1],
                f"{len(rows)} talk(s), e.g. {rows[-1].get('url')}",
                "A talk failed 3 times. Transient errors (HTTP 429, timeouts) are "
                "queued again by the health check after 1, 7 and 30 days.",
            )
        )
    return out


def lead_sources(paths: HubPaths, since: dt.date) -> list[Found]:
    leads_dir = feature_hooks.load("career.leads.config").leads_dir
    from workgraph.agents.hub.study_config import read_obj

    folder = leads_dir(paths)
    files = sorted(folder.glob("????-??-??.json")) if folder.is_dir() else []
    files = [f for f in files if f.stem >= since.isoformat()]
    if not files:
        return []
    latest = read_obj(files[-1]).get("status") or {}
    boards = feature_hooks.load("career.leads.boards")

    out = []
    for name, status in sorted(latest.items()):
        if not str(status).startswith("error"):
            continue
        if boards.is_board(name) and boards.gone_code(str(status)):
            continue  # one grouped issue for these: dead_boards (ADR-0103)
        said = [str((read_obj(f).get("status") or {}).get(name, "")) for f in files]
        days = [
            f.stem for f, s in zip(files, said, strict=True) if s.startswith("error")
        ]
        streak = best = 0  # daily lists in a row with this source's error
        for s in said:
            streak = streak + 1 if s.startswith("error") else 0
            best = max(best, streak)
        out.append(
            Found(
                "career-leads",
                "source-error",
                f"{name}: {status}",
                len(days),
                dt.datetime.fromisoformat(days[0]),
                dt.datetime.fromisoformat(days[-1]).replace(hour=23, minute=59),
                f"lists {', '.join(d[5:] for d in days[-5:])}",
                "Nothing is turned off for you (a todo after 5 failing lists "
                "names the command). Check the board, then keep it, "
                "re-point it, or stop it yourself: "
                f"`workgraph agents career leads sources --off {name}`.",
                sig=f"{name}: {normalise(str(status))}",
                type=issues.source_type(str(status), best),
            )
        )
    return out


# ------------------------------------------------- hub checks (agents doctor)
DOCTOR_LEVELS = ("error", "warn")


def doctor_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "doctor.json"


def save_doctor(paths: HubPaths, findings: list[Any], now: dt.datetime) -> None:
    """Keep the latest ``agents doctor`` findings, so ``health status`` can
    show the features that are not scheduled jobs (MCP servers, hooks,
    skills, models, guard) without the full check's run time."""
    path = doctor_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"level": f.level, "area": f.area, "message": f.message, "fix": f.fix}
        for f in findings
    ]
    write_text_atomic(
        path, json.dumps({"at": now.isoformat(timespec="seconds"), "findings": rows})
    )


def doctor(paths: HubPaths) -> tuple[list[Found], dt.datetime | None]:
    """The latest doctor snapshot as one issue per area and level, and when
    it was taken. Its issues are current state: one the snapshot no longer
    has is gone (``issues.update(live=)``). No snapshot: nothing, as before."""
    try:
        raw = json.loads(doctor_file(paths).read_text(encoding="utf-8"))
        at = dt.datetime.fromisoformat(str(raw["at"]))
        rows = [r for r in raw["findings"] if isinstance(r, dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return [], None
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        level, area = str(r.get("level")), str(r.get("area") or "hub")
        if level in DOCTOR_LEVELS:
            groups.setdefault((area, level), []).append(r)
    out = []
    for (area, level), rs in sorted(groups.items()):
        more = f" (+{len(rs) - 1} more)" if len(rs) > 1 else ""
        out.append(
            Found(
                area,
                f"doctor-{level}",
                f"{rs[0].get('message', '')}{more}",
                len(rs),
                at,
                at,
                f"agents doctor at {at:%Y-%m-%d %H:%M}: "
                + "; ".join(str(r.get("message", ""))[:120] for r in rs[:5])
                + ("; ... see `workgraph agents doctor`" if len(rs) > 5 else ""),
                str(rs[0].get("fix") or ""),
                sig=f"doctor {area} {level}",
            )
        )
    return out, at


# the pack writer's grounding checker (``study/minicheck.apply``) logs one line
# per answer it changed. A checker that drops citations and almost never finds
# a claim in its passage makes every pack fail the gate's "grounded" check,
# and the grid only said "gate failed: grounded" (2026-12-16: granite3-guardian
# 2b confirmed 82 of 129, granite4.1-guardian 8b 8 of 202).
_GROUNDING = re.compile(
    r"grounding check \(([^)\s]+)\): (\d+) citation\(s\) not in the source, "
    r"(\d+) claim\(s\) found in a source"
)
GROUNDER_MIN = 40  # decisions before the rate means anything
GROUNDER_CONFIRMS = 0.15  # a checker confirming less than this is suspect


def grounder(paths: HubPaths, since: dt.date) -> list[Found]:
    """A grounding checker that (almost) never confirms a cited passage."""
    from workgraph.agents.health import evidence

    seen: dict[str, list[tuple[dt.datetime, int, int]]] = {}
    start = dt.datetime.combine(since, dt.time())
    for b in evidence.load_blocks(paths, start):
        for m in _GROUNDING.finditer(b.body):
            seen.setdefault(m[1], []).append((b.at, int(m[2]), int(m[3])))
    out = []
    for model, rows in sorted(seen.items()):
        dropped = sum(r[1] for r in rows)
        found = sum(r[2] for r in rows)
        total = dropped + found
        if total < GROUNDER_MIN or found / total >= GROUNDER_CONFIRMS:
            continue
        stamps = sorted(r[0] for r in rows)
        out.append(
            Found(
                "study",
                "grounder-silent",
                f"grounding checker {model} confirmed {found} of {total} cited "
                f"claims ({len(rows)} checked answers)",
                len(rows),
                stamps[0],
                stamps[-1],
                "~/.agents/study/logs/generate.log, "
                "~/Library/Logs/workgraph/jobs/study-repair.log",
                "The checker that asks 'does the passage state this claim?' says "
                "no almost every time, so no pack can be source-backed (gate "
                "check 'grounded'). Either its passages are not the lesson "
                "(sign-in or upsell boxes, 600-character cuts) or the model "
                "misreads its input. In model hours, try another checker: set "
                '"grounder" under "models" in ~/.agents/study/config.json '
                "(e.g. granite3-guardian:2b), run `workgraph agents study "
                "improve --failed`, then `workgraph agents study gate`.",
                sig=f"grounder {model}",
            )
        )
    return out


def dead_boards(paths: HubPaths, since: dt.date) -> list[Found]:
    """ONE issue for every company board that answers "not found" for the
    whole board (``career.leads.boards``), each with its dates and the
    commands; nothing is removed or turned off for the developer."""
    boards = feature_hooks.load("career.leads.boards")

    rows = boards.watched(boards.load(paths))
    if not rows:
        return []
    del since  # the board state itself says how long
    days = sorted(d for _, r in rows for d in r.get("days", []))
    moved = [n for n, r in rows if r.get("state") == boards.MOVED]
    lines = []
    for name, r in rows:
        seen = r.get("last_ok") or "never answered"
        what = (
            f"moved {r.get('moved_at')}, asked weekly (next {boards.next_check(r)})"
            if r.get("state") == boards.MOVED
            else f"watched ({r.get('missing_runs')} of {boards.MOVED_RUNS} runs)"
        )
        homes = "".join(
            f"\n  same name lists {h.get('jobs')} open job(s) on {h.get('board')} "
            f'(e.g. "{h.get("title")}"); check it is the same company, then '
            f"`workgraph agents career leads config --add-company {h.get('board')}`"
            for h in r.get("elsewhere") or []
        )
        lines.append(
            f"- {name}: HTTP {r.get('code')} since {r.get('first_missing')}; "
            f"last answered: {seen}; {what}{homes}"
        )
    first = _dt(days[0]) or clock.local()
    last = (_dt(days[-1]) or first).replace(hour=23, minute=59)
    return [
        Found(
            "career-leads",
            "boards-not-found",
            f"{len(rows)} job board(s) answer HTTP 404/410 for the whole board "
            f"({len(moved)} moved and asked weekly): " + ", ".join(n for n, _ in rows),
            len(rows),
            first,
            last,
            "~/.agents/career/leads/boards.json",
            "These boards were not removed or turned off; you decide each one:\n"
            + "\n".join(lines)
            + "\nRe-check now: `workgraph agents career leads sources --recheck NAME`."
            "\nRe-point (new slug): `workgraph agents career leads config "
            "--add-company greenhouse:NEWSLUG` then stop the old one."
            "\nStop it: `workgraph agents career leads sources --off NAME`.",
            sig="boards-not-found",  # one id whichever boards are in it
            replaces=board_gone,  # the per-board issues from before ADR-0103
        )
    ]


def board_gone(e: Any) -> bool:
    """A job board's "not found" (HTTP 404/410) as its own ledger entry: the
    per-board ``source-error`` or the feature log's ``feature-error`` of the
    same cause, written before ADR-0103 grouped them into
    ``boards-not-found``."""
    boards = feature_hooks.load("career.leads.boards")

    if not e.feature.startswith("career-leads"):
        return False
    if e.name == "source-error":
        name, _, status = e.text.partition(": ")
        return boards.is_board(name) and bool(boards.gone_code(status))
    _, sep, err = e.text.partition("source-error: ")
    return (
        e.name == "feature-error"
        and bool(sep)
        and bool(boards.gone_code("error: " + err))
    )


def seen_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "jobs-seen.json"


def _seen(paths: HubPaths) -> dict[str, str]:
    try:
        raw = json.loads(seen_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):  # a) first run, or a broken file: start again
        return {}
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def note_jobs(paths: HubPaths, now: dt.datetime) -> None:
    """Record when the health run first saw each enabled job: schedule.json
    does not keep when a job was set up (the health run calls this; status
    stays read-only)."""
    from workgraph.agents.schedule.model import load_jobs

    seen = _seen(paths)
    new = {n: now.isoformat(timespec="seconds") for n, j in load_jobs(paths).items()
           if j.enabled and n not in seen}  # fmt: skip
    if new:
        write_text_atomic(
            seen_file(paths), json.dumps(seen | new, indent=1, sort_keys=True)
        )


def never_ran(paths: HubPaths, since: dt.date) -> list[Found]:
    """Enabled jobs that never ran within 2x their interval of being set up
    (``liveness.never_ran``; set up = first seen by a health run)."""
    from workgraph.agents.health import liveness
    from workgraph.agents.schedule.model import load_jobs, load_state

    del since  # set-up time, not the report window, decides
    now = clock.local()
    jobs = load_jobs(paths)
    first = {n: t for n, v in _seen(paths).items() if (t := _dt(v)) is not None}
    state = load_state(paths).get("jobs") or {}
    out = []
    for name, at, every in liveness.never_ran(jobs, state, first, now):
        hours = every.total_seconds() / 3600
        out.append(
            Found(
                name,
                "never-ran",
                f"{name} never ran since it was set up ({at:%Y-%m-%d %H:%M}); "
                f"it should run every {hours:g} h",
                1,
                at,
                now,
                "~/.agents/schedule.json; ~/.agents/schedule/state.json",
                "An enabled job with no run at all. Run it once by hand "
                f"(`workgraph agents schedule run {name}`) and read its log "
                f"(`workgraph agents schedule logs {name}`); check its days, "
                "hours and `requires` in `workgraph agents schedule list`.",
                sig=f"never-ran {name}",
            )
        )
    return out


def step_imports(paths: HubPaths, since: dt.date) -> list[Found]:
    """Job steps whose interpreter is missing or lacks a module the step's
    script imports, each with the exact command that fixes the job. The health
    run checks them once a day (``run._snapshot_steps``); this only reads it."""
    from workgraph.agents.schedule import stepcheck

    del since  # the schedule as it is now, not the report window, decides
    now = clock.local()
    out = []
    for job, problems in stepcheck.cached(paths).items():
        for p in problems:
            lost = p.get("lost") or []
            missing = " ".join(p.get("missing") or [])
            keep = f" Set again by hand after it: {', '.join(lost)}." if lost else ""
            out.append(
                Found(
                    job,
                    (
                        "missing-python-module"
                        if p.get("missing")
                        else "step-cannot-start"
                    ),
                    p["text"],
                    1,
                    now,
                    now,
                    "~/.agents/schedule.json",
                    "The job's step cannot import what its script needs under the "
                    "scheduler's interpreter (no terminal VIRTUAL_ENV). Replace the "
                    f"job with the fixed step (a developer step): `{p['command']}`."
                    + keep,
                    sig=f"step-import {job} {p.get('step')} {missing}",
                    type="decision",  # the job is the developer's: they change it
                )
            )
    return out


def feature_log(paths: HubPaths, since: dt.date) -> list[Found]:
    """Failures every feature and sub-feature wrote to the feature log."""
    from workgraph.agents.health import feature_events

    return feature_events.found(paths, since, skip=board_gone_event)


def board_gone_event(e: dict[str, Any]) -> bool:
    """A feature-log ``source-error`` of a job board answering 404/410: the
    one ``boards-not-found`` issue reports it (written before 12e43922)."""
    boards = feature_hooks.load("career.leads.boards")

    ctx = e.get("ctx") if isinstance(e.get("ctx"), dict) else {}
    name = str((ctx or {}).get("source") or "")
    return (
        e.get("kind") == "source-error"
        and boards.is_board(name)
        and bool(boards.gone_code("error: " + str(e.get("msg") or "")))
    )


def pack_gate(paths: HubPaths, _since: dt.date) -> list[Found]:
    """The newest daily pack fails its gate (``study gate``). Seen now, every
    time it is checked: ok study ticks that write no pack (a work-from-home
    day) never close it, only a newest pack that passes does. 2026-12-25: the
    12-22 pack failed "grounded" and the row still read ``study ok``."""
    gate = feature_hooks.load("study.gate")
    rows, _ = gate.report(paths.agents_dir / "study" / "packs", days=1)
    if not rows or rows[-1]["ok"]:
        return []
    row = rows[-1]
    bad = [f"{r.check}: {r.detail}" if r.detail else r.check
           for r in row["results"] if not r.ok]  # fmt: skip
    now = clock.local()
    return [
        Found(
            "study",
            "pack-gate-failing",
            f"newest pack {row['pack']} fails the gate: " + "; ".join(bad),
            1,
            now,
            now,
            "workgraph agents study gate",
            "The newest daily pack is not correct, source-backed or on goal "
            "(skill study-daily-pack-first). `workgraph agents study gate` "
            "names each failed check; `workgraph agents study improve "
            "--failed` re-checks the answers in model hours.",
            sig="newest pack fails the gate",
        )
    ]


DEEP: list[Callable[[HubPaths, dt.date], list[Found]]] = [
    site_pages,
    sites_nothing_found,
    site_invariants,
    talks,
    lead_sources,
    dead_boards,
    feature_log,
    grounder,
    pack_gate,
    never_ran,
    step_imports,
]


def deep(paths: HubPaths, since: dt.date) -> list[Found]:
    out: list[Found] = []
    for check in DEEP:
        try:
            out += check(paths, since)
        except (OSError, ValueError, sqlite3.Error):
            continue  # one broken store must not hide the others
    return out

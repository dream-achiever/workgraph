# SPDX-License-Identifier: Apache-2.0
"""Daily site doctor for the website index (ADR-0077 §39).

The ``study-sites`` job calls ``run`` after each crawl run. Once a day it

- saves ``study site status`` per site (``doctor/days/<day>.json``) and
  writes a report against the day before (``doctor/latest.md``);
- finds sites whose failures do not heal (failed pages on each of the last
  ``STUCK_DAYS`` days, never fewer, none healed this week) and queues all
  their failed pages again now (``outage.retry_now``), at most once a week
  per site: the crawl then reads them through every fallback (study browser,
  the site's feed, the Internet Archive) instead of waiting 7 or 30 days;
- retires failed pages that moved without a redirect and queues their new
  address (``siteindex_moved.settle``);
- takes junk pages out of search by their shape, whatever the goal
  (``shape_why``): image attachment pages (engineering.fb.com had 80),
  coach profiles, event pages, privacy/terms/sitemap pages;
- lists the pages that matter but were read as almost nothing (a roadmap
  drawn by JavaScript, a PDF read as a few words: ``siteindex_unread``),
  with the likely cause, in the report and ``doctor/unread.json``;
- audits every goal page of every site and fixes what it finds: scored for
  the latest goal, missing from search, no title, escaped text fixed at
  once; thin pages and raw PDFs read again first (``siteindex_pageaudit``,
  ``doctor/page_audit.json``).

Each run, while a local embedding model may run (model hours), it also
measures the meaning of indexed pages whose word score is under the goal bar
and that have no vector yet (the crawl embeds best pages first, so 4,013 of
4,570 such pages had none on 2026-12-13), scores them again (words plus
meaning, ``siteindex_semantic.rescore_pages``): goal pages the words miss
come back into search. Low pages are never removed for their score: search
and answers already leave out pages under the goal bar, and neither score is
good enough to delete on. Measured 2026-12-13: "Hybrid Clock", "Replicated
Log" and "Design Dynamic Array" score under 0.2 by words; after meaning,
about half of 204 pages still under 0.2 were goal pages ("Fault Tolerance -
School Of SRE", "API Gateway vs Direct Service Exposure", "Big and Little
Endian Byte Order").

Never removed: your bookmarks and pages kept with ``undo``. A removed page
keeps its row as ``offscope`` (not read again) and its text, so ``undo``
restores it without the network. Every removal is logged in
``doctor/removed.jsonl``.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import re
import sqlite3
import urllib.parse
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import audit_days, lifecycle, metrics, store
from workgraph.state import append_text, read_json, write_text_atomic

Log = Callable[[str], None]

STUCK_DAYS = 3  # daily snapshots with failures that never went down
PUSH_EVERY = 7  # days between two "queue every failed page" of one site
EMBED_PER_RUN = 240  # low pages whose meaning is measured per job run
KEEP_DAYS = 30  # snapshots kept

# Junk by its address alone: never a lesson, an article or a problem.
SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("image attachment page", re.compile(r"/attachment/[^/]+/?$")),
    ("coach profile", re.compile(r"/coach(?:es)?/[^/]+/?$")),
    ("event page", re.compile(r"/events?/[^/]+/?$")),
    (
        "site page",
        re.compile(
            r"/(?:privacy(?:-policy)?|terms(?:-of-(?:service|use))?|"
            r"cookies?(?:-policy)?|legal|suggest-a-company|sitemap|"
            r"community-hub|contact(?:-us)?)/?$"
        ),
    ),
)


def shape_why(url: str) -> str:
    """Why ``url`` is junk by its shape ("" = not junk)."""
    path = urllib.parse.urlsplit(url).path.lower()
    return next((why for why, rx in SHAPES if rx.search(path)), "")


# ------------------------------------------------------------------ files
def folder(paths: HubPaths) -> Path:
    return store.root(paths) / "doctor"


def _read(p: Path, default: Any) -> Any:
    try:
        return read_json(p, default=default)
    except OSError:
        return default


def _write(p: Path, data: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def kept(paths: HubPaths) -> set[str]:
    return set(_read(folder(paths) / "kept.json", {}))


def _log_removed(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    p = folder(paths) / "removed.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    append_text(p, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


# --------------------------------------------------------------- snapshots
_KEYS = (
    "ok",
    "queued",
    "failed",
    "causes",
    "fixable",
    "refused",
    "refused_causes",
    "healed",
    "retrying",
    "progress",
    "refreshing",
    "refreshed",
    "state",  # query.finish: "", done, nothing found
    "empty_why",
    "last",  # the site's last crawl day (why_stuck: retries wait for it)
    *metrics.SNAPSHOT_KEYS,  # totals as site status shows them (2026-12-26)
)


def snapshot(
    paths: HubPaths, day: str, status_rows: list[dict[str, Any]] | None = None
) -> dict[str, dict[str, Any]]:
    """Today's ``site status`` per site, saved as ``days/<day>.json``
    (``status_rows``: rows ``query.status`` already gave, else read now)."""
    from workgraph.agents.study.siteindex import query

    got = query.status(paths) if status_rows is None else status_rows
    rows = {r["host"]: {k: r.get(k) for k in _KEYS} for r in got}
    days = folder(paths) / "days"
    _write(days / f"{day}.json", rows)
    for old in sorted(days.glob("*.json"))[:-KEEP_DAYS]:
        old.unlink(missing_ok=True)
    return rows


def history(paths: HubPaths, before: str, n: int) -> list[dict[str, Any]]:
    """The last ``n`` snapshots before ``before``, oldest first."""
    days = sorted(p for p in (folder(paths) / "days").glob("*.json") if p.stem < before)
    return [_read(p, {}) for p in days[-n:]]


def _fixable(row: dict[str, Any]) -> int:
    """Failed pages workgraph can still fix (snapshots before 2026-12-13 have
    only ``failed``)."""
    return int(row.get("fixable", row.get("failed", 0)) or 0)


def stuck(today: dict[str, Any], past: list[dict[str, Any]]) -> list[str]:
    """Sites with failed pages on each of the last ``STUCK_DAYS`` snapshots
    (today included), never fewer than the day before, none healed."""
    if len(past) < STUCK_DAYS - 1:
        return []
    out = []
    for host, row in today.items():
        counts = [_fixable(d.get(host) or {}) for d in past]
        counts.append(_fixable(row))
        counts = counts[-STUCK_DAYS:]
        rising = all(b >= a for a, b in itertools.pairwise(counts))
        if min(counts) > 0 and rising and not row["healed"]:
            out.append(host)
    return sorted(out)


NEEDS_FIX = "queued again this week already: needs a code fix"
BLOCKED_SHARE = 0.9  # failures that are bot blocks: the site refuses us


def why_stuck(
    row: dict[str, Any],
    day: str,
    choice: str = "",
    alive_state: str = "",
    read: bool = True,
) -> str:
    """Why a stuck site's failures do not heal, from what is known without a
    fetch: the alive check, your sign-in choice, retries waiting for the next
    run, a bot block or a silent server; else ``NEEDS_FIX``.
    ``read`` False: the indexer no longer reads the site (semaphore.io, an
    old address of a bookmark read under its own name)."""
    from workgraph.agents.study.siteindex import alive

    if not read:  # moved, unbookmarked: its queue never drains
        return "no longer read (not among the sites to index): nothing to fix"
    if alive_state in alive.GONE:
        return f"left out of the index: the alive check found it {alive_state}"
    if choice == "signin":
        return "waits for your sign-in: workgraph agents study site signin"
    if choice == "skip":
        return "skipped by you: no longer read"
    retrying = int(row.get("retrying") or 0)
    last = str(row.get("last") or "")
    if retrying and last and last < day:
        return (
            f"{retrying} pages queued for a retry wait for the site's next run "
            f"(last run {last})"
        )
    causes = {k: int(v or 0) for k, v in (row.get("causes") or {}).items()}
    total = sum(causes.values())
    if total and causes.get("blocked", 0) >= BLOCKED_SHARE * total:
        return (
            "the site's bot check refuses automated reading: its pages come "
            "from its feed or the Internet Archive, retried weekly (no code fix)"
        )
    if total and causes.get("network", 0) >= BLOCKED_SHARE * total:
        return (
            "its server does not answer for these pages: tried again after 7 and "
            "30 days, then monthly for goal pages (no code fix)"
        )
    return NEEDS_FIX


def push_stuck(
    paths: HubPaths, hosts: list[str], state: dict[str, Any], today: dt.date
) -> dict[str, int]:
    """Queue every failed page of each stuck site now (once a week a site)."""
    from workgraph.agents.study.siteindex import outage

    pushed: dict[str, str] = state.setdefault("pushed", {})
    out: dict[str, int] = {}
    for host in hosts:
        last = pushed.get(host, "")
        if last and (today - dt.date.fromisoformat(last)).days < PUSH_EVERY:
            continue
        with store.connect(paths, host, create=False) as con:
            n = outage.retry_now(con)
        pushed[host] = today.isoformat()
        if n:
            out[host] = n
    return out


# ------------------------------------------------------------------- pages
def _drop(con: sqlite3.Connection, url: str, day: str) -> None:
    from workgraph.agents.study.siteindex import company_posts as cposts

    cposts.drop(con, url, day)
    store.done(con, url)


def tidy_shape(
    con: sqlite3.Connection, host: str, day: str, keep: frozenset[str] = frozenset()
) -> list[dict[str, Any]]:
    """Junk pages (``shape_why``) out of search and out of the queue; never
    a bookmark or a page kept with ``undo``. Returns the removed pages."""
    out = []
    rows = con.execute(
        "SELECT url, title, status FROM pages WHERE bookmarked=0 "
        "AND status != 'offscope'"
    ).fetchall()
    for url, title, status in rows:
        why = shape_why(url)
        if why and url not in keep:
            _drop(con, url, day)
            out.append(
                {"day": day, "host": host, "url": url, "title": title or "",
                 "why": why, "was": status}
            )  # fmt: skip
    for (url,) in con.execute("SELECT url FROM queue WHERE via != 'bookmark'"):
        if shape_why(url):
            store.done(con, url)
    return out


def _best(con: sqlite3.Connection, url: str) -> tuple[float, float]:
    """(best content or hub score over every goal, best hub score)."""
    g = con.execute(
        "SELECT MAX(MAX(content, hub)), MAX(hub) FROM page_goal WHERE url=?", (url,)
    ).fetchone()
    p = con.execute("SELECT content, hub FROM pages WHERE url=?", (url,)).fetchone()
    best = max(float(g[0] or 0) if g else 0.0, *(float(x or 0) for x in p or ()))
    hub = max(float(g[1] or 0) if g else 0.0, float(p[1] or 0) if p else 0.0)
    return best, hub


def low_pages(con: sqlite3.Connection) -> list[str]:
    """Read, not bookmarked pages under the goal bar on every goal."""
    from workgraph.agents.study.siteindex import score

    rows = con.execute(
        "SELECT url FROM pages WHERE status='ok' AND bookmarked=0 "
        "AND MAX(content, hub) < ? ORDER BY url",
        (score.RELEVANT,),
    ).fetchall()
    return [u for (u,) in rows if _best(con, u)[0] < score.RELEVANT]


def _unembedded(con: sqlite3.Connection, urls: list[str], model: str) -> list[str]:
    have = {
        u for (u,) in con.execute("SELECT url FROM page_vec WHERE model=?", (model,))
    }
    return [u for u in urls if u not in have]


def _embed(con: sqlite3.Connection, urls: list[str], sem: Any, embed: Any) -> None:
    from workgraph.agents.study.siteindex import semantic

    texts = []
    for u in urls:
        r = con.execute(
            "SELECT title, headings, text FROM pages WHERE url=?", (u,)
        ).fetchone()
        try:
            heads = json.loads(r[1] or "[]")
        except ValueError:
            heads = []
        texts.append(semantic.page_text(r[0] or "", heads, r[2] or ""))
    for i in range(0, len(urls), semantic.BATCH):
        part = list(
            zip(
                urls[i : i + semantic.BATCH], texts[i : i + semantic.BATCH], strict=True
            )
        )
        vecs = embed([t for _, t in part])
        for (u, t), v in zip(part, vecs, strict=True):
            con.execute(
                "INSERT OR REPLACE INTO page_vec(url, model, hash, vec) "
                "VALUES (?, ?, ?, ?)",
                (u, sem.model, semantic._sig(t), semantic._pack(list(v))),
            )


def tidy_meaning(
    con: sqlite3.Connection, goals: list[Any], sem: Any, embed: Any, budget: int
) -> dict[str, int]:
    """Measure the meaning of up to ``budget`` low pages without a vector and
    score them again (words plus meaning). Removes nothing. Returns
    embedded and lifted (now relevant)."""
    from workgraph.agents.study.siteindex import semantic

    new = _unembedded(con, low_pages(con), sem.model)[:budget] if budget else []
    if not new:
        return {"embedded": 0, "lifted": 0}
    _embed(con, new, sem, embed)
    return {
        "embedded": len(new),
        "lifted": semantic.rescore_pages(con, goals, sem, new),
    }


# ---------------------------------------------------------------- the step
def _hosts(paths: HubPaths) -> list[str]:
    return store.hosts(paths)


def _each(
    paths: HubPaths, log: Log, fn: Callable[[sqlite3.Connection, str], Any]
) -> Iterator[tuple[str, Any]]:
    from workgraph.agents.study.siteindex import doctor_day

    return doctor_day.each(paths, _hosts(paths), log, fn)


def daily(paths: HubPaths, state: dict[str, Any], today: dt.date, log: Log) -> None:
    """Snapshot, stuck sites, junk pages: once a day."""
    day = today.isoformat()
    from workgraph.agents.study.siteindex import query

    full = query.status(paths)
    rows = snapshot(paths, day, full)  # raw rows: stuck() reads them
    from workgraph.agents.study.siteindex import invariants, status_view

    gone = status_view.no_longer_read(paths, full)  # report line = site status
    saved = folder(paths) / "days" / f"{day}.json"
    invariants.after_snapshot(paths, full, saved, log, gone=gone)
    past = history(paths, day, STUCK_DAYS - 1)
    hosts = stuck(rows, past)
    pushed = push_stuck(paths, hosts, state, today)
    from workgraph.agents.study.siteindex import moved as moved_pages

    moves: dict[str, int] = {}
    for host, got in _each(paths, log, lambda c, h: moved_pages.settle(c, day)):
        if got:
            moves[host] = len(got)
    removed: list[dict[str, Any]] = []
    keep = frozenset(kept(paths))
    for _host, got in _each(paths, log, lambda c, h: tidy_shape(c, h, day, keep)):
        removed += got
    _log_removed(paths, removed)
    from workgraph.agents.study.siteindex import render

    for host, got in _each(
        paths, log, lambda c, h: render.requeue_chrome_errors(c, day)
    ):
        if got:
            log(
                f"site doctor: {host}: {got} pages stored as Chrome's error page "
                "read again"
            )
    from workgraph.agents.study.siteindex import doctor_day

    found = doctor_day.unread_pages(paths, log)
    _write(folder(paths) / "unread.json", {"day": day, "hosts": found})
    # a second run the same day (``site doctor``) adds to the day's counts
    same = state.get("day") == day
    state.update(
        day=day,
        stuck=hosts,
        no_longer_read=sorted(gone),
        pushed_today=(dict(state.get("pushed_today") or {}) if same else {}) | pushed,
        shape=dict(state.get("shape") or {}) if same else {},
        meaning=dict(state.get("meaning") or {}) if same else {},
        moved=dict(state.get("moved") or {}) if same else {},
        unread_before=(
            state.get("unread_before") if same else state.get("unread_total")
        ),
        unread_total=sum(len(v) for v in found.values()),
    )
    for host, n in moves.items():
        state["moved"][host] = state["moved"].get(host, 0) + n
    state["meaning"] = {"embedded": 0, "lifted": 0} | state["meaning"]
    for r in removed:
        state["shape"][r["host"]] = state["shape"].get(r["host"], 0) + 1
    log(
        f"site doctor: {sum(_fixable(r) for r in rows.values())} failed pages on "
        f"{sum(1 for r in rows.values() if _fixable(r))} sites "
        f"({sum(int(r.get('refused', 0)) for r in rows.values())} the site "
        "refuses after every fix); "
        f"{len(hosts)} not healing ({sum(pushed.values())} pages queued again); "
        f"{len(removed)} junk pages out of search; "
        f"{sum(moves.values())} moved pages settled; "
        f"{state['unread_total']} pages read as almost nothing"
    )


def meaning(
    paths: HubPaths,
    cfg: Any,
    state: dict[str, Any],
    log: Log,
    embedder: Callable[..., Any] | None = None,
) -> None:
    """Low pages scored by meaning (model hours only); goal pages the
    words miss come back into search."""
    from workgraph.agents.study.siteindex import frontier, semantic

    if not getattr(cfg, "site_goal_semantic", False):
        return
    goals = frontier.for_run(paths, cfg)
    if not goals:
        return
    models = getattr(cfg, "models", {}) or {}
    embed, model, _why = (embedder or semantic.embedder)(
        paths, str(models.get("embedder") or "")
    )
    if embed is None:
        return  # outside the model hours, or no embedding model
    sem = semantic.Semantic.load(paths, model)
    sem.ensure_topics(goals, embed)
    sem.save(paths)
    m = state.setdefault("meaning", {"embedded": 0, "lifted": 0})
    left = {"n": EMBED_PER_RUN}  # shared by every site this run
    for host, got in _each(
        paths, log, lambda c, h: tidy_meaning(c, goals, sem, embed, left["n"])
    ):
        left["n"] = max(0, left["n"] - got["embedded"])
        m["embedded"] += got["embedded"]
        m["lifted"] += got["lifted"]
        if got["lifted"]:
            log(f"site doctor: {host}: {got['lifted']} pages now relevant by meaning")
    if m["embedded"]:
        log(
            f"site doctor: {m['embedded']} low pages scored by meaning today, "
            f"{m['lifted']} now relevant"
        )


def goal_audit(
    paths: HubPaths,
    cfg: Any,
    state: dict[str, Any],
    today: dt.date,
    log: Log,
    deadline: float | None = None,
) -> bool:
    """Every goal page audited and fixed (``siteindex_pageaudit``). With a
    ``deadline`` it may stop part way; its progress is saved and the next
    run goes on with today's sites left. True when every site is done."""
    from workgraph.agents.study.siteindex import pageaudit

    p = folder(paths) / "page_audit.json"
    got = pageaudit.run(paths, cfg, today, log, deadline=deadline, resume=_read(p, {}))
    _write(p, got)
    state["page_audit"] = {
        k: got[k]
        for k in ("pages", "audited", "sites", "fixed", "queued", "healed", "open")
    }
    return not got.get("partial")


def run(
    paths: HubPaths,
    cfg: Any,
    today: dt.date | None = None,
    log: Log = lambda m: None,
    embedder: Callable[..., Any] | None = None,
    force: bool = False,
    deadline: float | None = None,
) -> dict[str, Any]:
    """One doctor step: the daily part once a day (or ``force``), the
    meaning part every run; then the report. Returns the day's state.

    ``deadline`` (``time.monotonic()``, the scheduled job's time): the goal
    page audit stops there and goes on next run, and the meaning part waits
    for a run with time left; the daily part goes first when it fits
    (``doctor_day``). Without it all runs in one go (``site doctor``).
    One run at a time (``doctor/run.lock``): a run that finds it held writes
    nothing and returns the saved state (a late scheduled run rewrote a hand
    run's report and state.json with the day before, 2026-12-26 10:05)."""
    import contextlib
    import time

    from workgraph import featurelog
    from workgraph.agents.study.siteindex import doctor_day
    from workgraph.state import locked

    today = today or clock.today()
    p = folder(paths) / "state.json"
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(locked(folder(paths) / "run", timeout=0))
        except TimeoutError:  # one at a time, by design: not a failure
            log("site doctor: another site doctor run holds the lock; skipped")
            return dict(_read(p, {}))
        state: dict[str, Any] = dict(_read(p, {}))
        due = force or state.get("day") != today.isoformat()
        with featurelog.span("site-doctor", due=due):
            if due:
                if first := doctor_day.fits(paths, deadline):
                    doctor_day.part(paths, cfg, state, today, log)
                with featurelog.span("goal-audit"):
                    audited = goal_audit(paths, cfg, state, today, log, deadline)
                if audited and not first:
                    doctor_day.part(paths, cfg, state, today, log)
            elif audit_days.reopen(paths, cfg, today):  # sites added since
                goal_audit(paths, cfg, state, today, log, deadline)
            if deadline is None or time.monotonic() < deadline:
                with featurelog.span("meaning"):
                    meaning(paths, cfg, state, log, embedder)
        _write(p, state)
        late = deadline is not None and time.monotonic() >= deadline
        report(paths, state, progress=not late)
        return state


def random_picks(paths: HubPaths, cfg: Any, today: dt.date, log: Log) -> int:
    """Today's random audit pages (``siteindex_audit.pick``, offline score, no
    model), so ``site status`` can ask for marks: picked only by hand before,
    4 pages were marked in all (2026-12-15). Never fails the doctor."""
    from workgraph.agents.study.siteindex import audit, frontier

    try:
        goals = frontier.for_run(paths, cfg)
        if not goals:
            return 0
        n = len(audit.pick(paths, goals, today).get("pages") or [])
    except (OSError, ValueError, sqlite3.Error) as exc:
        log(f"site doctor: random audit not picked ({type(exc).__name__}: {exc})")
        return 0
    if n:
        log(
            f"site doctor: {n} random pages wait for your mark: "
            "workgraph agents study site audit"
        )
    return n


# ------------------------------------------------------------------ report
def _refresh_line(now: dict[str, Any], day: str) -> str:
    """The weekly re-read of indexed pages (``siteindex_refresh``)."""
    try:
        since = (dt.date.fromisoformat(day) - dt.timedelta(days=7)).isoformat()
    except ValueError:
        since = ""
    done = sum(1 for r in now.values() if str(r.get("refreshed") or "") > since)
    waiting = sum(int(r.get("refreshing") or 0) for r in now.values())
    return (
        f"- weekly re-read: {done} of {len(now)} sites refreshed in the last "
        f"7 days; pages waiting to be re-read: {waiting}"
    )


def _hosts_line(counts: dict[str, int]) -> str:
    top = sorted(counts.items(), key=lambda x: -x[1])
    return f"{sum(counts.values())}" + (
        " (" + ", ".join(f"{h} {n}" for h, n in top[:5]) + ")" if top else ""
    )


def report(paths: HubPaths, state: dict[str, Any], progress: bool = True) -> Path:
    """``doctor/latest.md`` (and ``<day>.md``): today against yesterday.
    ``progress`` False (the run is out of time): the progress per day, which
    reads every site's index, waits for the next run."""
    day = str(state.get("day") or "")
    now = _read(folder(paths) / "days" / f"{day}.json", {})
    prev = (history(paths, day, 1) or [{}])[-1]
    lines = [f"# Site doctor {day}", ""]
    failed = sum(_fixable(r) for r in now.values())
    before = sum(_fixable(r) for r in prev.values())
    refused = sum(int(r.get("refused", 0) or 0) for r in now.values())
    healed = sum(int(r["healed"]) for r in now.values())
    from workgraph.agents.study.siteindex import status_view

    gone = frozenset(state.get("no_longer_read") or ())
    lines += [
        # the totals site status prints, brief and health show (status_view:
        # sites no longer read count as done); before 2026-12-26 "pages
        # indexed" summed ``ok`` (off-goal included)
        f"- {metrics.line(status_view.snapshot_totals(now, gone))}",
        f"- failed pages: {failed}" + (f" (yesterday {before})" if prev else ""),
        f"- pages the site refuses after every fix (still read again): {refused}",
        f"- healed by a retry in the last 7 days: {healed}; "
        f"queued for a retry now: {sum(int(r['retrying']) for r in now.values())}",
        f"- junk pages out of search today: {sum(state.get('shape', {}).values())}",
        "- pages moved without a redirect, settled today: "
        + _hosts_line(state.get("moved") or {}),
        _refresh_line(now, day),
    ]
    if state.get("unread_total") is not None:
        was = state.get("unread_before")
        lines.append(
            f"- pages that matter read as almost nothing: {state['unread_total']}"
            + (f" (yesterday {was})" if was is not None else "")
        )
    m = state.get("meaning") or {}
    lines.append(
        f"- low pages scored by meaning today: {m.get('embedded', 0)}; "
        f"now relevant: {m.get('lifted', 0)}"
    )
    stuck_hosts = state.get("stuck") or []
    lines += ["", "## Failures that do not heal", ""]
    if not stuck_hosts:
        lines.append("None: every site's failures are healing or waiting a retry.")
    pushed = state.get("pushed_today") or {}
    chosen, seen_alive, reads = (
        _choices_alive(paths) if stuck_hosts else ({}, {}, set())
    )
    for h in stuck_hosts:
        causes = ", ".join(f"{k} {v}" for k, v in (now[h].get("causes") or {}).items())
        act = (
            f"{pushed[h]} pages queued again now"
            if h in pushed
            else why_stuck(
                now[h],
                day,
                chosen.get(h, ""),
                str((seen_alive.get(h) or {}).get("state") or ""),
                read=not reads or h in reads,
            )
        )
        lines.append(f"- {h}: {_fixable(now[h])} failed ({causes}); {act}")
    lines += ["", "## Failed pages by site (change since yesterday)", ""]
    for h, r in sorted(now.items(), key=lambda kv: -_fixable(kv[1])):
        if not _fixable(r) and not _fixable(prev.get(h) or {}):
            continue
        d = _fixable(r) - _fixable(prev.get(h) or {})
        change = f" ({'+' if d > 0 else ''}{d})" if prev else ""
        gave = r.get("refused_causes") or {}
        causes = ", ".join(
            f"{k} {v - gave.get(k, 0)}"
            for k, v in (r.get("causes") or {}).items()
            if v - gave.get(k, 0)
        )
        lines.append(f"- {h}: {_fixable(r)}{change} {causes}".rstrip())
    from workgraph.agents.study.siteindex import unread

    seen = _read(folder(paths) / "unread.json", {})
    if seen.get("day") == day:
        lines += unread.lines(dict(seen.get("hosts") or {}))
    from workgraph.agents.study.siteindex import pageaudit

    audited = _read(folder(paths) / "page_audit.json", {})
    if audited.get("day") == day:
        lines += pageaudit.lines(pageaudit.current(audited, store.hosts(paths)))
    if progress:
        lines += _daily_lines(paths)
    else:
        lines += ["", "Progress per day: next run (this run was out of time)."]
    removed = state.get("shape") or {}
    if removed:
        lines += ["", "## Pages taken out of search today", ""]
        top = sorted(removed.items(), key=lambda x: -x[1])
        lines += [f"- {h}: {n}" for h, n in top]
    lines += [
        "",
        "Undo a day's removals: workgraph agents study site doctor --undo DAY",
        "Removed pages with reasons: " + str(folder(paths) / "removed.jsonl"),
    ]
    text = "\n".join(lines) + "\n"
    for name in ("latest.md", f"{day}.md"):
        out = folder(paths) / name
        out.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(out, text)
    for old in sorted(folder(paths).glob("20*.md"))[:-KEEP_DAYS]:
        old.unlink(missing_ok=True)
    return folder(paths) / "latest.md"


def _choices_alive(
    paths: HubPaths,
) -> tuple[dict[str, str], dict[str, dict[str, Any]], set[str]]:
    """Your sign-in choices, the alive check's verdicts and the hosts the
    indexer reads (``crawl.candidates``, as ``site status`` uses), read only;
    an empty set when the list cannot be built (every site counts as read)."""
    from workgraph import report as wg_report
    from workgraph.agents.study.siteindex import alive, crawl, signin

    try:
        reads = {str(x["host"]) for x in crawl.candidates(paths)}
    except Exception:  # the report still comes out, as before
        wg_report.exception("study-sites", "doctor: sites to index")
        reads = set()
    return signin.choices(paths), alive.load(paths), reads


def _daily_lines(paths: HubPaths) -> list[str]:
    """Progress per day with each short day's cause (``siteindex_daily``)."""
    from workgraph.agents.study.siteindex import daily as siteindex_daily
    from workgraph.agents.study.siteindex import doctor_day

    try:
        rows = siteindex_daily.days(paths, late=doctor_day.progress_late())
    except TimeoutError:
        return ["", "Progress per day: next run (this run was out of time)."]
    except Exception as exc:  # the report stands without it
        _report.exception("study-sites", "_daily_lines", exc)
        return ["", f"Progress per day not available: {type(exc).__name__}: {exc}"]
    return ["", "## Progress per day", "", "```", *siteindex_daily.lines(rows), "```"]


# -------------------------------------------------------------------- undo
def undo(paths: HubPaths, day: str, host: str = "") -> int:
    """Put back in search the pages removed on ``day`` ("all" = every day),
    from their stored text, and keep them for good. Returns pages restored."""
    p = folder(paths) / "removed.jsonl"
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    rows = [json.loads(x) for x in lines if x.strip()]
    pick = [
        r for r in rows
        if (day == "all" or r["day"] == day) and (not host or host in r["host"])
    ]  # fmt: skip
    keep = _read(folder(paths) / "kept.json", {})
    n = 0
    for r in pick:
        try:
            with store.connect(paths, r["host"], create=False) as con:
                n += _restore(con, r["url"], str(r.get("was") or "ok"))
        except sqlite3.Error:
            continue
        keep[r["url"]] = r["day"]
    _write(folder(paths) / "kept.json", keep)
    rest = [r for r in rows if r not in pick]
    write_text_atomic(p, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rest))
    return n


def _restore(con: sqlite3.Connection, url: str, was: str) -> int:
    row = con.execute(
        "SELECT title, headings, text, status FROM pages WHERE url=?", (url,)
    ).fetchone()
    if row is None or row[3] != "offscope":
        return 0
    lifecycle.move(con, url, was, "undo")
    # goal_ver '' = scored again by the next run
    con.execute("UPDATE pages SET goal_ver='' WHERE url=?", (url,))
    if was == "ok" and row[2]:
        try:
            heads = " | ".join(json.loads(row[1] or "[]"))
        except ValueError:
            heads = ""
        con.execute("DELETE FROM fts WHERE url=?", (url,))
        con.execute(
            "INSERT INTO fts(url, title, headings, text) VALUES (?, ?, ?, ?)",
            (url, row[0] or "", heads, row[2]),
        )
    return 1

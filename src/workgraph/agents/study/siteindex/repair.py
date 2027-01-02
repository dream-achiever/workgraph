# SPDX-License-Identifier: Apache-2.0
"""Hourly repair of stored pages in the website index (ADR-0077 §39).

``study site status`` shows page problems a rule can repair without the
network or a model; until now only the daily doctor touched them, so a fix
released in the morning reached the index the next day. Each hour the
`study-sites-alive` job's heal step (``siteindex_heal.run``) calls ``run``:

- every rule in ``RULES`` is a (name, count, fix) triple: ``count`` reads an
  index (opened read-only, so a site with nothing to do costs one query and no
  write lock), ``fix`` repairs it and returns the URLs it changed;
- sites are taken in turn from a cursor saved in ``siteindex/repair.json``, so
  a short hour goes on where the last one stopped and every site is reached;
- an index another job holds is skipped for the hour (short busy wait);
- the pass stops at its time share (``SECONDS``) and never fails the job.

Rules today: ``guess_shell`` (a guessed well-known path stored with the
site's empty shell: ``empty``, out of search, ``siteindex_guess``),
``guess_failed`` (the same kept as a ``short`` failure),
``bad_address`` (``/undefined`` or a doubled path: ``siteindex_outage.
settle_bad_urls``), ``thin_reread`` (thin pages and short failures
read before the page reader last changed: queued to be read again first,
``siteindex_reader.queue_thin``) and ``read_bookmark`` (an indexed page
queued as not read yet: a re-read, invariant I2,
``siteindex_refresh.settle_bookmarks``). ``old_goal`` (``goal_rule``) is added
at run time: a site scored for an older goal, or by older scoring rules, is
scored again offline (invariant I3). The daily audit did that alone, by day
and not by goal version: a goal changed at 10:04 left 19,173 pages on 309
sites with the old scores (2026-12-26). While any site has old scores those
sites go first, the ones with the most goal pages (what searches read most)
before the rest, with a longer share of the hour (``OLD_SECONDS``).
``page_mark`` (``marks.rule``) scores just the pages you marked. Add a rule:
write its ``count`` and ``fix`` and append it to ``RULES``; the report,
state and tests pick it up.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store
from workgraph.state import write_text_atomic

SECONDS = 120.0  # the hourly share of the heal step (HEAL_SECONDS 900)
# the share while sites have scores for an older goal. launchd runs the
# scheduler in the background: 2,147 and 2,532 pages in 120 s, about 5 times
# slower than by hand, so 120 s an hour needed days (2026-12-27)
OLD_SECONDS = 600.0
MARGIN_S = 90.0  # kept before the scheduler's stop: recheck, report
BUSY_WAIT_S = 2.0  # an index another job writes: skipped for the hour
OLD_GOAL = "pages scored for an older goal version: scored again for the latest one"
SAMPLES = 5  # URLs kept per rule in the report


@dataclass(frozen=True)
class Rule:
    name: str
    what: str  # one line for the report
    count: Callable[[sqlite3.Connection, str], int]
    fix: Callable[[sqlite3.Connection, dt.date], list[str]]


def _guess_count(con: sqlite3.Connection, _ver: str) -> int:
    from workgraph.agents.study.siteindex import guess

    row = con.execute(
        "SELECT COUNT(*) FROM pages WHERE status='ok' AND via=? "
        "AND COALESCE(bookmarked, 0)=0 AND LENGTH(COALESCE(text, '')) < ?",
        (guess.VIA, guess.MIN_CHARS),
    ).fetchone()
    return int(row[0])


def _guess_fix(con: sqlite3.Connection, today: dt.date) -> list[str]:
    from workgraph.agents.study.siteindex import guess

    return guess.settle(con, today.isoformat())


def _failed_guess_count(con: sqlite3.Connection, _ver: str) -> int:
    from workgraph.agents.study.siteindex import guess

    return len(guess.failed(con))


def _failed_guess_fix(con: sqlite3.Connection, today: dt.date) -> list[str]:
    from workgraph.agents.study.siteindex import guess

    return guess.settle_failed(con, today.isoformat())


def _thin_count(con: sqlite3.Connection, ver: str) -> int:
    from workgraph.agents.study.siteindex import reader

    if not ver:
        return 0
    queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    day = clock.local().date().isoformat()
    return sum(u not in queued for u, _ in reader.thin_stale(con, ver, day))


def _thin_fix(con: sqlite3.Connection, today: dt.date) -> list[str]:
    from workgraph.agents.study.siteindex import reader

    return reader.queue_thin(con, today)


def _junk(con: sqlite3.Connection) -> list[str]:
    from workgraph.agents.study.siteindex import outage

    rows = con.execute(
        "SELECT url FROM queue UNION SELECT url FROM pages "
        "WHERE COALESCE(bookmarked, 0)=0 AND status NOT IN "
        "('duplicate', 'gone', 'empty', 'offscope', 'robots', 'skipped')"
    ).fetchall()
    return [u for (u,) in rows if outage._JUNK.search(u.split("?")[0])]


def _junk_count(con: sqlite3.Connection, _ver: str) -> int:
    return len(_junk(con))


def _junk_fix(con: sqlite3.Connection, _today: dt.date) -> list[str]:
    from workgraph.agents.study.siteindex import outage

    urls = _junk(con)
    if urls:
        outage.settle_bad_urls(con)
    return urls


def _bookmark_count(con: sqlite3.Connection, _ver: str) -> int:
    from workgraph.agents.study.siteindex import refresh

    return len(refresh.read_bookmarks(con))


def _bookmark_fix(con: sqlite3.Connection, _today: dt.date) -> list[str]:
    from workgraph.agents.study.siteindex import refresh

    return refresh.settle_bookmarks(con)


RULES: tuple[Rule, ...] = (
    Rule(
        "guess_shell",
        "guessed well-known paths that answered with the site's empty shell: "
        "stored as empty, out of search",
        _guess_count,
        _guess_fix,
    ),
    Rule(
        "guess_failed",
        "guessed well-known paths no page links to that answered with nothing: "
        "empty, no longer failures",
        _failed_guess_count,
        _failed_guess_fix,
    ),
    Rule(
        "bad_address",
        "addresses no page has (/undefined, a doubled path from a missed "
        "<base href>): out of the queue and search",
        _junk_count,
        _junk_fix,
    ),
    Rule(
        "thin_reread",
        "thin pages and short failures read before the page reader "
        "changed: queued to be read again first",
        _thin_count,
        _thin_fix,
    ),
    Rule(
        "read_bookmark",
        "indexed pages queued as not read yet: queued as re-reads",
        _bookmark_count,
        _bookmark_fix,
    ),
)


def goal_rule(paths: HubPaths) -> Rule | None:
    """Score a site again when its scores are for an older goal version; None
    without goals. Offline: stored text and meaning vectors, no model."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import goal_index as gidx
    from workgraph.agents.study.siteindex import pageaudit

    cfg = cfgmod.load(paths)
    goals, ver, sem = pageaudit._context(paths, cfg)
    if not goals:
        return None

    def count(con: sqlite3.Connection, _ver: str) -> int:
        row = con.execute("SELECT value FROM meta WHERE key='goal_ver'").fetchone()
        had = json.loads(row[0]) if row else ""
        return int(bool(had) and had != ver)  # never scored: its goal crawl does

    def fix(con: sqlite3.Connection, _today: dt.date) -> list[str]:
        if not pageaudit.realign(con, goals, ver, sem):
            return []
        if gidx.enabled(paths, cfg):
            gidx.sync(con)
        return [
            str(u) for (u,) in con.execute("SELECT url FROM pages WHERE status='ok'")
        ]

    return Rule(
        "old_goal",
        OLD_GOAL,
        count,
        fix,
    )


def _old_first(paths: HubPaths, hosts: list[str], rule: Rule) -> dict[str, float]:
    """The sites with old scores, most goal pages first, each with the seconds
    it needs. A site another job holds, or that cannot be read, keeps its turn
    in the round."""
    from workgraph.agents.study.siteindex.audit_days import rescore_s
    from workgraph.agents.study.siteindex.score import RELEVANT

    found: list[tuple[int, str, float]] = []
    for host in hosts:
        try:
            con = _open(paths, host, readonly=True)
            try:
                if rule.count(con, ""):
                    n = con.execute(
                        "SELECT count(*) FROM pages WHERE status='ok' AND content>=?",
                        (RELEVANT,),
                    ).fetchone()[0]
                    found.append((-int(n), host, rescore_s(con)))
            finally:
                con.close()
        except sqlite3.Error:  # its own turn below counts it busy or broken
            continue
    return {h: need for _, h, need in sorted(found)}


def _recheck(paths: HubPaths, hosts: list[str]) -> None:
    """Count the invariants of the repaired sites again, so health closes
    what the repair fixed instead of waiting for the daily doctor."""
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import invariants

    try:
        invariants.run(paths, cfgmod.load(paths), hosts)
    except Exception as exc:  # the repair itself stands
        _report.exception("study-sites-alive", "repair recheck", exc)


def _path(paths: HubPaths) -> Path:
    return store.root(paths) / "repair.json"


def load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(_path(paths).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _open(paths: HubPaths, host: str, readonly: bool) -> sqlite3.Connection:
    from workgraph import state as _state

    return _state.connect(
        store.db_path(paths, host), readonly=readonly, timeout_s=BUSY_WAIT_S
    )


def _site(
    paths: HubPaths, host: str, rules: tuple[Rule, ...], ver: str, today: dt.date
) -> dict[str, list[str]]:
    """Repair one index; {rule: urls changed}. Raises sqlite3 errors."""
    ro = _open(paths, host, readonly=True)
    try:
        due = [r for r in rules if r.count(ro, ver) > 0]
    finally:
        ro.close()
    if not due:
        return {}
    con = _open(paths, host, readonly=False)
    con.row_factory = sqlite3.Row
    out: dict[str, list[str]] = {}
    try:
        for r in due:
            if changed := r.fix(con, today):
                out[r.name] = changed
        con.commit()
    finally:
        con.close()
    return out


def run(
    paths: HubPaths,
    now: dt.datetime | None = None,
    seconds: float = SECONDS,
    rules: tuple[Rule, ...] = RULES,
    old_seconds: float | None = None,
) -> dict[str, Any]:
    """One hourly pass over as many sites as ``seconds`` allows, from the
    saved cursor. Returns {"sites", "fixed": {rule: n}, "samples", "busy",
    "errors", "left", "slow"} and saves it with the cursor to ``repair.json``.
    ``old_seconds``: a longer share for the sites with old scores only, never
    past the scheduler's stop. ``slow``: sites with old scores that need more
    time than the scheduler left; stopped half way, such a site would be undone
    and first again the next hour, for ever."""
    from workgraph.agents.schedule import deadline
    from workgraph.agents.study.siteindex import marks, reader

    now = now or clock.local()
    began = time.monotonic()
    stop = began + seconds
    limit = deadline.seconds_left()  # None: typed by hand
    room = float("inf") if limit is None else limit - MARGIN_S
    old_stop = max(stop, began + min(old_seconds or 0.0, room))
    from workgraph.agents.study.siteindex.never import never

    # a host never indexed (not a website, news ...) is dropped by the next
    # index run (``siteindex_discard.leftovers``): nothing to repair there
    hosts = [h for h in store.hosts(paths) if not never(h)]
    state = load(paths)
    start = str(state.get("cursor") or "")
    order = [h for h in hosts if h > start] + [h for h in hosts if h <= start]
    try:
        ver = reader.version()
    except Exception as exc:  # no reader fingerprint: the other rules run
        _report.exception("study-sites-alive", "repair", exc)
        ver = ""
    first: dict[str, float] = {}
    if rules is RULES:
        try:
            old = goal_rule(paths)
            rules = (*RULES, *filter(None, [old, marks.rule(paths)]))
            first = _old_first(paths, hosts, old) if old else {}
        except Exception as exc:  # no readable goals: the other rules run
            _report.exception("study-sites-alive", "repair", exc)
    touched: list[str] = []
    fixed: dict[str, int] = {r.name: 0 for r in rules}
    samples: dict[str, list[str]] = {r.name: [] for r in rules}
    seen = busy = errors = 0
    cursor = start
    slow: dict[str, int] = {}
    for host in [*first, *(h for h in order if h not in first)]:
        at = time.monotonic()
        if at >= (old_stop if host in first else stop):
            break
        left = room - (at - began)
        if host in first and first[host] > left:
            slow[host] = round(first[host])  # a later hour, begun with it
            continue
        if left < 0:  # the scheduler stops this run: the round goes on next hour
            break
        try:
            got = _site(paths, host, rules, ver, now.date())
        except sqlite3.OperationalError:  # locked by a running crawl
            busy += 1
            got = {}
        except Exception as exc:  # one broken index never stops the pass
            _report.exception("study-sites-alive", "repair", exc)
            errors += 1
            got = {}
        seen += 1
        if host not in first:  # the round goes on where it was
            cursor = host
        if got:
            touched.append(host)
        for name, urls in got.items():
            fixed[name] += len(urls)
            samples[name] = (samples[name] + urls)[:SAMPLES]
    if touched:
        _recheck(paths, touched)
    out = {
        "at": now.isoformat(timespec="seconds"),
        "sites": seen,
        "of": len(hosts),
        "fixed": fixed,
        "samples": samples,
        "busy": busy,
        "errors": errors,
        "left": max(len(hosts) - seen, 0),
        "slow": slow,
    }
    total = dict(state.get("total") or {})
    for name, n in fixed.items():
        total[name] = int(total.get(name, 0)) + n
    _path(paths).parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        _path(paths),
        json.dumps(
            {"cursor": cursor if seen < len(hosts) else "", "last": out,
             "total": total},
            indent=2,
        ),
    )  # fmt: skip
    return out


def lines(out: dict[str, Any], rules: tuple[Rule, ...] = RULES) -> list[str]:
    """Report lines for ``heal.md`` and the heal command."""
    if not out:
        return []
    head = f"site repair: {out['sites']} of {out['of']} sites checked"
    if out.get("busy"):
        head += f", {out['busy']} busy (next hour)"
    if out.get("errors"):
        head += f", {out['errors']} could not be opened"
    if slow := out.get("slow"):
        head += f", {len(slow)} too big for the time left (a later hour)"
    rows = [head]
    what = {r.name: r.what for r in rules} | {"old_goal": OLD_GOAL}
    for name, n in out.get("fixed", {}).items():
        if n:
            rows.append(f"  {name} {n}: {what.get(name, '')}")
            rows += [f"    {u}" for u in out.get("samples", {}).get(name, [])]
    if len(rows) == 1:
        rows.append("  nothing to repair in stored pages")
    return rows

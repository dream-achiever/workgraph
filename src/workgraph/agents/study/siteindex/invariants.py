# SPDX-License-Identifier: Apache-2.0
"""Checks that catch broken index numbers on every run (Phase 0, 2026-12-26).

Run after each site run (the sites read) and in the daily site doctor
(every site, plus I5). Results go to ``siteindex/invariants.json``; the
health check ``providers.site_invariants`` raises one issue per broken check
and closes it once a fresh result has the check passing again.

- I1 crawl_pct is 100% only when nothing waits (``metrics.crawl_pct``).
- I2 no ``ok`` page is also queued as waiting (only a ``refresh`` re-read
  may queue it), and every status is a ``lifecycle`` state.
- I3 every indexed page carries the current goal version (``goal_ver``).
- I4 no indexed goal page is an error page, a sign-in or paywall preview, or
  a listing page (``pageaudit.error_page``/``walled``, ``score.listing_page``).
- I5 status and doctor totals match on the same snapshot.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from workgraph import __version__, clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import lifecycle, metrics, store

FILE = "invariants.json"
SAMPLES = 3  # addresses kept per check and site
RECOUNT_S = 10.0  # per run, for sites whose saved result is out of date
CHECKS = {
    "I1": "crawl 100% while pages still wait",
    "I2": "indexed pages also queued as waiting, or a status outside the lifecycle",
    "I3": "indexed pages scored for an older goal version",
    "I4": "indexed goal pages that are error, sign-in or listing pages",
    "I5": "site status and site doctor totals differ on the same snapshot",
}
# one word per check for the health issue's id: ``issue_id`` folds digits,
# so "site invariant I3" and "... I4" gave one id (dad1d5) for all five
WORDS = {
    "I1": "crawl-done-waiting",
    "I2": "indexed-queued",
    "I3": "goal-version",
    "I4": "bad-goal-page",
    "I5": "totals-differ",
}
PER_SITE = ("I1", "I2", "I3", "I4")  # I5 compares totals, not one site
TOTAL_KEYS = ("sites", "indexed", "known", "handled", "waiting", "waiting_reread")


def path(paths: HubPaths) -> Any:
    return store.root(paths) / FILE


def load(paths: HubPaths) -> dict[str, Any]:
    from workgraph.state import read_json

    try:
        got = read_json(path(paths), default={})
    except OSError:
        return {}
    if not isinstance(got, dict):
        return {}
    hosts = got.get("hosts", {})
    if not isinstance(hosts, dict):  # no result can be read: no full check
        got.pop("full", None)
        hosts = {}
    # a site whose saved result is not one (null) is out of date, not clean
    if bad := {h for h, v in hosts.items() if not isinstance(v, dict)}:
        got["stale"] = sorted({*(got.get("stale") or []), *bad})
    got["hosts"] = {h: v for h, v in hosts.items() if h not in bad}
    return got


def current(paths: HubPaths) -> dict[str, Any]:
    """:func:`load` for readers that judge the index: results counted for
    another goal version than the goal has *now* are named under ``stale``.
    ``load`` compares with the version saved beside them, so after a goal or
    rule change every check read 0 until the next site run counted again,
    with 31,000 pages out of date (2026-12-27)."""
    from workgraph.agents.study import config as cfgmod

    data = load(paths)
    if not data:
        return data
    try:
        ver = goal_version(paths, cfgmod.load(paths))
    except (OSError, ValueError):  # goals not readable now: the saved view
        return data
    if ver and data.get("ver") != ver:
        old = {h for h, v in (data.get("hosts") or {}).items() if v.get("ver") != ver}
        data["stale"] = sorted({*(data.get("stale") or []), *old})
        data["ver"] = ver
    return data


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    from workgraph.state import write_json_atomic

    p = path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(p, data, indent=1)


def _update(
    paths: HubPaths,
    new: dict[str, Any],
    checked: dict[str, Any] | None = None,
    every: set[str] | None = None,
) -> dict[str, Any]:
    """Write ``new`` and the ``checked`` sites over the file as it is now
    (one writer at a time); sites not in ``every`` leave it."""
    from workgraph.state import locked

    path(paths).parent.mkdir(parents=True, exist_ok=True)
    with locked(path(paths)):
        data = load(paths)
        hosts = {**(data.get("hosts") or {}), **(checked or {})}
        if every is not None:
            hosts = {h: v for h, v in hosts.items() if h in every}
        data.update(new, hosts=hosts)
        _save(paths, data)
    return data


# ------------------------------------------------------------ one site
def i1(m: dict[str, Any]) -> int:
    """Pages waiting on a site whose crawl shows 100% (0 = holds)."""
    return int(m["waiting"]) if float(m["crawl_pct"]) >= 1.0 else 0


_WAITING_OK = (
    "FROM pages p JOIN queue q ON q.url = p.url "
    "WHERE p.status = 'ok' AND coalesce(q.via, '') != ?"
)


def i2(con: sqlite3.Connection) -> tuple[int, list[str]]:
    """(count, samples): ``ok`` pages also queued as waiting (any ``via`` but
    ``metrics.REREAD_VIA``), which ``known`` counts as not read yet, plus
    statuses outside ``lifecycle.STATES`` ("status X" samples). Before
    2026-12-26 I2 was outcomes + queue-only - known: 0 by algebra, since
    ``pages.url`` and ``queue.url`` are both keys, so it could never break."""
    args = (metrics.REREAD_VIA,)
    n = int(con.execute(f"SELECT COUNT(*) {_WAITING_OK}", args).fetchone()[0])
    urls = [
        str(u)
        for (u,) in con.execute(
            f"SELECT p.url {_WAITING_OK} ORDER BY p.url LIMIT {SAMPLES}", args
        )
    ]
    odd = sorted(str(s) for s in metrics.outcomes(con) if s not in lifecycle.STATES)
    return n + len(odd), urls + [f"status {s}" for s in odd]


def _indexed_where(strict: bool) -> str:
    from workgraph.agents.study.siteindex import goal_index as gidx

    return "status = 'ok'" + (f" AND NOT {gidx.UNSEARCHED}" if strict else "")


def i3(con: sqlite3.Connection, ver: str, strict: bool) -> tuple[int, list[str]]:
    """Indexed pages whose ``goal_ver`` is not ``ver`` (none when no goals)."""
    if not ver:
        return 0, []
    where = f"{_indexed_where(strict)} AND coalesce(goal_ver, '') != ?"
    n = int(
        con.execute(f"SELECT COUNT(*) FROM pages WHERE {where}", (ver,)).fetchone()[0]
    )
    urls = [
        str(u)
        for (u,) in con.execute(
            f"SELECT url FROM pages WHERE {where} ORDER BY url LIMIT {SAMPLES}", (ver,)
        )
    ]
    return n, urls


def i4(con: sqlite3.Connection, strict: bool) -> tuple[int, list[str]]:
    """Indexed goal pages that are an error page, a wall or a listing."""
    from workgraph.agents.study.siteindex import pageaudit, score
    from workgraph.agents.study.siteindex.extract import own_title

    bad: list[str] = []
    rows = con.execute(
        f"SELECT p.url, coalesce(p.title, ''), coalesce(p.text, '') FROM pages p "
        f"WHERE {_indexed_where(strict).replace('status', 'p.status')} "
        "AND coalesce(p.xcanon, '') = '' AND EXISTS (SELECT 1 FROM page_goal g "
        "WHERE g.url = p.url AND g.content >= ?)",
        (score.RELEVANT,),
    )
    for url, title, text in rows:
        if (
            pageaudit.error_page(title, text)
            or pageaudit.walled(text)
            # the title the scorer judges: "CMS Performance - HTTP Archive" is
            # a thread of a site whose name ends in "Archive", not a list
            or score.listing_page(url, own_title(title))
        ):
            bad.append(str(url))
    return len(bad), bad[:SAMPLES]


def site(
    con: sqlite3.Connection, ver: str, strict: bool, i4_on: bool = True
) -> dict[str, Any]:
    """I1-I4 for one site: count per check (0 = holds) and sample addresses."""
    m = metrics.row(con, strict)
    n2, s2 = i2(con)
    n3, s3 = i3(con, ver, strict)
    n4, s4 = i4(con, strict) if i4_on else (0, [])
    out: dict[str, Any] = {
        "I1": i1(m),
        "I2": n2,
        "I3": n3,
        "I4": n4,
        "samples": {},
    }
    if s2:
        out["samples"]["I2"] = s2
    if s3:
        out["samples"]["I3"] = s3
    if s4:
        out["samples"]["I4"] = s4
    if out["I1"]:
        out["samples"]["I1"] = [f"{m['waiting']} waiting at {m['crawl_pct']}"]
    return out


# ------------------------------------------------------------- totals
def i5(
    status_rows: list[dict[str, Any]],
    snapshot: dict[str, Any],
    gone: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Totals that differ, as "key status!=doctor": ``status_rows`` as
    ``site status`` prints them (``status_view``) against the doctor's totals
    of its saved snapshot (``doctor/days/<day>.json``, raw rows) with the
    sites no longer read (``gone``) counted the same way. Before 2026-12-26
    both sides were the same raw rows, so I5 could not see the doctor line
    and the status line differ."""
    from workgraph.agents.study.siteindex import status_view

    a = metrics.totals(status_rows)
    b = status_view.snapshot_totals(snapshot, gone)
    return [f"{k} {a[k]}!={b[k]}" for k in TOTAL_KEYS if a[k] != b[k]]


# ------------------------------------------------- results out of date
def out_of_date(paths: HubPaths, data: dict[str, Any]) -> list[str]:
    """Sites whose saved result does not describe their index: never checked,
    checked for another goal version (or before the version was saved,
    2026-12-27), or the index was written since. Their I3 was summed as current: 18,627
    pages when 29,763 had an old score (2026-12-27)."""
    ver, saved = data.get("ver"), data.get("hosts") or {}
    return [
        h
        for h in store.hosts(paths)
        if (got := saved.get(h)) is None or got.get("ver") != ver
        # found broken by older rules: a fixed rule clears it in the next run
        # (I4 named a lesson on HTTP 404 for hours after its fix, 2027-01-02)
        or (got.get("by") != __version__ and any(got.get(k) for k in PER_SITE))
        or _written(paths, h) >= _stamp(got.get("at"))
    ]


def _stamp(at: Any) -> float:
    try:
        return dt.datetime.fromisoformat(str(at or "")).timestamp()
    except ValueError:
        return 0.0


def _written(paths: HubPaths, host: str) -> float:
    """When the site's index was last written (0 when it cannot be read)."""
    db = store.db_path(paths, host)
    out = 0.0
    for p in (db, db.with_name(db.name + "-wal")):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size:  # an empty -wal is only a reader's
            out = max(out, st.st_mtime)
    return out


def goal_version(paths: HubPaths, cfg: Any) -> str:
    """The current goal version, "" without goals (I3 then holds)."""
    from workgraph.agents.study.siteindex import frontier
    from workgraph.agents.study.siteindex import goal as goalmod

    goals = frontier.for_run(paths, cfg) if cfg is not None else []
    return goalmod.version(goals) if goals else ""


def run(
    paths: HubPaths,
    cfg: Any,
    hosts: list[str] | None = None,
    *,
    status_rows: list[dict[str, Any]] | None = None,
    snapshot: dict[str, Any] | None = None,
    log: Callable[[str], None] = lambda m: None,
    ver: str | None = None,
    gone: set[str] | frozenset[str] = frozenset(),
    recount_s: float = RECOUNT_S,
) -> dict[str, Any]:
    """Check ``hosts`` (None = every site) and merge the result into
    ``invariants.json``. Other sites whose saved result is out of date
    (:func:`out_of_date`) are counted again for up to ``recount_s`` seconds;
    those left are named under ``stale``, never summed as current. With
    ``status_rows`` (the status view) and ``snapshot`` (the doctor) I5 is
    checked too and the saved totals are refreshed; ``gone``: sites no longer
    read (:func:`i5`). Never raises for one broken site (it is named under
    ``failed``). Only what this run checked is written over the saved file,
    so a crawl and a doctor at the same time keep each other's results."""
    from workgraph.agents.study.siteindex import goal_index as gidx

    every = store.hosts(paths)
    want = every if hosts is None else [h for h in hosts if h in set(every)]
    ver = goal_version(paths, cfg) if ver is None else ver
    strict = gidx.enabled(paths, cfg) if cfg is not None else gidx.enabled(paths)
    data = load(paths)
    sites = {h: v for h, v in (data.get("hosts") or {}).items() if h in set(every)}
    now = clock.local().replace(microsecond=0).isoformat()
    failed: list[str] = []
    checked: dict[str, Any] = {}

    def check(h: str) -> None:
        at = clock.local().replace(microsecond=0).isoformat()  # before the read
        try:
            with store.connect(paths, h, create=False) as con:
                got = site(con, ver, strict)
        except sqlite3.Error as exc:
            failed.append(f"{h} ({type(exc).__name__})")
            return
        sites[h] = checked[h] = {**got, "at": at, "ver": ver, "by": __version__}

    for h in want:
        check(h)
    new: dict[str, Any] = {"ver": ver, "checked": now, "failed": failed}
    data.update(hosts=sites, **new)
    left: list[str] = []
    if hosts is not None:
        stop, asked = time.monotonic() + recount_s, set(want)
        left = [h for h in out_of_date(paths, data) if h not in asked]
        left.sort(key=lambda h: str((sites.get(h) or {}).get("at") or ""))
        while left and time.monotonic() < stop:  # the oldest result first
            check(left.pop(0))
    # a site that could not be read has no result for this goal version:
    # out of date, so health does not take the check as whole and close issues
    new["stale"] = sorted({*left, *(f.split(" ", 1)[0] for f in failed)})
    if hosts is None:
        new["full"] = now
    if status_rows is not None and snapshot is not None:
        diff = i5(status_rows, snapshot, gone)
        new["I5"] = {"diff": diff, "at": now, "no_longer_read": len(gone)}
        new["totals"] = metrics.totals(status_rows)
        new["totals_at"] = now
    data = _update(paths, new, checked, set(every))
    red = broken(data)
    if red:
        log(
            "site invariants broken: "
            + "; ".join(f"{k} {CHECKS[k]}: {v['count']}" for k, v in red.items())
            + stale_text(data)
        )
    return data


def after_snapshot(
    paths: HubPaths,
    full: list[dict[str, Any]],
    saved: Any,
    log: Callable[[str], None],
    gone: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The daily site doctor's check: I1-I5 on every site, I5 between the
    status view of ``full`` (``gone`` counted as done, as ``site status``
    does) and the snapshot file just saved (``saved``). ``full`` is not
    changed. Never fails the doctor."""
    import copy

    from workgraph import report
    from workgraph.agents.study import config as cfgmod
    from workgraph.agents.study.siteindex import status_view
    from workgraph.state import read_json

    try:
        snap = read_json(saved, default={})
        snap = snap if isinstance(snap, dict) else {}
        cfg = cfgmod.load(paths)
        view = copy.deepcopy(full)
        status_view.apply(view, gone)
        return run(
            paths, cfg, None, status_rows=view, snapshot=snap, log=log, gone=gone
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        report.exception("study-sites", "site invariants", exc)
        log(f"site doctor: invariants not checked ({type(exc).__name__}: {exc})")
        return {}


def stale_text(data: dict[str, Any]) -> str:
    """The words for the sites whose result is out of date ("" for none)."""
    n = len(data.get("stale") or [])
    return f" ({n} sites out of date, not counted: the next runs check them)" * bool(n)


def broken(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Check -> {"count", "hosts", "samples"} for every broken check. Only
    results for the current goal version and index count (``stale``: not)."""
    out: dict[str, dict[str, Any]] = {}
    stale = set(data.get("stale") or [])
    for h, got in sorted((data.get("hosts") or {}).items()):
        if h in stale or got.get("ver", data.get("ver")) != data.get("ver"):
            continue
        for k in PER_SITE:
            n = int(got.get(k) or 0)
            if not n:
                continue
            e = out.setdefault(k, {"count": 0, "hosts": [], "samples": []})
            e["count"] += n
            e["hosts"].append(f"{h} ({n})")
            e["samples"] += [f"{h}: {s}" for s in (got.get("samples") or {}).get(k, [])]
    diff = (data.get("I5") or {}).get("diff") or []
    if diff:
        out["I5"] = {"count": len(diff), "hosts": [], "samples": list(diff)}
    return out


def fresh(data: dict[str, Any], now: dt.datetime, hours: int = 26) -> bool:
    """A full check ran in the last ``hours`` hours and no site's result is
    out of date (the saved result is the truth)."""
    if data.get("stale"):
        return False
    try:
        at = dt.datetime.fromisoformat(str(data.get("full") or ""))
    except ValueError:
        return False
    return now.replace(tzinfo=None) - at.replace(tzinfo=None) <= dt.timedelta(
        hours=hours
    )


def totals_line(paths: HubPaths) -> str:
    """The index totals of the last doctor or status snapshot, with its time."""
    data = load(paths)
    t = data.get("totals")
    if not isinstance(t, dict) or not t:
        return ""
    return f"index ({str(data.get('totals_at') or '')[:16]}): {metrics.line(t)}"


def remember_totals(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    """Save the totals of ``site status`` rows (brief and health read them)."""
    at = clock.local().replace(microsecond=0).isoformat()
    _update(paths, {"totals": metrics.totals(rows), "totals_at": at})

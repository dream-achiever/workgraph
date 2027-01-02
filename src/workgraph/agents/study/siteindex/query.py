# SPDX-License-Identifier: Apache-2.0
"""Ask the site indexes, like ``codegraph explore`` asks a repo (ADR-0077 §39).

- ``explore``: full-text search over every indexed site (or one): the best
  passages with their page, kind, level and where they sit (the course they
  belong to, the next lesson);
- ``path``: a learning path from one page or topic to another along
  ``next`` / ``prereq`` / ``contains`` / ``links`` / ``covers`` edges;
- ``explain``: one topic across all your sites, foundation to expert, with
  its interview questions and cheatsheet entries;
- ``offers``: one site's map (offerings, core topics, clusters, courses,
  last run, sign-in);
- ``status``: every index in one table.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import re
import sqlite3
from collections import deque
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.notes import kb
from workgraph.agents.study.siteindex import graph, lifecycle, store

TIER_ORDER = {"foundation": 0, "intermediate": 1, "expert": 2}
MAX_PATH = 12
# page states that are not failures: read (indexed), gone, or settled on
# purpose and never read again (``lifecycle.OUTCOME``, ADR-0111: duplicate,
# robots.txt, skipped, offscope, empty, gaveup), plus behind a sign-in (shown
# in its own "wall" column). Derived from the lifecycle so the two agree.
NOT_FAILED = frozenset(
    s for s, end in lifecycle.OUTCOME.items() if end in ("indexed", "gone", "settled")
) | {"signin"}


# outcomes shown under "not failures" in ``study site status``
OUTCOMES = ("duplicate", "robots", "skipped", "offscope", "empty", "gaveup")


def _fts_query(text: str) -> str:
    words = kb.terms(text) or re.findall(r"[a-z0-9]+", text.lower())
    return " OR ".join(f'"{w}"' for w in words[:12])


def _hosts(paths: HubPaths, host: str = "") -> list[str]:
    all_ = store.hosts(paths)
    if not host:
        return all_
    want = store.folder(paths, host).name
    return [h for h in all_ if h == want or h.endswith("." + want)]


def explore(
    paths: HubPaths, query: str, host: str = "", k: int = 8
) -> list[dict[str, Any]]:
    q = _fts_query(query)
    if not q:
        return []
    found: list[dict[str, Any]] = []
    for h in _hosts(paths, host):
        with store.connect(paths, h, create=False) as con:
            try:
                rows = con.execute(
                    "SELECT f.url, f.title, bm25(fts, 0, 4.0, 2.0, 1.0) score, "
                    "snippet(fts, 3, '[', ']', ' … ', 40) snip, p.kind, p.tier, "
                    "p.archived, p.signed FROM fts f JOIN pages p ON p.url=f.url "
                    "WHERE fts MATCH ? ORDER BY score LIMIT ?",
                    (q, k),
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                found.append(dict(r) | {"host": h} | _where(con, r["url"]))
    found.sort(key=lambda r: r["score"])
    return found[:k]


def _where(con: sqlite3.Connection, url: str) -> dict[str, Any]:
    node = con.execute(
        "SELECT parent FROM nodes WHERE id=?", (graph.pid(url),)
    ).fetchone()
    out: dict[str, Any] = {}
    if node and node["parent"]:
        par = con.execute(
            "SELECT title, url FROM nodes WHERE id=?", (node["parent"],)
        ).fetchone()
        if par:
            out["in"] = {"title": par["title"], "url": par["url"]}
    nxt = con.execute(
        "SELECT n.title, n.url FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.src=? AND e.rel='next' LIMIT 1",
        (graph.pid(url),),
    ).fetchone()
    if nxt:
        out["next"] = {"title": nxt["title"], "url": nxt["url"]}
    return out


def _find(con: sqlite3.Connection, text: str) -> str:
    """Node id for a URL, a topic or a page title."""
    if text.startswith(("http://", "https://")):
        from workgraph.agents.study.siteindex.extract import norm_url

        return graph.pid(norm_url(text))
    low = text.lower().strip()
    row = con.execute("SELECT id FROM nodes WHERE id=?", (f"t:{low}",)).fetchone()
    if row:
        return str(row[0])
    row = con.execute(
        "SELECT id FROM nodes WHERE kind NOT IN ('question','cheat','video') "
        "AND lower(title) LIKE ? ORDER BY length(title) LIMIT 1",
        (f"%{low}%",),
    ).fetchone()
    return str(row[0]) if row else ""


def path(paths: HubPaths, host: str, start: str, end: str) -> list[dict[str, Any]]:
    """Shortest learning path from ``start`` to ``end`` inside one site."""
    for h in _hosts(paths, host)[:1]:
        with store.connect(paths, h, create=False) as con:
            a, b = _find(con, start), _find(con, end)
            if not a or not b:
                return []
            nxt: dict[str, list[str]] = {}
            for src, dst, rel in con.execute("SELECT src, dst, rel FROM edges"):
                nxt.setdefault(src, []).append(dst)
                if rel == "covers":  # a topic leads to the pages covering it
                    nxt.setdefault(dst, []).append(src)
            prev: dict[str, str] = {a: ""}
            todo = deque([a])
            while todo and b not in prev:
                cur = todo.popleft()
                for n in nxt.get(cur, []):
                    if n not in prev:
                        prev[n] = cur
                        todo.append(n)
            if b not in prev:
                return []
            chain = [b]
            while prev[chain[-1]]:
                chain.append(prev[chain[-1]])
            chain.reverse()
            out = []
            for nid in chain[: MAX_PATH * 2]:
                n = con.execute(
                    "SELECT kind, title, url FROM nodes WHERE id=?", (nid,)
                ).fetchone()
                out.append(dict(n) if n else {"kind": "page", "title": nid, "url": ""})
            return out
    return []


def _off_goal(con: sqlite3.Connection, url: str, scored: bool) -> bool:
    """A page of a goal-scored site that is relevant to none of the goals."""
    if not scored:
        return False
    from workgraph.agents.study.siteindex.score import RELEVANT

    got = con.execute(
        "SELECT MAX(content) FROM page_goal WHERE url=?", (url,)
    ).fetchone()
    return not (got and got[0] is not None and got[0] >= RELEVANT)


def explain(
    paths: HubPaths, topic: str, k: int = 12, goal_only: bool = False
) -> dict[str, Any]:
    """Pages, questions and cheats on ``topic``; ``goal_only``: only from
    pages relevant to a goal (in sites with goal scores)."""
    t = " ".join(topic.lower().split())
    try:
        data = json.loads(graph.topics_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    where = dict(data.get(t) or {})
    pages: list[dict[str, Any]] = []
    questions: list[dict[str, Any]] = []
    cheats: list[dict[str, Any]] = []
    for h in _hosts(paths):
        with store.connect(paths, h, create=False) as con:
            rows = con.execute(
                "SELECT p.url, p.title, p.kind, p.tier FROM edges e "
                "JOIN pages p ON 'p:'||p.url=e.src WHERE e.rel='covers' AND e.dst=? "
                "AND p.status='ok'",
                (f"t:{t}",),
            ).fetchall()
            rows += con.execute(
                "SELECT url, title, kind, tier FROM pages WHERE status='ok' AND "
                "lower(title) LIKE ? LIMIT 20",
                (f"%{t}%",),
            ).fetchall()
            scored = goal_only and (
                con.execute("SELECT 1 FROM page_goal LIMIT 1").fetchone() is not None
            )
            rows = [r for r in rows if not _off_goal(con, r["url"], scored)]
            for r in rows:
                pages.append(dict(r) | {"host": h})
            if rows:
                where.setdefault(h, len(rows))
            for kind, bucket in (("question", questions), ("cheat", cheats)):
                for n in con.execute(
                    "SELECT title, url, data FROM nodes WHERE kind=? AND "
                    "lower(title) LIKE ? LIMIT 10",
                    (kind, f"%{t}%"),
                ):
                    if _off_goal(con, n["url"], scored):
                        continue
                    item = {"text": n["title"], "url": n["url"], "host": h}
                    if kind == "cheat":
                        item["back"] = json.loads(n["data"] or "{}").get("back", "")
                    bucket.append(item)
    seen: set[str] = set()
    uniq = []
    for p in sorted(
        pages, key=lambda p: (TIER_ORDER.get(p["tier"] or "", 1), p["title"] or "")
    ):
        if p["url"] not in seen:
            seen.add(p["url"])
            uniq.append(p)
    return {
        "topic": t,
        "sites": where,
        "pages": uniq[:k],
        "questions": questions[:k],
        "cheats": cheats[:k],
    }


def offers(paths: HubPaths, host: str) -> dict[str, Any]:
    for h in _hosts(paths, host)[:1]:
        with store.connect(paths, h, create=False) as con:
            out = {"host": h, **store.counts(con)}
            for key in (
                "offerings",
                "core",
                "clusters",
                "courses",
                "last_run",
                "account",
                "signin",
                "site",
            ):
                out[key] = store.get_meta(con, key)
            return out
    raise FileNotFoundError(f"no index for {host} (run `study site index {host}`)")


def refused(con: sqlite3.Connection) -> dict[str, int]:
    """Failed pages every fix of workgraph already tried, by cause: a bot
    block (stored only after the site's feed, API and the Internet Archive all
    missed) or a passing failure whose retry was read and failed again
    (``siteindex_outage`` try count, not waiting in the queue). Bot blocks are
    read again weekly; passing failures after 7 and 30 days, then monthly
    for goal pages (``siteindex_outage.goal_page``), others given up.
    ``status`` shows them apart from failures workgraph can still fix.
    """
    from workgraph.agents.study.siteindex import outage

    tries = store.get_meta(con, outage.FAILED_META) or {}
    out: dict[str, int] = {}
    marks = ",".join("?" * len(outage.FAILED))
    for url, st in con.execute(
        f"SELECT url, status FROM pages WHERE (status='blocked' "
        f"OR (status IN ({marks}) AND bookmarked=0)) "
        "AND url NOT IN (SELECT url FROM queue WHERE via='retry')",
        outage.FAILED,
    ):
        if st in NOT_FAILED:
            continue  # "signin" is a wall, not a failure
        if st == "blocked" or int(tries.get(url, 0) or 0) >= 1:
            out[st] = out.get(st, 0) + 1
    return out


# A finished crawl (nothing waiting but weekly re-reads) that put no page in
# the index is not "done": it is "nothing found", with why. Before, such a
# site showed a full 100% bar (46 sites on 2026-12-25, mistral.ai with its 29
# posts all out of scope among them).
DONE = "done"
NOTHING = "nothing found"
# what the tried pages of a site with nothing indexed ended as, in the words
# shown after "nothing found:"; order breaks ties
EMPTY_KINDS = (
    ("offscope", "out of scope"),
    ("offgoal", "read but fit no goal"),
    ("failed", "failed"),
    ("notext", "with no text to read"),
    ("blocked", "refused by the site"),
    ("gone", "gone"),
    ("robots", "refused by robots.txt"),
    ("duplicate", "duplicates"),
    ("empty", "empty"),
    ("signin", "behind a sign-in"),
    ("gaveup", "given up"),
    ("skipped", "skipped"),
)
NO_URLS = "no URLs found"
UNREAD = "unread"  # no crawl has run on the site yet: waiting, not finished
NOT_READ = "not read yet"
# ends a guessed address (``siteindex_guess``: /course, /learn ... on every
# site) may have; they say nothing about the site
GUESS_ENDS = ("gone", "empty", "duplicate", "blocked", "network")
# a site of at most this many real pages, each read as no text even in the
# study browser, is an app (speedscope.app, portal.azure.com), not a failure;
# more such pages on one site: its reader is wrong, still "failed"
APP_PAGES = 2
TEXTLESS = ("short", "scripts")


def guess_ends(con: sqlite3.Connection, host: str = "") -> dict[str, int]:
    """How many of the site's ``GUESS_ENDS`` pages were only guessed: 32
    sites read "nothing found: gone" for the crawl's own 19 guesses, though
    every real page was read and fits no goal (2026-12-26). With ``host``,
    out-of-scope pages of another site count here too: they say nothing about
    this one (ryanlr.github.io is gone; its one bookmark forwards to
    programcreek.com, 2026-12-29)."""
    from workgraph.agents.study.siteindex import guess

    marks = ",".join("?" * len(GUESS_ENDS))
    out: dict[str, int] = {}
    for url, st in con.execute(
        f"SELECT url, status FROM pages WHERE status IN ({marks}) "
        "AND coalesce(bookmarked, 0)=0",
        GUESS_ENDS,
    ).fetchall():
        if guess.only_guessed(con, url):
            out[st] = out.get(st, 0) + 1
    if host:
        from workgraph.agents.study.siteindex.extract import same_site

        n = sum(
            not same_site(str(url), host)
            for (url,) in con.execute("SELECT url FROM pages WHERE status='offscope'")
        )
        if n:
            out["offscope"] = n
    return out


def finish(row: dict[str, Any]) -> tuple[str, str, str]:
    """(state, kind, why) of one :func:`status` row: ``("", "", "")`` while
    pages wait, ``(DONE, "", "")`` when finished with indexed pages, else
    ``(NOTHING, kind, why)``; kind is the main :data:`EMPTY_KINDS` name, or
    ``"none"`` when no page was ever tried (``why`` = :data:`NO_URLS`)."""
    if float(row.get("progress") or 0) < 1.0:
        return "", "", ""
    if int(row.get("indexed", row.get("ok", 0)) or 0) > 0:
        return DONE, "", ""
    if not int(row.get("tried") or 0):
        if row.get("last") == "":  # never crawled (addons.mozilla.org)
            return NOTHING, UNREAD, NOT_READ
        return NOTHING, "none", NO_URLS
    outcomes = row.get("outcomes") or {}
    have = {
        "offgoal": int(row.get("offgoal") or 0),
        # a bot block or HTTP 403 is the site's refusal, not a failed read
        "failed": int(row.get("failed") or 0) - int(row.get("blocked") or 0),
        "blocked": int(row.get("blocked") or 0),
        "gone": int(row.get("gone") or 0),
        "signin": int(row.get("signin") or 0),
    }
    guesses = dict(row.get("guess_ends") or {})
    # an unreachable guessed address is counted in "failed"
    guesses["failed"] = guesses.pop("network", 0)
    textless = int(row.get("textless") or 0)
    if 0 < textless <= APP_PAGES and have["failed"] - guesses["failed"] == textless:
        have["notext"] = textless
        have["failed"] = 0
    every = {k: int(have.get(k, outcomes.get(k, 0)) or 0) for k, _ in EMPTY_KINDS}
    real = {k: max(0, n - int(guesses.get(k) or 0)) for k, n in every.items()}
    use = real if any(real.values()) else every  # nothing but guesses: say so
    got = [(k, n, label) for k, label in EMPTY_KINDS if (n := use[k])]
    if not got:  # tried pages that are none of the known ends
        return NOTHING, "none", NO_URLS
    # stable: EMPTY_KINDS order on ties; a second copy is never the reason
    got.sort(key=lambda x: (x[0] == "duplicate", -x[1]))
    if len(got) == 1:
        k, n, label = got[0]
        return NOTHING, k, f"all {n} page{'s' * (n != 1)} {label}"
    return NOTHING, got[0][0], ", ".join(f"{n} {label}" for _, n, label in got)


def set_finish(row: dict[str, Any]) -> dict[str, Any]:
    """Put :func:`finish` on the row as ``state``, ``empty_kind`` and
    ``empty_why`` (old readers ignore the new keys)."""
    row["state"], row["empty_kind"], row["empty_why"] = finish(row)
    return row


# the code :func:`_ends` depends on: an edit counts every site again
ENDS_CODE = ("query", "metrics", "goal_index", "guess", "lifecycle")


def _ends(paths: HubPaths, host: str, strict: bool) -> list[dict[str, Any]]:
    """One site's counts and guessed ends, read only (no DDL)."""
    from workgraph import state as _state
    from workgraph.agents.study.siteindex import metrics

    con = _state.connect(store.db_path(paths, host), readonly=True, timeout_s=5)
    try:
        # the counts :func:`status` reads (siteindex_metrics.part), not a
        # formula of its own: before 2026-12-26 they were counted here
        m = metrics.part(con, strict)
        day = str((store.get_meta(con, "last_run") or {}).get("day") or "")
        return [m, guess_ends(con, host) if not m["indexed"] else {}, {"day": day}]
    finally:
        con.close()


def nothing_found(paths: HubPaths) -> list[dict[str, Any]]:
    """Sites whose crawl finished with nothing indexed, read only and with
    the same counts as :func:`status` (no DDL, a busy index is left out):
    ``host``, ``kind``, ``why``, ``tried``. For the health check."""
    from workgraph.agents.study.siteindex import goal_index as gidx
    from workgraph.agents.study.siteindex import plan_cache

    strict = gidx.enabled(paths)
    # a site's counts are kept until its index changes: opening all 900 cost
    # the health run minutes under launchd (stopped at 600 s, 2026-12-28)
    key = plan_cache.key_of(ENDS_CODE, strict)
    out = []
    for h in store.hosts(paths):
        try:
            m, ends, last = plan_cache.rows(
                paths, h, "ends", key, functools.partial(_ends, paths, h, strict)
            )
        except (OSError, sqlite3.Error):
            continue
        by = m["outcomes"]
        row = {
            "progress": m["crawl_pct"],
            "ok": by.get("ok", 0),
            "indexed": m["indexed"],
            "offgoal": m["offgoal_dormant"],
            "tried": sum(by.values()),
            "failed": sum(m["failures"].values()),
            "textless": sum(m["failures"].get(k, 0) for k in TEXTLESS),
            "blocked": by.get("blocked", 0),
            "last": last["day"],
            "gone": by.get("gone", 0),
            "signin": by.get("signin", 0),
            "outcomes": {s: by[s] for s in OUTCOMES if by.get(s)},
            "guess_ends": ends,
        }
        state, kind, why = finish(row)
        if state == NOTHING and kind != UNREAD:
            out.append({"host": h, "kind": kind, "why": why, "tried": row["tried"]})
    return out


# the code one status row depends on: an edit counts every site again
STATUS_CODE = (
    *ENDS_CODE, "goal_flow", "pageaudit", "inventory", "score", "store",
    "extract", "refresh",
)  # fmt: skip
STATUS_READERS = 8  # indexes read at once: one by one, 1,275 took 37 s of disk waits


def status(paths: HubPaths) -> list[dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor

    from workgraph.agents.study.siteindex import audit_days, plan_cache
    from workgraph.agents.study.siteindex import goal_index as gidx

    strict = gidx.enabled(paths)  # goal_only: off-goal pages are not indexed
    audits = audit_days.audited(paths)  # host -> its last goal audit
    since = (clock.today() - dt.timedelta(days=7)).isoformat()
    # a site's counts are kept until its index or this code changes: a run
    # touches a few of 1,300 sites
    key = plan_cache.key_of(STATUS_CODE, strict)

    def one(h: str) -> dict[str, Any]:
        got = plan_cache.rows(
            paths, h, "status", key, lambda: [_counted(paths, h, strict)]
        )
        row = dict(got[0])
        row["healed"] = sum(n for day, n in row["healed"].items() if day >= since)
        row["goal_audit"] = str((audits.get(h) or {}).get("day") or "")
        return set_finish(row)

    with ThreadPoolExecutor(STATUS_READERS) as pool:
        out = list(pool.map(one, store.hosts(paths)))
    out.sort(key=lambda r: -r["ok"])
    return out


def _counted(paths: HubPaths, h: str, strict: bool) -> dict[str, Any]:
    """One site's status counts, read only: no schema write, no wait for the
    index another job writes. An index from before a column was added is
    opened the writing way once, which adds it."""
    from workgraph import state as _state

    p = store.db_path(paths, h)
    try:
        con = _state.connect(p, readonly=True, timeout_s=5)
        con.row_factory = sqlite3.Row
        try:
            return _counts_of(con, h, strict)
        finally:
            con.close()
    except sqlite3.OperationalError:
        with store.connect(paths, h, create=False) as rw:
            return _counts_of(rw, h, strict)


def _counts_of(con: sqlite3.Connection, h: str, strict: bool) -> dict[str, Any]:
    from workgraph.agents.study.siteindex import goal_flow, metrics

    c = store.counts(con)
    # every count under its one definition (siteindex_metrics); the
    # old keys below stay as aliases because consumers read them
    m = metrics.row(con, strict)
    offgoal = m["offgoal_dormant"]
    by = m["outcomes"]  # stored pages by status
    tried = sum(by.values())
    # failures by cause; duplicates, robots.txt refusals and skipped
    # pages are outcomes, not failures (they never come back)
    causes = m["failures"]
    healed = dict(  # per day: the last 7 are added up when the row is shown
        con.execute(
            "SELECT substr(fetched,1,10), COUNT(*) FROM pages "
            "WHERE via='retry' AND status='ok' GROUP BY 1"
        ).fetchall()
    )
    retrying = con.execute("SELECT COUNT(*) FROM queue WHERE via='retry'").fetchone()[0]
    # a good page queued for its weekly re-read (siteindex_refresh) is
    # handled already: it must not lower the progress bar every week
    refreshing = m["waiting_reread"]
    gave = m["refused_causes"]
    row: dict[str, Any] = {
        "host": h,
        "ok": by.get("ok", 0),
        # read pages that fit no goal: kept out of the index
        "offgoal": offgoal,
        "indexed": m["indexed"],
        # every queue row (metrics.queued): waiting + re-reads
        "queued": m["waiting"] + m["waiting_reread"],
        "signin": by.get("signin", 0),
        "gone": by.get("gone", 0),
        "nodes": sum(c["nodes"].values()),
        "edges": c["edges"],
        "signed": c["signed"],
        "kinds": {str(k or ""): n for k, n in c["kinds"].items()},
        "last": (store.get_meta(con, "last_run") or {}).get("day", ""),
        "tried": tried,
        "failed": sum(causes.values()),
        "textless": sum(causes.get(k, 0) for k in TEXTLESS),
        "blocked": by.get("blocked", 0),
        "causes": causes,
        # failures workgraph can still fix, and those the site
        # refuses after every fix ("failed" stays the sum of both)
        "fixable": m["failed_fixable"],
        "refused": m["refused"],
        "refused_causes": gave,
        "outcomes": {s: by[s] for s in OUTCOMES if by.get(s)},
        "guess_ends": {} if m["indexed"] else guess_ends(con, h),
        "healed": healed,
        "retrying": retrying,
        "refreshing": refreshing,
        "refreshed": str((store.get_meta(con, "refresh") or {}).get("last") or ""),
        # crawl_pct (1.0 only when nothing waits: I1)
        "progress": m["crawl_pct"],
        # the two counts behind progress, so groups add up exactly
        "done": m["handled"],
        "known": m["known"],
        # glossary names (siteindex_metrics); queued = both below
        "handled": m["handled"],
        "waiting": m["waiting"],
        "waiting_reread": m["waiting_reread"],
        "offgoal_dormant": offgoal,
        "failed_fixable": m["failed_fixable"],
        "goal_indexed": m["goal_indexed"],
        "goal_unread": m["goal_unread"],
        "goal_pct": m["goal_pct"],
        # goal links kept in the site's list, not in goal_unread
        "goal_listed": m["goal_listed"],
        goal_flow.META: goal_flow.counters(con),
        "crawl_pct": m["crawl_pct"],
    }
    return row

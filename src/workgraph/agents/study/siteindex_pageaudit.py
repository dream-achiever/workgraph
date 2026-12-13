# SPDX-License-Identifier: Apache-2.0
"""Daily audit of every goal page (ADR-0077 §39, site doctor).

The study pack, search and ``workgraph_site_explore`` answer from the pages
that fit your goal (``page_goal.content`` >= ``RELEVANT``). The other doctor
checks look at failed pages, junk shapes and the few pages that lead to goal
pages; none looked at every goal page. Measured on 2026-12-13 over 15,529
goal pages on 334 sites: 336 read as under 400 characters (neetcode question
pages read as "Get Pro Access Sign In", firstround.com articles as 101
characters, ``systemdesign.one`` as nothing), 25 LeetCode posts still holding
escaped emoji (``\\uD83D``), 8 pages missing from search and 1 without a
title. This audit runs once a day from the site doctor over every goal page
of every site, and fixes what it finds:

- a site scored for an older goal is scored again for the current one,
  offline (stored meaning vectors only, no model runs);
- fixed at once, offline: a page missing from search (``search``: its
  full-text row is put back), a page without a title (``untitled``: named
  from its first heading or line), escaped characters (``escaped``: decoded);
- read again by the next crawl, first on the site (``thin``: under
  ``THIN_CHARS`` characters and not read from the site's own data; ``pdf``:
  a PDF stored as the file's raw bytes). The stored ETag is cleared first,
  so the site cannot answer "not modified" and keep the bad copy. The re-read
  goes through the browser for JavaScript pages and keeps the good copy when
  it fails (``siteindex_refresh.VIA``), and the planner visits such a site
  first (``waiting``);
- a page still wrong after ``MAX_TRIES`` re-reads is listed with its likely
  cause and the fix to try, and read again every ``RETRY_DAYS``.

Nothing is removed. Coverage is reported: goal pages audited out of all goal
pages, and sites audited out of all indexed sites, naming any site whose
index could not be opened. Full list: ``doctor/page_audit.json``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import urllib.parse
from collections import Counter
from typing import Any

from workgraph.agents.study import siteindex_store as store
from workgraph.agents.study.siteindex_refresh import VIA as REREAD
from workgraph.agents.study.siteindex_score import RELEVANT
from workgraph.agents.study.siteindex_unread import THIN_CHARS

META = "page_audit"  # url -> {"issue", "tries", "first", "last"}
MAX_TRIES = 3  # re-reads before a page is listed as still wrong
RETRY_DAYS = 7  # a page still wrong is read again this often
PRIO = 2.9  # after bookmarks (3.0), before start pages (2.5) and re-reads
SHOWN = 25  # pages still wrong shown in the report (the file has all)
TITLE_MAX = 120

ISSUES: dict[str, str] = {
    "search": "missing from search: put back from its stored text",
    "untitled": "no title: named from its first heading",
    "escaped": "escaped characters (\\uD83D, \\n) in its text: decoded",
    "pdf": "a PDF stored as raw bytes: read again as text",
    "thin": f"under {THIN_CHARS} characters: read again (the browser draws "
    "JavaScript pages)",
}
OFFLINE = ("search", "untitled", "escaped")
REREAD_ISSUES = ("pdf", "thin")
# a UTF-16 pair left escaped (an emoji): never meant as reading text
_PAIR = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}")


def _from_api(url: str) -> bool:
    from workgraph.agents.study import siteindex_unread as unread

    return unread.from_api(url)


def escaped(url: str, text: str) -> bool:
    """Text still holding escapes: an emoji as a UTF-16 pair anywhere, or a
    post read from a site's JSON with more ``\\n`` escapes than lines."""
    if _PAIR.search(text):
        return True
    lit = text.count("\\n")
    return lit >= 5 and lit > text.count("\n") and _from_api(url)


def unescape(url: str, text: str) -> str:
    """``text`` decoded: everything for a post from a site's JSON (the
    LeetCode reader's own decoder), only the emoji pairs elsewhere (a code
    sample's ``\\n`` stays as written)."""
    from workgraph.agents.study.bookmarks_readers import _lc_unescape

    if _from_api(url):
        return _lc_unescape(text)
    return _PAIR.sub(lambda m: _lc_unescape(m.group(0)), text)


def issues_of(url: str, title: str, text: str, in_search: bool) -> list[str]:
    """What is wrong with one goal page (``ISSUES`` keys, offline ones first)."""
    out: list[str] = []
    body = text.strip()
    if body and not in_search:
        out.append("search")
    if not (title or "").strip():
        out.append("untitled")
    if escaped(url, text):
        out.append("escaped")
    if body.startswith("%PDF-"):
        out.append("pdf")
    elif len(body) < THIN_CHARS and not _from_api(url):
        out.append("thin")
    return out


def _title(url: str, headings: str, text: str) -> str:
    try:
        heads = [str(h).strip() for h in json.loads(headings or "[]")]
    except ValueError:
        heads = []
    for h in heads:
        if h:
            return h.lstrip("# ")[:TITLE_MAX]
    for line in text.splitlines():
        if line.strip():
            return line.strip().lstrip("# ")[:TITLE_MAX]
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    return (path.rsplit("/", 1)[-1] or url)[:TITLE_MAX]


def _reindex(con: sqlite3.Connection, url: str) -> None:
    """The page's full-text row from its stored row (``save_page`` shape)."""
    title, headings, text = con.execute(
        "SELECT coalesce(title,''), coalesce(headings,'[]'), coalesce(text,'') "
        "FROM pages WHERE url=?",
        (url,),
    ).fetchone()
    try:
        heads = [str(h) for h in json.loads(headings or "[]")]
    except ValueError:
        heads = []
    con.execute("DELETE FROM fts WHERE url=?", (url,))
    con.execute(
        "INSERT INTO fts(url, title, headings, text) VALUES (?, ?, ?, ?)",
        (url, title, " | ".join(heads), text),
    )


def fix_offline(
    con: sqlite3.Connection, url: str, found: list[str], headings: str, text: str
) -> list[str]:
    """Fix ``found``'s offline issues now; returns the ones fixed."""
    done = []
    if "untitled" in found:
        con.execute(
            "UPDATE pages SET title=? WHERE url=?", (_title(url, headings, text), url)
        )
        done.append("untitled")
    if "escaped" in found:
        con.execute("UPDATE pages SET text=? WHERE url=?", (unescape(url, text), url))
        done.append("escaped")
    if done or "search" in found:
        _reindex(con, url)
        if "search" in found:
            done.append("search")
    return done


def goal_pages(con: sqlite3.Connection) -> list[tuple[str, str, str, str, int, int]]:
    """(url, title, headings, text, in search, depth) of every goal page."""
    return con.execute(
        """
        SELECT p.url, coalesce(p.title, ''), coalesce(p.headings, '[]'),
               coalesce(p.text, ''),
               EXISTS (SELECT 1 FROM fts f WHERE f.url = p.url),
               coalesce(p.depth, 0)
        FROM pages p
        WHERE p.status = 'ok' AND coalesce(p.xcanon, '') = ''
          AND EXISTS (SELECT 1 FROM page_goal g
                      WHERE g.url = p.url AND g.content >= ?)
        ORDER BY p.url
        """,
        (RELEVANT,),
    ).fetchall()


def _due(e: dict[str, Any], today: dt.date) -> bool:
    """A page still wrong after every re-read: read again each RETRY_DAYS."""
    try:
        last = dt.date.fromisoformat(str(e.get("last") or "")[:10])
    except ValueError:
        return True
    return int(e.get("tries", 0)) < MAX_TRIES or (today - last).days >= RETRY_DAYS


def audit(con: sqlite3.Connection, today: dt.date) -> dict[str, Any]:
    """Audit and fix every goal page of one index. Returns the counts and
    the pages still wrong."""
    from workgraph.agents.study import siteindex_unread as unread

    day = today.isoformat()
    old: dict[str, dict[str, Any]] = dict(store.get_meta(con, META) or {})
    rows = goal_pages(con)
    queued_now = {r[0] for r in con.execute("SELECT url FROM queue")}
    new: dict[str, dict[str, Any]] = {}
    fixed: Counter[str] = Counter()
    queued: Counter[str] = Counter()
    waiting = 0
    wrong: list[dict[str, Any]] = []
    for url, title, headings, text, in_search, depth in rows:
        found = issues_of(url, title, text, bool(in_search))
        if not found:
            continue
        fixed.update(fix_offline(con, url, found, headings, text))
        net = next((k for k in found if k in REREAD_ISSUES), "")
        if not net:
            continue
        e = dict(old.get(url) or {"tries": 0, "first": day})
        e["issue"] = net
        if url in queued_now:
            # read again by the next crawl already: the whole page, never a 304
            con.execute("UPDATE pages SET etag='', modified='' WHERE url=?", (url,))
            waiting += 1
        elif e.get("last") != day and _due(e, today):
            con.execute("UPDATE pages SET etag='', modified='' WHERE url=?", (url,))
            store.enqueue(con, url, int(depth or 0), PRIO, REREAD)
            e["tries"] = int(e.get("tries", 0)) + 1
            e["last"] = day
            queued[net] += 1
        new[url] = e
        if int(e.get("tries", 0)) >= MAX_TRIES:
            wrong.append(
                {
                    "url": url,
                    "issue": net,
                    "tries": int(e["tries"]),
                    "chars": len(text.strip()),
                    "cause": "pdf" if net == "pdf" else unread.cause(url),
                }
            )
    goal = {r[0] for r in rows}
    healed = sum(1 for u in old if u not in new and u in goal)
    store.set_meta(con, META, new)
    return {
        "pages": len(rows),
        "fixed": dict(fixed),
        "queued": dict(queued),
        "waiting": waiting,
        "healed": healed,
        "open": len(new),
        "wrong": wrong,
    }


def waiting(con: sqlite3.Connection) -> bool:
    """Audit re-reads wait in this site's queue: the planner visits it first."""
    urls = list((store.get_meta(con, META) or {}).keys())
    for i in range(0, len(urls), 500):
        part = urls[i : i + 500]
        marks = ",".join("?" * len(part))
        if con.execute(
            f"SELECT 1 FROM queue WHERE url IN ({marks}) LIMIT 1", part
        ).fetchone():
            return True
    return False


def realign(con: sqlite3.Connection, goals: list[Any], ver: str, sem: Any) -> bool:
    """Score the site again when it was scored for an older goal. A site
    never scored for a goal gets its first scores from its goal crawl
    (``Frontier.start``)."""
    had = store.get_meta(con, "goal_ver")
    if not goals or not had or had == ver:
        return False
    from workgraph.agents.study import siteindex_frontier as frontier

    frontier.rescore(con, goals, sem)
    return True


def _context(paths: Any, cfg: Any) -> tuple[list[Any], str, Any]:
    """(current goals, their version, stored meaning vectors or None)."""
    from workgraph.agents.study import siteindex_frontier as frontier
    from workgraph.agents.study import siteindex_goal as goalmod

    goals = frontier.for_run(paths, cfg) if cfg is not None else []
    if not goals:
        return [], "", None
    sem = None
    if getattr(cfg, "site_goal_semantic", False):
        from workgraph.agents.study import siteindex_semantic as semantic

        sem = semantic.Semantic.last(paths)  # stored vectors: no model runs
    return goals, goalmod.version(goals), sem


def run(paths: Any, cfg: Any, today: dt.date, log: Any) -> dict[str, Any]:
    """Audit every goal page of every site; returns the day's summary
    (also written to ``doctor/page_audit.json``)."""
    goals, ver, sem = _context(paths, cfg)
    hosts = store.hosts(paths)
    out: dict[str, Any] = {
        "day": today.isoformat(),
        "sites": len(hosts),
        "audited": 0,
        "failed": [],
        "realigned": [],
        "pages": 0,
        "fixed": {},
        "queued": {},
        "waiting": 0,
        "healed": 0,
        "open": 0,
        "hosts": {},
    }
    fixed: Counter[str] = Counter()
    queued: Counter[str] = Counter()
    for host in hosts:
        try:
            with store.connect(paths, host, create=False) as con:
                if realign(con, goals, ver, sem):
                    out["realigned"].append(host)
                got = audit(con, today)
        except sqlite3.Error as exc:  # an empty or foreign graph.db
            out["failed"].append(f"{host} ({type(exc).__name__}: {exc})")
            continue
        out["audited"] += 1
        out["pages"] += got["pages"]
        out["waiting"] += got["waiting"]
        out["healed"] += got["healed"]
        out["open"] += got["open"]
        fixed.update(got["fixed"])
        queued.update(got["queued"])
        if got["wrong"] or got["fixed"] or got["queued"]:
            out["hosts"][host] = {
                k: got[k] for k in ("pages", "fixed", "queued", "wrong")
            }
    out["fixed"], out["queued"] = dict(fixed), dict(queued)
    log(
        f"goal page audit: {out['pages']} goal pages on {out['audited']} of "
        f"{out['sites']} sites; fixed {sum(fixed.values())}, "
        f"{sum(queued.values())} queued to read again, {out['healed']} healed, "
        f"{len(out['realigned'])} sites scored again for the latest goal"
    )
    return out


def _counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda x: -x[1]))


def lines(got: dict[str, Any]) -> list[str]:
    """The report section for one day's ``run`` summary."""
    from workgraph.agents.study import siteindex_unread as unread

    out = ["", "## Goal pages audit (every page that fits your goal)", ""]
    sites, done = int(got.get("sites", 0)), int(got.get("audited", 0))
    pct = f"{100 * done / sites:.0f}%" if sites else "100%"
    out.append(
        f"- audited {got.get('pages', 0)} goal pages on {done} of {sites} sites ({pct})"
    )
    for f in got.get("failed") or []:
        out.append(f"  - not audited: {f}")
    out.append(
        f"- scored again for the latest goal: {len(got.get('realigned') or [])} sites"
    )
    out.append(f"- fixed now: {_counts(got.get('fixed') or {}) or 'nothing to fix'}")
    out.append(
        "- queued to be read again now (first on their site): "
        + (_counts(got.get("queued") or {}) or "none")
        + f"; already waiting a re-read: {got.get('waiting', 0)}"
    )
    out.append(f"- healed since the last audit: {got.get('healed', 0)}")
    wrong = [
        (h, w) for h, r in (got.get("hosts") or {}).items() for w in r.get("wrong", [])
    ]
    out.append(f"- still wrong after {MAX_TRIES} re-reads: {len(wrong)}")
    for k in sorted({w["issue"] for _, w in wrong}):
        out.append(f"  - {k}: {ISSUES[k]}")
    for _h, w in sorted(wrong, key=lambda x: x[1]["url"])[:SHOWN]:
        out.append(
            f"  - {w['url']} ({w['issue']}, {w['chars']} chars, "
            f"{w['tries']} tries; {unread.CAUSES[w['cause']]})"
        )
    if len(wrong) > SHOWN:
        out.append(f"  - ... and {len(wrong) - SHOWN} more (page_audit.json)")
    return out

# SPDX-License-Identifier: Apache-2.0
"""One SQLite index per bookmarked website (ADR-0077 §39).

What CodeGraph keeps for a repository (files, symbols, edges, a search index),
this keeps for a website, at ``~/.agents/study/siteindex/<host>/graph.db``:

- ``pages``: every page read (title, kind, section, headings, main text, the
  date it last changed, whether your sign-in was sent, how it was reached);
- ``nodes``: the things a page holds: a course, module, lesson, problem,
  question, cheatsheet entry, blog post, video, roadmap step, topic, company;
- ``edges``: ``contains``, ``next``, ``links``, ``prereq``, ``covers``,
  ``asked_by``, ``solves``;
- ``queue``: pages still to read (so each scheduled run continues where the
  last stopped);
- ``meta``: offerings, sign-in state, last crawl;
- ``fts``: full-text search over title, headings and text (SQLite FTS5);
- goal crawl (schema 2, added in place to older files): ``page_goal`` (each
  page's score per goal and why), ``sections`` (per URL section: listed,
  fetched, relevant, saturated), ``inventory`` (every URL seen, with its link
  text and estimated relevance, fetched or not), and on ``pages`` the best
  ``content``/``hub`` score, ``area`` (URL section), content ``hash``,
  ``etag``/``modified`` for conditional requests, revisit ``interval`` days,
  ``dormant`` (relevant to no goal now; kept, never deleted);
- goal tree (§39.4): ``quality`` (-1 not measured), ``published``,
  ``xcanon`` (the same article kept on another of your sites), ``cites``
  (other websites a relevant page links to) and ``page_vec`` (a page's
  meaning vector when semantic scoring is on).

Paid or signed-in text stays in this file on this Mac only; nothing here is
sent anywhere.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any

from workgraph import state as _state
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import lifecycle

SCHEMA = 2
KINDS = (
    "course",
    "lesson",
    "tutorial",
    "blog",
    "post",
    "interview",
    "question",
    "problem-list",
    "problem",
    "cheatsheet",
    "roadmap",
    "video",
    "docs",
    "paper",
    "page",
)
RELS = ("contains", "next", "links", "prereq", "covers", "asked_by", "solves")

_DDL = """
CREATE TABLE IF NOT EXISTS pages (
  url TEXT PRIMARY KEY, title TEXT, kind TEXT, section TEXT, headings TEXT,
  text TEXT, lastmod TEXT, fetched TEXT, status TEXT, signed INTEGER DEFAULT 0,
  depth INTEGER DEFAULT 0, via TEXT, archived INTEGER DEFAULT 0,
  bookmarked INTEGER DEFAULT 0, tier TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY, kind TEXT, title TEXT, url TEXT, parent TEXT,
  ord INTEGER DEFAULT 0, data TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS edges (
  src TEXT, dst TEXT, rel TEXT, PRIMARY KEY (src, dst, rel)
);
CREATE TABLE IF NOT EXISTS queue (
  url TEXT PRIMARY KEY, depth INTEGER, prio REAL, via TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS nodes_kind ON nodes(kind);
-- counts by status read this, not every page's text: the health check and the
-- site list scanned 3.2 GB over 756 sites and were killed (2026-12-27)
CREATE INDEX IF NOT EXISTS pages_status ON pages(status, fetched);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst, rel);
CREATE TABLE IF NOT EXISTS page_goal (
  url TEXT, goal TEXT, content REAL, hub REAL, why TEXT,
  PRIMARY KEY (url, goal)
);
CREATE TABLE IF NOT EXISTS sections (
  area TEXT PRIMARY KEY, listed INTEGER DEFAULT 0, fetched INTEGER DEFAULT 0,
  relevant INTEGER DEFAULT 0, low_streak INTEGER DEFAULT 0,
  saturated INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS inventory (
  url TEXT PRIMARY KEY, anchor TEXT DEFAULT '', area TEXT DEFAULT '',
  source TEXT DEFAULT '', est REAL DEFAULT 0, parent REAL DEFAULT 0,
  child INTEGER DEFAULT 0, nxt INTEGER DEFAULT 0, depth INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS inventory_est ON inventory(est);
CREATE TABLE IF NOT EXISTS cites (
  src TEXT, url TEXT, host TEXT, anchor TEXT DEFAULT '', PRIMARY KEY (src, url)
);
CREATE TABLE IF NOT EXISTS page_vec (
  url TEXT PRIMARY KEY, model TEXT, hash TEXT, vec TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  url UNINDEXED, title, headings, text, tokenize='porter unicode61'
);
"""


def root(paths: HubPaths) -> Path:
    from workgraph.agents.study.config import study_dir

    return study_dir(paths) / "siteindex"


_SAFE = re.compile(r"[^a-z0-9.-]+")


def folder_name(host: str) -> str:
    """The index folder name of ``host`` (``www.`` dropped, unsafe chars -)."""
    return _SAFE.sub("-", host.lower().removeprefix("www.")).strip(".-") or "site"


def folder(paths: HubPaths, host: str) -> Path:
    return root(paths) / folder_name(host)


def db_path(paths: HubPaths, host: str) -> Path:
    return folder(paths, host) / "graph.db"


def hosts(paths: HubPaths) -> list[str]:
    """Hosts that already have an index. A folder without a dot in its name
    is not a host: the study browser's profile (``browser/``) and ``logs/``
    held empty ``graph.db`` files and were counted as sites (2026-12-13)."""
    base = root(paths)
    if not base.is_dir():
        return []
    return sorted(
        p.name for p in base.iterdir() if "." in p.name and (p / "graph.db").is_file()
    )


@contextlib.contextmanager
def connect(
    paths: HubPaths, host: str, create: bool = True, timeout_s: float = 30.0
) -> Generator[sqlite3.Connection]:
    """One site's index, created when missing (``create``). ``timeout_s``:
    how long to wait for another writer (a scan with a deadline waits less
    and leaves a busy index for its next run)."""
    p = db_path(paths, host)
    if not create and not p.is_file():
        raise FileNotFoundError(f"no index for {host} (run `study site index {host}`)")
    p.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        p.parent.chmod(0o700)  # signed-in text: yours only
    con = _state.connect(p, timeout_s=timeout_s)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(_DDL)
        _migrate(con)
        if get_meta(con, "schema") is None:
            set_meta(con, "host", host)
        if get_meta(con, "schema") != SCHEMA:
            set_meta(con, "schema", SCHEMA)
        yield con
        con.commit()
    finally:
        con.close()


# columns added after schema 1: (table, column, type and default)
_ADDED = (
    ("pages", "content", "REAL DEFAULT 0"),
    ("pages", "hub", "REAL DEFAULT 0"),
    ("pages", "goal_ver", "TEXT DEFAULT ''"),
    ("pages", "area", "TEXT DEFAULT ''"),
    ("pages", "hash", "TEXT DEFAULT ''"),
    ("pages", "etag", "TEXT DEFAULT ''"),
    ("pages", "modified", "TEXT DEFAULT ''"),
    ("pages", "interval", "INTEGER DEFAULT 0"),
    ("pages", "dormant", "INTEGER DEFAULT 0"),
    ("pages", "canon", "TEXT DEFAULT ''"),
    ("pages", "quality", "REAL DEFAULT -1"),
    ("pages", "published", "TEXT DEFAULT ''"),
    ("pages", "xcanon", "TEXT DEFAULT ''"),
    ("queue", "anchor", "TEXT DEFAULT ''"),
    ("queue", "area", "TEXT DEFAULT ''"),
)
PAGE_EXTRA = tuple(c for t, c, _ in _ADDED if t == "pages")


def _migrate(con: sqlite3.Connection) -> None:
    """Add the schema-2 columns to an older index (nothing is dropped)."""
    have: dict[str, set[str]] = {}
    for table, col, decl in _ADDED:
        if table not in have:
            have[table] = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in have[table]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            have[table].add(col)


def update_page(con: sqlite3.Connection, url: str, **cols: Any) -> None:
    """Set goal-crawl columns of a page row (``PAGE_EXTRA`` only)."""
    bad = [c for c in cols if c not in PAGE_EXTRA]
    if bad:
        raise ValueError(f"not a goal column: {bad[0]}")
    if cols:
        sets = ", ".join(f"{c}=?" for c in cols)
        con.execute(f"UPDATE pages SET {sets} WHERE url=?", (*cols.values(), url))


def get_meta(con: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except ValueError:
        return default


def set_meta(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        (key, json.dumps(value, sort_keys=True)),
    )


def page(con: sqlite3.Connection, url: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = con.execute(
        "SELECT * FROM pages WHERE url=?", (url,)
    ).fetchone()
    return row


def save_page(con: sqlite3.Connection, row: dict[str, Any]) -> None:
    """Store a page read now; its status change goes through the lifecycle
    (``siteindex_lifecycle``: move ``read``, or ``read_failed``)."""
    st = str(row.get("status") or "")
    prev = con.execute("SELECT status FROM pages WHERE url=?", (row["url"],)).fetchone()
    lifecycle.check(
        row["url"],
        None if prev is None else prev[0],
        st,
        "read" if st == "ok" else "read_failed",
    )
    cols = (
        "url",
        "title",
        "kind",
        "section",
        "headings",
        "text",
        "lastmod",
        "fetched",
        "status",
        "signed",
        "depth",
        "via",
        "archived",
        "bookmarked",
        "tier",
    )
    vals = [
        row.get(c, "" if c not in ("signed", "depth", "archived", "bookmarked") else 0)
        for c in cols
    ]
    vals[cols.index("headings")] = json.dumps(row.get("headings") or [])
    old = con.execute(
        f"SELECT {','.join(PAGE_EXTRA)} FROM pages WHERE url=?", (row["url"],)
    ).fetchone()
    con.execute(
        f"INSERT OR REPLACE INTO pages({','.join(cols)}) "
        f"VALUES ({','.join('?' * len(cols))})",
        vals,
    )
    if old is not None:  # a page read again keeps its goal columns
        update_page(con, row["url"], **dict(zip(PAGE_EXTRA, tuple(old), strict=True)))
    if st == "ok":
        # read now: it waits for nothing. A page being read is in neither table
        # (``inflight.hold``), so another crawl of the site could queue it as a
        # new link meanwhile (invariant I2, cadenceworkflow.io, 2026-12-29)
        done(con, row["url"])
    con.execute("DELETE FROM fts WHERE url=?", (row["url"],))
    if row.get("status") == "ok" and row.get("text"):
        con.execute(
            "INSERT INTO fts(url, title, headings, text) VALUES (?, ?, ?, ?)",
            (
                row["url"],
                row.get("title", ""),
                " | ".join(row.get("headings") or []),
                row.get("text", ""),
            ),
        )


def mark(
    con: sqlite3.Connection,
    url: str,
    status: str,
    fetched: str,
    move: str = "read_failed",
) -> None:
    """Remember a page that could not be read (and why), keeping old text.
    ``move`` names the lifecycle move (``siteindex_lifecycle.MOVES``): one
    the table does not allow is reported and still made."""
    old = page(con, url)
    frm = None if old is None else old["status"]
    if frm is not None and lifecycle.held(str(frm), status):
        return  # a passing failure does not throw away a good copy
    lifecycle.check(url, frm, status, move)
    con.execute(
        "INSERT INTO pages(url, status, fetched) VALUES (?, ?, ?) "
        "ON CONFLICT(url) DO UPDATE SET status=excluded.status, "
        "fetched=excluded.fetched",
        (url, status, fetched),
    )
    con.execute("DELETE FROM fts WHERE url=?", (url,))


def add_node(
    con: sqlite3.Connection,
    nid: str,
    kind: str,
    title: str,
    url: str = "",
    parent: str = "",
    ord: int = 0,
    data: dict[str, Any] | None = None,
) -> None:
    con.execute(
        "INSERT OR REPLACE INTO nodes(id, kind, title, url, parent, ord, data) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (nid, kind, title[:300], url, parent, ord, json.dumps(data or {})),
    )
    if parent:
        add_edge(con, parent, nid, "contains")


def add_edge(con: sqlite3.Connection, src: str, dst: str, rel: str) -> None:
    if src and dst and src != dst:
        con.execute(
            "INSERT OR IGNORE INTO edges(src, dst, rel) VALUES (?, ?, ?)",
            (src, dst, rel),
        )


def clear_derived(con: sqlite3.Connection, url: str) -> None:
    """Drop the nodes a page made before it is extracted again."""
    ids = [r[0] for r in con.execute("SELECT id FROM nodes WHERE url=?", (url,))]
    for nid in ids:
        con.execute("DELETE FROM edges WHERE src=? OR dst=?", (nid, nid))
    con.execute("DELETE FROM nodes WHERE url=?", (url,))


def enqueue(
    con: sqlite3.Connection,
    url: str,
    depth: int,
    prio: float,
    via: str,
    anchor: str = "",
    area: str = "",
) -> None:
    con.execute(
        "INSERT INTO queue(url, depth, prio, via, anchor, area) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(url) DO UPDATE SET prio=MAX(prio, excluded.prio), "
        "depth=MIN(depth, excluded.depth), "
        "anchor=CASE WHEN anchor='' THEN excluded.anchor ELSE anchor END",
        (url, depth, prio, via, anchor, area),
    )


def pop(con: sqlite3.Connection, n: int) -> list[sqlite3.Row]:
    rows = con.execute(
        "SELECT * FROM queue ORDER BY prio DESC, depth, url LIMIT ?", (n,)
    ).fetchall()
    return list(rows)


def done(con: sqlite3.Connection, url: str) -> None:
    con.execute("DELETE FROM queue WHERE url=?", (url,))


def counts(con: sqlite3.Connection) -> dict[str, Any]:
    pages = dict(
        con.execute("SELECT status, COUNT(*) FROM pages GROUP BY status").fetchall()
    )
    kinds = dict(
        con.execute(
            "SELECT kind, COUNT(*) FROM pages WHERE status='ok' GROUP BY kind"
        ).fetchall()
    )
    nodes = dict(
        con.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind").fetchall()
    )
    edges = con.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    queued = con.execute("SELECT COUNT(*) FROM queue").fetchone()[0]
    signed = con.execute("SELECT COUNT(*) FROM pages WHERE signed=1").fetchone()[0]
    return {
        "pages": pages,
        "kinds": kinds,
        "nodes": nodes,
        "edges": edges,
        "queued": queued,
        "signed": signed,
    }

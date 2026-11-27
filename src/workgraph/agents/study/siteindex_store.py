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
- ``fts``: full-text search over title, headings and text (SQLite FTS5).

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

from workgraph.agents.context import HubPaths

SCHEMA = 1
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
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst, rel);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  url UNINDEXED, title, headings, text, tokenize='porter unicode61'
);
"""


def root(paths: HubPaths) -> Path:
    from workgraph.agents.study.config import study_dir

    return study_dir(paths) / "siteindex"


_SAFE = re.compile(r"[^a-z0-9.-]+")


def folder(paths: HubPaths, host: str) -> Path:
    name = _SAFE.sub("-", host.lower().removeprefix("www.")).strip(".-") or "site"
    return root(paths) / name


def db_path(paths: HubPaths, host: str) -> Path:
    return folder(paths, host) / "graph.db"


def hosts(paths: HubPaths) -> list[str]:
    """Hosts that already have an index."""
    base = root(paths)
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if (p / "graph.db").is_file())


@contextlib.contextmanager
def connect(
    paths: HubPaths, host: str, create: bool = True
) -> Generator[sqlite3.Connection]:
    p = db_path(paths, host)
    if not create and not p.is_file():
        raise FileNotFoundError(f"no index for {host} (run `study site index {host}`)")
    p.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        p.parent.chmod(0o700)  # signed-in text: yours only
    con = sqlite3.connect(p, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(_DDL)
        if get_meta(con, "schema") is None:
            set_meta(con, "schema", SCHEMA)
            set_meta(con, "host", host)
        yield con
        con.commit()
    finally:
        con.close()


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
    con.execute(
        f"INSERT OR REPLACE INTO pages({','.join(cols)}) "
        f"VALUES ({','.join('?' * len(cols))})",
        vals,
    )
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


def mark(con: sqlite3.Connection, url: str, status: str, fetched: str) -> None:
    """Remember a page that could not be read (and why), keeping old text."""
    old = page(con, url)
    if old is not None and old["status"] == "ok" and status in ("network", "blocked"):
        return  # a passing failure does not throw away a good copy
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
    con: sqlite3.Connection, url: str, depth: int, prio: float, via: str
) -> None:
    con.execute(
        "INSERT INTO queue(url, depth, prio, via) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(url) DO UPDATE SET prio=MAX(prio, excluded.prio), "
        "depth=MIN(depth, excluded.depth)",
        (url, depth, prio, via),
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

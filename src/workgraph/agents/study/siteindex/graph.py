# SPDX-License-Identifier: Apache-2.0
"""Pages into a graph, and the site's map (ADR-0077 §39).

``ingest`` stores one extracted page and its nodes and edges:

- the page itself (``p:<url>``, its kind), with ``links`` to the in-site
  pages it points to;
- a course's or tutorial's child pages in order (``contains`` + ``next``),
  and a lesson's next page (``next`` and ``prereq``);
- interview questions (``q:``), cheatsheet entries (``c:``), videos (``v:``);
- topics (``t:<topic>``, ``covers``) and the company it is about
  (``co:<name>``, ``asked_by``).

``finalize`` writes the site's map into ``meta``, the way Graphify reports a
repo: **offerings** (what the site has, per kind and section, with entry
pages), **core topics** (the topics most pages cover: the god nodes),
**clusters** (topics that appear together) and **courses** (with lesson
counts). ``topics.json`` beside the indexes joins topics across sites.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import store
from workgraph.agents.study.siteindex.extract import Extract
from workgraph.state import write_text_atomic

MAX_LINK_EDGES = 80
CORE_TOPICS = 25
CLUSTER_MIN = 2  # pages two topics must share to join one cluster


def pid(url: str) -> str:
    return f"p:{url}"


def _placeholder(
    con: sqlite3.Connection, url: str, kind: str, title: str, parent: str, ord_: int
) -> None:
    """A page known from a link but not read yet: never overwrites a read one."""
    con.execute(
        "INSERT OR IGNORE INTO nodes(id, kind, title, url, parent, ord, data) "
        "VALUES (?, ?, ?, ?, ?, ?, '{}')",
        (pid(url), kind, title[:300], url, parent, ord_),
    )
    if parent:
        con.execute(
            "UPDATE nodes SET parent=?, ord=? WHERE id=? AND parent=''",
            (parent, ord_, pid(url)),
        )
        store.add_edge(con, parent, pid(url), "contains")


def _clear(con: sqlite3.Connection, url: str) -> None:
    own = pid(url)
    kids = [
        r[0]
        for r in con.execute("SELECT id FROM nodes WHERE url=? AND id<>?", (url, own))
    ]
    for nid in kids:
        con.execute("DELETE FROM edges WHERE src=? OR dst=?", (nid, nid))
        con.execute("DELETE FROM nodes WHERE id=?", (nid,))
    con.execute(
        "DELETE FROM edges WHERE src=? AND rel IN ('links','covers','asked_by',"
        "'next','prereq','solves')",
        (own,),
    )


def ingest(con: sqlite3.Connection, ex: Extract, meta: dict[str, Any]) -> None:
    """Store a page read now (``meta``: fetched, lastmod, signed, depth, via,
    archived, bookmarked)."""
    row = (
        ex.as_page()
        | {k: meta.get(k, "") for k in ("fetched", "lastmod", "via")}
        | {
            k: int(meta.get(k) or 0)
            for k in ("signed", "depth", "archived", "bookmarked")
        }
    )
    row["status"] = "ok"
    store.save_page(con, row)
    _clear(con, ex.url)
    old = con.execute(
        "SELECT parent, ord FROM nodes WHERE id=?", (pid(ex.url),)
    ).fetchone()
    data = {"tier": ex.tier}
    if ex.difficulty:
        data["difficulty"] = ex.difficulty
    if ex.feed:
        data["feed"] = ex.feed
    store.add_node(
        con,
        pid(ex.url),
        ex.kind,
        ex.title or ex.url,
        ex.url,
        old["parent"] if old else "",
        old["ord"] if old else 0,
        data,
    )
    if old and old["parent"]:
        store.add_edge(con, old["parent"], pid(ex.url), "contains")
    me = pid(ex.url)
    if ex.kind in (
        "course",
        "tutorial",
        "roadmap",
        "problem-list",
        "blog",
        "interview",
    ):
        child = {
            "course": "lesson",
            "tutorial": "lesson",
            "roadmap": "lesson",
            "problem-list": "problem",
            "blog": "post",
        }.get(ex.kind, "page")
        prev = ""
        for i, (u, t) in enumerate(ex.outline):
            _placeholder(con, u, child, t, me, i + 1)
            if prev and ex.kind in ("course", "tutorial", "roadmap"):
                store.add_edge(con, pid(prev), pid(u), "next")
                store.add_edge(con, pid(prev), pid(u), "prereq")
            prev = u
    if ex.next_url and ex.next_url != ex.url:
        _placeholder(con, ex.next_url, "lesson", "", "", 0)
        store.add_edge(con, me, pid(ex.next_url), "next")
        store.add_edge(con, me, pid(ex.next_url), "prereq")
    for i, q in enumerate(ex.questions):
        store.add_node(con, f"q:{ex.url}#{i}", "question", q, ex.url, me, i + 1)
        if ex.company:
            store.add_edge(con, f"q:{ex.url}#{i}", f"co:{ex.company}", "asked_by")
    for i, (front, back) in enumerate(ex.cheats):
        store.add_node(
            con, f"c:{ex.url}#{i}", "cheat", front, ex.url, me, i + 1, {"back": back}
        )
    for v in ex.videos:
        store.add_node(con, f"v:{v}#{ex.url}", "video", ex.title or v, ex.url, me)
    for t in ex.topics:
        con.execute(
            "INSERT OR IGNORE INTO nodes(id, kind, title, url, parent, ord, data) "
            "VALUES (?, 'topic', ?, '', '', 0, '{}')",
            (f"t:{t}", t),
        )
        store.add_edge(con, me, f"t:{t}", "covers")
    if ex.company:
        con.execute(
            "INSERT OR IGNORE INTO nodes(id, kind, title, url, parent, ord, data) "
            "VALUES (?, 'company', ?, '', '', 0, '{}')",
            (f"co:{ex.company}", ex.company),
        )
        store.add_edge(con, me, f"co:{ex.company}", "asked_by")
    for u, _ in ex.links[:MAX_LINK_EDGES]:
        store.add_edge(con, me, pid(u), "links")


def offerings(con: sqlite3.Connection) -> dict[str, Any]:
    """What the site offers: per kind, how many pages and the best entry
    pages (most linked-to within the site), and per section the mix."""
    kinds: Counter[str] = Counter()
    sections: dict[str, Counter[str]] = defaultdict(Counter)
    for kind, section, n in con.execute(
        "SELECT kind, section, COUNT(*) FROM pages WHERE status='ok' "
        "GROUP BY kind, section"
    ):
        kinds[kind] += n
        sections[section or "/"][kind] += n
    inbound = dict(
        con.execute(
            "SELECT dst, COUNT(*) FROM edges WHERE rel IN ('links','contains') "
            "GROUP BY dst"
        ).fetchall()
    )
    entry: dict[str, list[dict[str, Any]]] = {}
    for kind in kinds:
        rows = con.execute(
            "SELECT url, title FROM pages WHERE status='ok' AND kind=?", (kind,)
        ).fetchall()
        rows.sort(key=lambda r: -inbound.get(pid(r["url"]), 0))
        entry[kind] = [
            {
                "url": r["url"],
                "title": r["title"],
                "inbound": inbound.get(pid(r["url"]), 0),
            }
            for r in rows[:5]
        ]
    items = dict(
        con.execute(
            "SELECT kind, COUNT(*) FROM nodes WHERE kind IN "
            "('question','cheat','video','problem','lesson','company') GROUP BY kind"
        ).fetchall()
    )
    return {
        "kinds": dict(kinds.most_common()),
        "sections": {
            s: dict(c.most_common())
            for s, c in sorted(sections.items(), key=lambda x: -sum(x[1].values()))[:30]
        },
        "entry": entry,
        "items": items,
    }


def core_topics(con: sqlite3.Connection, k: int = CORE_TOPICS) -> list[tuple[str, int]]:
    rows = con.execute(
        "SELECT n.title, COUNT(*) c FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.rel='covers' GROUP BY n.title ORDER BY c DESC, n.title LIMIT ?",
        (k,),
    ).fetchall()
    return [(r[0], r[1]) for r in rows if r[1] >= 2] or [
        (r[0], r[1]) for r in rows[:10]
    ]


def clusters(con: sqlite3.Connection, limit: int = 12) -> list[dict[str, Any]]:
    """Topics that keep appearing on the same pages (union-find)."""
    by_page: dict[str, list[str]] = defaultdict(list)
    for src, dst in con.execute("SELECT src, dst FROM edges WHERE rel='covers'"):
        by_page[src].append(dst[2:])
    pair: Counter[tuple[str, str]] = Counter()
    freq: Counter[str] = Counter()
    for ts in by_page.values():
        ts = sorted(set(ts))[:20]
        freq.update(ts)
        for i, a in enumerate(ts):
            for b in ts[i + 1 :]:
                pair[(a, b)] += 1
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    joined: set[str] = set()
    for (a, b), n in pair.items():
        if n >= CLUSTER_MIN:
            parent[find(a)] = find(b)
            joined.update((a, b))
    groups: dict[str, list[str]] = defaultdict(list)
    for t in sorted(joined):
        groups[find(t)].append(t)
    out: list[dict[str, Any]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda t: (-freq[t], t))
        out.append({"label": members[0], "topics": members[:12], "size": len(members)})
    out.sort(key=lambda g: -g["size"])
    return out[:limit]


def courses(con: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = con.execute(
        "SELECT n.id, n.title, n.url, n.kind, COUNT(e.dst) lessons FROM nodes n "
        "JOIN edges e ON e.src=n.id AND e.rel='contains' "
        "JOIN nodes c ON c.id=e.dst AND c.kind NOT IN "
        "('question','cheat','video','topic','company') "
        "WHERE n.kind IN ('course','tutorial','roadmap','problem-list','blog') "
        "GROUP BY n.id ORDER BY lessons DESC LIMIT 40"
    ).fetchall()
    return [dict(r) for r in rows if r["lessons"] >= 2]


def finalize(paths: HubPaths, con: sqlite3.Connection, host: str) -> dict[str, Any]:
    out = {
        "offerings": offerings(con),
        "core": core_topics(con),
        "clusters": clusters(con),
        "courses": courses(con),
    }
    for k, v in out.items():
        store.set_meta(con, k, v)
    _global_topics(paths, host, con)
    return out


def topics_path(paths: HubPaths) -> Path:
    return store.root(paths) / "topics.json"


def forget_topics(paths: HubPaths, hosts: list[str]) -> int:
    """Drop dropped sites from ``topics.json``; returns topics left empty."""
    from workgraph import state as _state

    p = topics_path(paths)
    data = _state.read_json(p, default={})
    if not isinstance(data, dict) or not data:
        return 0
    names = {store.folder_name(h) for h in hosts} | set(hosts)
    changed, emptied = False, 0
    for t in list(data):
        v = data[t]
        if not isinstance(v, dict) or not names & set(v):
            continue
        for h in names:
            v.pop(h, None)
        changed = True
        if not v:
            del data[t]
            emptied += 1
    if changed:
        write_text_atomic(p, json.dumps(data, sort_keys=True))
    return emptied


def _global_topics(paths: HubPaths, host: str, con: sqlite3.Connection) -> None:
    """``topic -> {host: pages}``: the same topic across all your sites."""
    p = topics_path(paths)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for t in list(data):
        if isinstance(data[t], dict):
            data[t].pop(host, None)
            if not data[t]:
                del data[t]
    for title, n in con.execute(
        "SELECT n.title, COUNT(*) FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.rel='covers' GROUP BY n.title"
    ):
        data.setdefault(title, {})[host] = n
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, sort_keys=True))

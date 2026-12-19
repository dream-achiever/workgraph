# SPDX-License-Identifier: Apache-2.0
"""roadmap.sh roadmaps read as their list of topics (ADR-0077 §39).

A roadmap page (``https://roadmap.sh/inference-engineering``) draws its topics
with JavaScript: the HTML the crawl reads has a title, one line and no link to
any topic, so the whole roadmap was stored as a thin page and none of its
topics was ever read (2026-12-13: 215 characters for Inference Engineering,
138 topics behind it). The same site serves the roadmap's drawing as public
JSON (``/<roadmap>.json``: every topic's id and label), and every topic as its
own server-rendered page (``/<roadmap>/<label-slug>@<id>``: the explanation
and its free resources). ``instead_of_shell`` turns a roadmap page read as
that shell into a page listing its topics, so the crawl queues and reads each
topic like any other link; ``requeue_shells`` reads the shells stored before
once more. GET only; robots.txt allows both addresses.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import urllib.error
import urllib.parse
from collections.abc import Callable
from typing import Any

from workgraph import report
from workgraph.agents.study.siteindex_extract import Extract, extract
from workgraph.agents.study.siteindex_refresh import VIA as REREAD

Fetch = Callable[[str], bytes]

HOST = "roadmap.sh"
# a roadmap's own page has this little text without its topics; a guide or
# an article on the site has far more
SHELL_TEXT = 1500
TOPIC_TYPES = frozenset({"topic", "subtopic"})
SHELLS_META = "roadmapsh_shell_reread"  # day the stored shells were queued again
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def roadmap_of(url: str) -> str:
    """The roadmap a page is the start page of (``inference-engineering``),
    or '' (another site, or a deeper page)."""
    p = urllib.parse.urlsplit(url)
    if p.netloc.lower().removeprefix("www.") != HOST or p.query:
        return ""
    segs = [s for s in p.path.split("/") if s]
    return segs[0] if len(segs) == 1 and _SLUG.match(segs[0]) else ""


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "topic"


def topic_url(roadmap: str, label: str, node_id: str) -> str:
    """A topic's own page; the site finds it by the id after ``@``."""
    return f"https://{HOST}/{roadmap}/{_slug(label)}@{node_id}"


def _links_a_topic(roadmap: str, links: list[tuple[str, str]]) -> bool:
    prefix = f"https://{HOST}/{roadmap}/"
    return any(u.startswith(prefix) and "@" in u for u, _ in links)


def is_shell(url: str, ex: Extract) -> bool:
    """A roadmap page read without its topics: short text, no topic link."""
    name = roadmap_of(url)
    return bool(name) and (
        len(ex.text) < SHELL_TEXT and not _links_a_topic(name, [*ex.links, *ex.outline])
    )


def _title(data: dict[str, Any], roadmap: str) -> str:
    t = data.get("title")
    if isinstance(t, dict):  # best-practice pages: {"card": ..., "page": ...}
        t = t.get("page") or t.get("card")
    return str(t or roadmap).strip()


def topics(data: dict[str, Any]) -> list[tuple[str, str]]:
    """(id, label) of every topic, top to bottom as the roadmap draws them."""
    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        return []
    seen: set[str] = set()
    out: list[tuple[float, float, str, str]] = []
    for n in nodes:
        if not isinstance(n, dict) or n.get("type") not in TOPIC_TYPES:
            continue
        nid = str(n.get("id") or "")
        d = n.get("data")
        label = (
            " ".join(str(d.get("label") or "").split()) if isinstance(d, dict) else ""
        )
        if not nid or not label or nid in seen:
            continue
        seen.add(nid)
        p = n.get("position")
        pos: dict[str, Any] = p if isinstance(p, dict) else {}
        out.append((float(pos.get("y") or 0), float(pos.get("x") or 0), nid, label))
    out.sort(key=lambda t: (t[0], t[1]))
    return [(nid, label) for _, _, nid, label in out]


def read(url: str, get: Fetch) -> Extract | None:
    """``url`` (a roadmap's start page) as its topic list, or None (not a
    roadmap, no JSON, or a roadmap without topics)."""
    name = roadmap_of(url)
    if not name:
        return None
    try:
        data = json.loads(get(f"https://{HOST}/{name}.json"))
    except Exception as exc:  # 404 (a guide, not a roadmap), bad JSON, network
        report.exception("study-sites", "read", exc, expected=report.READ_ERRORS)
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        return None
    if not isinstance(data, dict):
        return None
    found = topics(data)
    if not found:
        return None
    title = _title(data, name)
    about = str(data.get("description") or "").strip()
    items = "".join(
        f'<li><a href="{html.escape(topic_url(name, label, nid))}">'
        f"{html.escape(label)}</a></li>"
        for nid, label in found
    )
    page = (
        f"<html><head><title>{html.escape(title)}</title></head><body><main>"
        f"<h1>{html.escape(title)}</h1><p>{html.escape(about)}</p>"
        f"<h2>Topics</h2><ul>{items}</ul></main></body></html>"
    )
    return extract(url, page)


def instead_of_shell(url: str, ex: Extract, get: Fetch) -> Extract | None:
    """The topic list for a roadmap page read as the drawing's empty shell,
    or None (a real page, or no topics: the page stays as read)."""
    return read(url, get) if is_shell(url, ex) else None


def requeue_shells(con: sqlite3.Connection, day: str) -> int:
    """Once per index: roadmap start pages stored without their topics are
    read again (as a re-read, so the 30-day freshness does not skip them).
    Returns pages queued."""
    from workgraph.agents.study import siteindex_store as store

    if store.get_meta(con, SHELLS_META):
        return 0
    n = 0
    rows = con.execute(
        "SELECT url, text FROM pages WHERE status='ok' AND url LIKE ?",
        (f"%://{HOST}/%",),
    ).fetchall()
    for url, text in rows:
        if not roadmap_of(url):
            continue
        links = [
            (str(d)[2:], "")
            for (d,) in con.execute("SELECT dst FROM edges WHERE src=?", (f"p:{url}",))
        ]
        if is_shell(url, Extract(url=url, text=text or "", links=links)):
            store.enqueue(con, url, 0, 2.5, REREAD)
            n += 1
    store.set_meta(con, SHELLS_META, day)
    return n

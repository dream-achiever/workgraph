# SPDX-License-Identifier: Apache-2.0
"""Course-structure adapters for sites whose course list the page builds in script.

The generic reader (``siteindex_extract.extract``) finds a course's lessons from
its links. Some sites send the whole syllabus as data inside the page instead
(a React Server Components payload), so the generic reader sees an intro text
and no lessons: takeuforward.org's DSA sheets were read as 3.6k-character pages
with 0 problems (2026-12-14) although each page carries all ~500 of them.

An adapter turns such a page into a ``problem-list`` or ``course`` with its
lessons as the outline, in the site's order, so the site index builds the
course graph and ``siteindex_practice`` can offer the next lesson or problem.
When the page was read signed in, the adapter also reports the lessons the
site says you finished (``Extract.done``); the crawl adds them to your study
progress, so practice never offers a problem you already solved there.

Add a site: write ``parse(url, raw) -> Syllabus | None`` and list its host in
``ADAPTERS``. A parser that does not recognise the page returns None, and the
generic result stands.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_LESSONS = 1000  # one syllabus; far above the largest seen (495)


@dataclass(frozen=True)
class Lesson:
    url: str
    title: str
    section: str = ""  # the step or chapter it sits in
    difficulty: str = ""
    done: bool = False


@dataclass
class Syllabus:
    kind: str  # "problem-list" or "course"
    lessons: list[Lesson] = field(default_factory=list)


# ---- takeuforward.org -----------------------------------------------------------

_TUF_PUSH = re.compile(
    r'self\.__next_f\.push\(\[\s*1\s*,\s*"((?:[^"\\]|\\.)*)"\s*\]\)', re.S
)
_TUF_KEY = '"sheet_syllabus":'
_TUF_DONE = {"solved", "completed", "done", "attempted-solved"}


def _tuf_blob(raw: str) -> str:
    """The page's script payload as one decoded string."""
    out = []
    for chunk in _TUF_PUSH.findall(raw):
        try:
            out.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(out)


def _tuf_syllabus(blob: str) -> dict[str, Any] | None:
    at = blob.find(_TUF_KEY)
    if at < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(blob, at + len(_TUF_KEY))
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    if not all(isinstance(obj.get(k), list) for k in ("fields", "rows", "roots")):
        return None
    return obj


def _tuf_url(base: str, rec: dict[str, Any]) -> str:
    blog = rec.get("free_blog_link")
    if isinstance(blog, str) and blog.strip():
        return urllib.parse.urljoin(base, blog.strip())
    to = rec.get("redirectTo")
    if not isinstance(to, dict):
        return ""
    parts = [str(to.get(k) or "") for k in ("layoutType", "contentType", "itemSlug")]
    if not all(parts):
        return ""
    query = f"?source={to['subjectSlug']}" if to.get("subjectSlug") else ""
    return urllib.parse.urljoin(base, "/" + "/".join(parts) + query)


def parse_takeuforward(url: str, raw: str) -> Syllabus | None:
    """A takeuforward sheet page (A2Z, SDE, Blind 75, ...): its problems in order.

    The syllabus is a table: ``fields`` lists column schemas, each row starts
    with its schema number, ``children`` holds row numbers and ``roots`` the
    top-level steps. Free articles (``free_blog_link``) are public; the other
    items open the site's own item page.
    """
    if "sheet_syllabus" not in raw:
        return None
    obj = _tuf_syllabus(_tuf_blob(raw))
    if obj is None:
        return None
    schemas, rows = obj["fields"], obj["rows"]
    recs: list[dict[str, Any]] = []
    for row in rows:
        if not (isinstance(row, list) and row and isinstance(row[0], int)):
            recs.append({})
            continue
        schema = schemas[row[0]] if 0 <= row[0] < len(schemas) else []
        recs.append(dict(zip(schema, row[1:], strict=False)))
    lessons: list[Lesson] = []
    seen: set[str] = set()

    def walk(ix: Any, section: str, depth: int) -> None:
        if not isinstance(ix, int) or not 0 <= ix < len(recs) or depth > 6:
            return
        rec = recs[ix]
        label = str(rec.get("label") or "").strip()
        if rec.get("type") == "item":
            link = _tuf_url(url, rec)
            if link and label and link not in seen and len(lessons) < MAX_LESSONS:
                seen.add(link)
                status = str(rec.get("status") or "").lower()
                lessons.append(
                    Lesson(
                        link,
                        label,
                        section,
                        str(rec.get("difficulty") or "").lower(),
                        status in _TUF_DONE,
                    )
                )
            return
        here = f"{section} / {label}" if section and label else (label or section)
        for kid in rec.get("children") or []:
            walk(kid, here, depth + 1)

    for root in obj["roots"]:
        walk(root, "", 0)
    return Syllabus("problem-list", lessons) if lessons else None


# ---- registry -------------------------------------------------------------------

Parser = Callable[[str, str], "Syllabus | None"]
ADAPTERS: dict[str, Parser] = {"takeuforward.org": parse_takeuforward}


def adapter_for(host: str) -> Parser | None:
    host = host.lower().removeprefix("www.")
    for name, fn in ADAPTERS.items():
        if host == name or host.endswith("." + name):
            return fn
    return None


def apply(ex: Any, raw: str) -> bool:
    """Give ``ex`` (an ``Extract``) the site's own syllabus when an adapter
    knows the page; True when it did. Never raises: the generic read stands."""
    from workgraph.agents.study.siteindex.extract import host_of, norm_url

    fn = adapter_for(host_of(ex.url))
    if fn is None:
        return False
    try:
        syl = fn(ex.url, raw)
    except Exception:  # c) a changed page layout must never fail the read: record
        from workgraph import report

        report.exception("study-sites", f"course adapter for {host_of(ex.url)}")
        return False
    if syl is None or not syl.lessons:
        return False
    ex.kind = syl.kind
    ex.outline = [(norm_url(x.url), x.title) for x in syl.lessons]
    have = {u for u, _ in ex.links}
    ex.links = ex.links + [(u, t) for u, t in ex.outline if u not in have]
    ex.done = [norm_url(x.url) for x in syl.lessons if x.done]
    lines, last = [], None
    for x in syl.lessons:
        if x.section != last:
            lines.append(f"\n{x.section}" if x.section else "")
            last = x.section
        lines.append(f"- {x.title}" + (f" ({x.difficulty})" if x.difficulty else ""))
    ex.text = (ex.text.rstrip() + "\n\nSyllabus\n" + "\n".join(lines)).strip()
    ex.topics = []  # a listing covers what its lessons cover
    return True

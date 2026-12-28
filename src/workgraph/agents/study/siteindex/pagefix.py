# SPDX-License-Identifier: Apache-2.0
"""Fix a page's stored text offline: mojibake, HTML entities, escaped text and
better titles, then reindex it.

Split out of :mod:`workgraph.agents.study.siteindex_pageaudit` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import html
import json
import re
import sqlite3
import urllib.parse
from typing import Any

from workgraph.agents.study.core import ads
from workgraph.agents.study.siteindex import pagefaults as faults

TITLE_MAX = 120


# a UTF-16 pair left escaped (an emoji): never meant as reading text
_PAIR = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}")


# HTML entities a page reader should have decoded (double-escaped HTML)
_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|apos|nbsp|#\d{2,6}|#x[0-9a-fA-F]{2,5});")


# a UTF-8 sequence read as cp1252/latin-1: a lead char then its continuations
_CONT = "".join(
    sorted({bytes([b]).decode("cp1252", "ignore") or chr(b) for b in range(0x80, 0xC0)})
)


# only the leads real mojibake shows: C2 and C3 (latin-1 letters), E2
# (quotes, dashes), F0 (emoji). A times sign then a dash is not a letter.
_MOJI = re.compile("[\u00c2\u00c3\u00e2\u00f0][" + re.escape(_CONT) + "]{1,3}")


# what each lead decodes to when it is mojibake (lowest, highest code point)
_MOJI_RANGE = {0xC2: (0x80, 0xBF), 0xC3: (0xC0, 0xFF), 0xE2: (0x2000, 0x2BFF)}


def _from_api(url: str) -> bool:
    from workgraph.agents.study.siteindex import unread

    return unread.from_api(url)


def unentity(text: str) -> str:
    """``text`` with its HTML entities decoded (twice-escaped ones too)."""
    for _ in range(3):
        new = _ENTITY.sub(lambda m: html.unescape(m.group(0)), text)
        if new == text:
            break
        text = new
    return text.replace("\u00a0", " ")


def _byte(ch: str) -> int | None:
    """The byte a wrong-charset reader turned into ``ch`` (cp1252, else
    latin-1 for the five bytes cp1252 leaves undefined)."""
    try:
        raw = ch.encode("cp1252")
    except UnicodeEncodeError:
        return ord(ch) if ord(ch) <= 0xFF else None
    return raw[0] if len(raw) == 1 else None


def _moji_one(seq: str) -> str:
    """One mojibake sequence decoded back, or itself when it is real text."""
    raw = [_byte(ch) for ch in seq]
    if raw[0] is None:
        return seq
    need = 2 if raw[0] < 0xE0 else 3 if raw[0] < 0xF0 else 4
    if len(raw) < need or any(b is None for b in raw[:need]):
        return seq
    try:
        fixed = bytes(b for b in raw[:need] if b is not None).decode("utf-8")
    except UnicodeDecodeError:
        return seq
    lo, hi = _MOJI_RANGE.get(raw[0] or 0, (0x1F000, 0x1FAFF))
    if not lo <= ord(fixed) <= hi:
        return seq
    return fixed + seq[need:]


def unmojibake(text: str) -> str:
    """``text`` with every mojibake sequence decoded back."""
    return _MOJI.sub(lambda m: _moji_one(m.group(0)), text)


def unescape(url: str, text: str) -> str:
    """``text`` decoded: everything for a post from a site's JSON (the
    LeetCode reader's own decoder), only the emoji pairs elsewhere (a code
    sample's ``\\n`` stays as written)."""
    from workgraph.agents.study.browser.bookmarks_readers import _lc_unescape

    if _from_api(url):
        return _lc_unescape(text)
    return _PAIR.sub(lambda m: _lc_unescape(m.group(0)), text)


def _heads(headings: str) -> list[str]:
    try:
        return [str(h).strip().lstrip("# ") for h in json.loads(headings or "[]")]
    except ValueError:
        return []


_WORD = re.compile(r"[a-z0-9]+")


_SLUG_ID = re.compile(r"^(?:\d+|[0-9a-f]{8,})$")  # 12, 793635e60aac: not words


def _words(s: str) -> set[str]:
    return {w for w in _WORD.findall(s.lower()) if not _SLUG_ID.match(w)}


def better_title(url: str, headings: str, text: str) -> str:
    """The page's own name when its title is the site's: the heading the text
    starts with, else the heading that best matches the address's last part
    (``/design-a-web-crawler`` -> "Design A Web Crawler"). Empty when neither
    is clear (a nav list of every chapter names no one page)."""
    seg = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rstrip("/"))
    slug = _words(seg.rsplit("/", 1)[-1])
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    # a course index opens with its first lesson: the heading must share a
    # word with an address that has words (``/advanced-algorithms``)
    if first.startswith("# ") and (len(slug) < 2 or slug & _words(first)):
        return first.lstrip("# ").strip()[:TITLE_MAX]
    if len(slug) < 2:
        return ""
    best, score = "", 0.0
    for h in _heads(headings):
        got = len(slug & _words(h)) / len(slug)
        if got > score:
            best, score = h, got
    return best[:TITLE_MAX] if score >= 0.6 else ""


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
    con: sqlite3.Connection,
    url: str,
    found: list[str],
    headings: str,
    text: str,
    title: str = "",
    boiler: set[str] | None = None,
) -> list[str]:
    """Fix ``found``'s offline issues now; returns the ones fixed.
    ``boiler``: the site's boilerplate lines (``siteindex_pagefaults``)."""
    done = []
    if "untitled" in found:
        con.execute(
            "UPDATE pages SET title=? WHERE url=?", (_title(url, headings, text), url)
        )
        done.append("untitled")
    elif "sitetitle" in found:
        better = better_title(url, headings, text)
        if better:
            con.execute("UPDATE pages SET title=? WHERE url=?", (better, url))
            title = better
            done.append("sitetitle")
    new = text
    if "escaped" in found:
        new = unescape(url, new)
        done.append("escaped")
    for key, fix in (
        ("entities", unentity),
        ("mojibake", unmojibake),
        ("junk", faults.unjunk),
    ):
        if key in found:
            new = fix(new)
            if title and "untitled" not in found and "sitetitle" not in done:
                con.execute("UPDATE pages SET title=? WHERE url=?", (fix(title), url))
                title = fix(title)
            done.append(key)
    if "boiler" in found and boiler:
        stripped = faults.unboiler(new, boiler)
        if stripped != new:
            new = stripped
            done.append("boiler")
    if "ads" in found:
        stripped = ads.drop_lines(new)
        if stripped != new:
            new = stripped
            done.append("ads")
    if new != text:
        con.execute("UPDATE pages SET text=? WHERE url=?", (new, url))
    if done or "search" in found:
        _reindex(con, url)
        if "search" in found:
            done.append("search")
    return done


def score_again(
    con: sqlite3.Connection,
    goals: list[Any],
    ver: str,
    sem: Any,
    urls: list[str],
    strict: bool,
) -> int:
    """Score the pages whose title or text was just fixed; ``strict``
    (``goal_only``): they leave or join the index with their score. Returns
    how many. A blog list titled with a topic, then fixed to "Blog", kept 0.75
    under the current goal version, so neither invariant I3 nor the repair saw
    it (2026-12-28: 5 of 54,120 pages). A site not scored for ``ver`` is left
    to its crawl and the ``old_goal`` repair, which score every page."""
    from workgraph.agents.study.siteindex import frontier, goal_flow, store
    from workgraph.agents.study.siteindex import goal_index as gidx

    if not urls or not goals or store.get_meta(con, "goal_ver") != ver:
        return 0
    with goal_flow.track(con):
        for u in urls:
            row = frontier._row(con, u)
            frontier.save_scores(con, u, frontier._scores(con, goals, row, sem), ver)
        if strict:
            gidx.sync(con)
    return len(urls)

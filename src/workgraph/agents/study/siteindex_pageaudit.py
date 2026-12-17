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
  from its first heading or line), escaped characters (``escaped``: decoded),
  HTML entities left in the text or title (``entities``: ``&amp;gt;`` read as
  ``>``), text decoded with the wrong character set (``mojibake``: ``â€™``
  read as a right quote);
- read again by the next crawl, first on the site (``thin``: under
  ``THIN_CHARS`` characters and not read from the site's own data; ``pdf``:
  a PDF stored as the file's raw bytes; ``error``: the site's "404 / page
  not found" page stored as the page; ``wall``: only the preview before a
  paywall, sign-in or bot check). The stored ETag is cleared first,
  so the site cannot answer "not modified" and keep the bad copy. The re-read
  goes through the browser for JavaScript pages and keeps the good copy when
  it fails (``siteindex_refresh.VIA``), and the planner visits such a site
  first (``waiting``);
- a page still wrong after ``MAX_TRIES`` re-reads is listed with its likely
  cause and the fix to try, and read again every ``RETRY_DAYS``.

Nothing is removed. Coverage is reported: goal pages audited out of all goal
pages, and sites audited out of all indexed sites, naming any site whose
index could not be opened. Completeness is reported per site too: goal pages
indexed against the pages its crawl already found and expects to fit the
goal (queued with a predicted score at or over ``RELEVANT``) but has not read
yet, with the days left at the daily page cap. Full list:
``doctor/page_audit.json``.
Measured on 2026-12-13 after the first audit: 88 goal pages still held HTML
entities, 1 mojibake, 91 only a paywall or sign-in preview (Medium
member-only stories, paid newsletter posts), 1 a stored "404 Page Not Found"
page; about 50,000 links predicted to fit the goal waited unread.
Third pass (2026-12-13, all 15,496 goal pages): 41 pages held the same text
as at least two other goal pages of their site (``shared``: deeplearning.ai
lessons stored the notebook help note, neetcode lessons the "Get Pro"
upsell); 222 held a paid-post line (Substack "This post is for paid
subscribers", "Continue reading this post for free") that the 3,000
character limit of ``wall`` let through; pages titled with the site's name
(``sitetitle``: "ByteByteGo | Technical Interview Prep" on every chapter,
"Medium" on Medium posts) are named from their own heading.
Each pass found kinds no check knew, so the audit also learns faults from
each site's own pages (``siteindex_pagefaults``): the line a site cuts its
short pages at (``cut``: read again), lines on most of its pages
(``boiler``: taken out) and invisible characters (``junk``: removed); short
pages nothing explains are reported grouped by how they end.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import sqlite3
import time
import urllib.parse
from collections import Counter
from typing import Any

from workgraph import featurelog
from workgraph.agents.study import siteindex_ads as ads
from workgraph.agents.study import siteindex_pagefaults as faults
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
    "entities": "HTML entities (&amp;, &gt;, &#39;) in its text: decoded",
    "mojibake": "text decoded with the wrong character set (â€™): repaired",
    "error": "the site's error page (404, page not found) stored: read again",
    "wall": "only the preview before a paywall, sign-in or bot check: read "
    "again (signed in, through the browser)",
    "shared": "the same text as other goal pages of the site (an upsell, "
    "notice or app shell, not the page): read again",
    "sitetitle": "titled with the site's name: named from its own heading",
    "junk": "invisible characters (zero-width space, control characters): removed",
    "boiler": "lines on most pages of its site (ads, promos, menus): taken out",
    "cut": "ends where its site cuts short pages (a learned marker line): read again",
    "ads": "ad labels and marketing lines (sponsor, newsletter, discount, follow "
    "us): taken out",
}
OFFLINE = (
    "search",
    "untitled",
    "sitetitle",
    "escaped",
    "entities",
    "mojibake",
    "junk",
    "boiler",
    "ads",
)
REREAD_ISSUES = ("pdf", "error", "thin", "shared", "wall", "cut")
SHARED_MIN = 3  # goal pages of one site with the same text: not their own text
TITLE_SHARED_MIN = 3  # goal pages of one site with the same title
# causes of a page still wrong after every re-read (with siteindex_unread's)
CAUSES: dict[str, str] = {
    "paid": "a paid or members-only post: only its preview is public; sign in "
    "(`study site signin <host>`) or keep the preview",
    "broken": "the site answers this address with its error page: the link is "
    "likely broken or the page moved",
    "shared": "the site sends the same text for each of these addresses: "
    "sign in, render it (`study site render <host>`) or add a site reader",
    "cut": "the site cuts this page at a line it ends its short pages with "
    "(a paywall or sign-in box): sign in (`study site signin <host>`) or keep "
    "the preview",
}
# a UTF-16 pair left escaped (an emoji): never meant as reading text
_PAIR = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}")


# HTML entities a page reader should have decoded (double-escaped HTML)
_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|apos|nbsp|#\d{2,6}|#x[0-9a-fA-F]{2,5});")
# a page whose subject is HTML escaping shows entities on purpose
_ABOUT_ESCAPING = re.compile(
    r"\bhtml entit|\bxss\b|\bhtml[- ]escap|\bescap\w* html", re.I
)
ENTITY_MIN = 2
# a UTF-8 sequence read as cp1252/latin-1: a lead char then its continuations
_CONT = "".join(
    sorted({bytes([b]).decode("cp1252", "ignore") or chr(b) for b in range(0x80, 0xC0)})
)
# only the leads real mojibake shows: C2 and C3 (latin-1 letters), E2
# (quotes, dashes), F0 (emoji). A times sign then a dash is not a letter.
_MOJI = re.compile("[\u00c2\u00c3\u00e2\u00f0][" + re.escape(_CONT) + "]{1,3}")
# what each lead decodes to when it is mojibake (lowest, highest code point)
_MOJI_RANGE = {0xC2: (0x80, 0xBF), 0xC3: (0xC0, 0xFF), 0xE2: (0x2000, 0x2BFF)}
# the preview a site shows before a paywall, sign-in or bot check
_WALL = re.compile(
    r"member-only story|this post is for (?:paid )?subscribers"
    r"|(?:sign|log) ?in to (?:continue|keep) reading"
    r"|subscribe to (?:continue|keep) reading"
    r"|create a free account to (?:continue|read)"
    r"|upgrade to (?:pro|premium) to (?:read|unlock|view)"
    r"|just a moment\.\.\.|checking your browser before|verify you are (?:a )?human"
    r"|attention required! \| cloudflare|enable javascript and cookies to continue",
    re.I,
)
# lines only a cut paid post shows: checked at the top and the end of a page
# of any length (a Substack preview runs to 8,000 characters)
_WALL_PAID = re.compile(
    r"this (?:post|article|story) is for paid (?:subscribers|members)"
    r"|continue reading this post for free|claim my free post"
    r"|purchase a paid subscription|keep reading with a \d+-day free trial"
    r"|upgrade to paid to (?:read|continue)",
    re.I,
)
WALL_TAIL = 800  # a paid post is cut with the wall at its end
WALL_HEAD = 1500  # the wall shows near the top
WALL_CHARS = 3000  # a longer page is the whole post even with a wall line
# a site's error page stored as a page ("404. In-Memory File System" is not)
_ERROR_TITLE = re.compile(
    r"^\s*(?:40[34]|410)\b(?![.\d])|^\s*(?:page|file) not found\b|^\s*not found\b"
    r"|\b404\b[^|]*\bnot found\b",
    re.I,
)
CHROME_ERROR_CHARS = 2000  # Chrome's net-error page is about 750 characters
_CHROME_ERROR = re.compile(
    r"This (?:site can[\u2019']t be reached|page isn[\u2019']t working)"
    r"[\s\S]*\bERR_[A-Z_0-9]+\b"
)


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


def entities(text: str) -> bool:
    """HTML entities left in reading text (the page was escaped twice)."""
    if len(_ENTITY.findall(text)) < ENTITY_MIN:
        return False
    return not _ABOUT_ESCAPING.search(text)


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


def mojibake(text: str) -> bool:
    """Text holding a UTF-8 sequence decoded with the wrong character set."""
    return any(_moji_one(m.group(0)) != m.group(0) for m in _MOJI.finditer(text))


def unmojibake(text: str) -> str:
    """``text`` with every mojibake sequence decoded back."""
    return _MOJI.sub(lambda m: _moji_one(m.group(0)), text)


def walled(text: str) -> bool:
    """Only the preview before a paywall, sign-in or bot check."""
    body = text.strip()
    if _WALL_PAID.search(body[:WALL_HEAD]) or _WALL_PAID.search(body[-WALL_TAIL:]):
        return True
    return len(body) < WALL_CHARS and bool(_WALL.search(body[:WALL_HEAD]))


# a section of a page that is the site's upsell or sign-in box, not its
# lesson: "Purchase Premium to Keep Reading" / "Unlock this article ... Buy
# Premium" (hellointerview), "This lesson is free with an account ... Create
# free account" (thita.ai). Such sections were given to the fact-checkers as
# proof for 3 of 13 passages of the 2026-12-15 pack.
_UPSELL = re.compile(
    r"(?:purchase|buy|get) premium to (?:keep|continue) reading"
    r"|unlock this (?:article|lesson|post|chapter|guide)\b"
    r"|this (?:lesson|article|chapter|guide|post) is free with (?:an|a free) account"
    r"|create (?:a )?free account(?:sign in| to (?:continue|read|unlock))?\s*$"
    r"|a free account (?:opens|unlocks)\b",
    re.I | re.M,
)


def wall_line(line: str) -> bool:
    """One line that tells a page is only a preview (paywall, sign-in, bot
    check, upsell box). ``siteindex_ads`` never removes it: ``walled`` and
    ``wall_section`` read it to re-read the page or keep the box out of the
    pack's passages."""
    return bool(_WALL.search(line) or _WALL_PAID.search(line) or _UPSELL.search(line))


WALL_SECTION_CHARS = 1500  # an upsell box is short; a long section is a lesson
WALL_SECTION_HEAD = 400  # the box says what it is in its first lines


def wall_section(heading: str, text: str) -> bool:
    """One section (``kb.chunks``) that is only a paywall, sign-in or upsell
    box: its heading says so, or a short section opens with it. Page-level
    ``walled`` is unchanged: a page holding such a box can still be a lesson."""
    if _UPSELL.search(heading or "") or _WALL.search(heading or ""):
        return True
    body = (text or "").strip()
    if len(body) >= WALL_SECTION_CHARS:
        return False
    head = body[:WALL_SECTION_HEAD]
    return bool(_UPSELL.search(head) or _WALL.search(head) or _WALL_PAID.search(head))


def error_page(title: str, text: str = "") -> bool:
    """The site's error page stored as the page (from its title), or
    Chrome's own net-error page ("This site can't be reached ... ERR_TIMED_OUT")
    stored from a render (``text``; a short page only, so an article about
    the error stays)."""
    if _ERROR_TITLE.search(title or ""):
        return True
    head = (text or "").strip()
    return len(head) < CHROME_ERROR_CHARS and bool(
        _CHROME_ERROR.search(head[:CHROME_ERROR_CHARS])
    )


def unescape(url: str, text: str) -> str:
    """``text`` decoded: everything for a post from a site's JSON (the
    LeetCode reader's own decoder), only the emoji pairs elsewhere (a code
    sample's ``\\n`` stays as written)."""
    from workgraph.agents.study.bookmarks_readers import _lc_unescape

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


def site_titled(url: str, title: str, headings: str, text: str) -> bool:
    """A title shared with other goal pages (``audit`` counts them) that is
    the site's name, not the page's: none of the page's headings carry it,
    and the page names itself (``better_title``)."""
    if not urllib.parse.urlsplit(url).path.strip("/"):
        return False  # a home page is rightly named after its site
    own = re.split(r"\s+[|\u2014\u2013-]\s+", (title or "").strip())[0].lower()
    if not own or any(h.lower() == own for h in _heads(headings)):
        return False
    better = better_title(url, headings, text)
    return bool(better) and better.lower() != (title or "").strip().lower()


def issues_of(
    url: str,
    title: str,
    text: str,
    in_search: bool,
    *,
    shared: bool = False,
    sitetitle: bool = False,
    boiler: bool = False,
    cut: bool = False,
) -> list[str]:
    """What is wrong with one goal page (``ISSUES`` keys, offline ones first).
    ``shared``: its text is the same as ``SHARED_MIN`` goal pages of its site;
    ``sitetitle``: ``site_titled`` holds for it; ``boiler``: it holds its
    site's boilerplate lines; ``cut``: it ends with its site's cut marker
    (all four found by ``audit``)."""
    out: list[str] = []
    body = text.strip()
    if body and not in_search:
        out.append("search")
    if not (title or "").strip():
        out.append("untitled")
    elif sitetitle:
        out.append("sitetitle")
    if escaped(url, text):
        out.append("escaped")
    if entities(text) or entities(title or ""):
        out.append("entities")
    if mojibake(text) or mojibake(title or ""):
        out.append("mojibake")
    if faults.junk(text) or faults.junk(title or ""):
        out.append("junk")
    if boiler:
        out.append("boiler")
    if ads.has_ads(text):
        out.append("ads")
    if body.startswith("%PDF-"):
        out.append("pdf")
    elif error_page(title, body):
        out.append("error")
    elif len(body) < THIN_CHARS and not _from_api(url):
        out.append("thin")
    elif shared:
        out.append("shared")
    elif walled(body):
        out.append("wall")
    elif cut:
        out.append("cut")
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
    """Audit and fix every goal page of one index. Returns the counts, the
    pages still wrong and how complete the site's goal pages are."""
    day = today.isoformat()
    old: dict[str, dict[str, Any]] = dict(store.get_meta(con, META) or {})
    rows = goal_pages(con)
    queued_now = {r[0] for r in con.execute("SELECT url FROM queue")}
    new: dict[str, dict[str, Any]] = {}
    fixed: Counter[str] = Counter()
    queued: Counter[str] = Counter()
    waiting = 0
    wrong: list[dict[str, Any]] = []
    bodies = Counter(r[3].strip() for r in rows if len(r[3].strip()) >= THIN_CHARS)
    titles = Counter(r[1].strip().lower() for r in rows if r[1].strip())
    learned = faults.learn([r[3] for r in rows], store.get_meta(con, faults.META), day)
    store.set_meta(con, faults.META, learned.stored)
    explained: set[str] = set()
    for url, title, headings, text, in_search, depth in rows:
        found = issues_of(
            url,
            title,
            text,
            bool(in_search),
            shared=bodies.get(text.strip(), 0) >= SHARED_MIN,
            sitetitle=titles.get(title.strip().lower(), 0) >= TITLE_SHARED_MIN
            and site_titled(url, title, headings, text),
            boiler=faults.unboiler(text, learned.boiler) != text,
            cut=faults.is_cut(text, learned.cut),
        )
        if not found:
            continue
        if any(k in REREAD_ISSUES for k in found):
            explained.add(url)
        fixed.update(
            fix_offline(con, url, found, headings, text, title, learned.boiler)
        )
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
                    "cause": _cause(url, net),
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
        "unread": unread_goal(con),
        "learned": {"cut": len(learned.cut), "boiler": len(learned.boiler)},
        "learned_today": learned.new,
        "unexplained": faults.unexplained([(r[0], r[3]) for r in rows], explained),
    }


def _cause(url: str, issue: str) -> str:
    """Likely cause of a page still wrong (a ``causes()`` key)."""
    from workgraph.agents.study import siteindex_unread as unread

    known = {"pdf": "pdf", "wall": "paid", "error": "broken", "shared": "shared"}
    return {**known, "cut": "cut"}.get(issue, unread.cause(url))


def causes() -> dict[str, str]:
    """Every cause a page still wrong can be listed with."""
    from workgraph.agents.study import siteindex_unread as unread

    return {**unread.CAUSES, **CAUSES}


def unread_goal(con: sqlite3.Connection) -> int:
    """Links the crawl found and predicts fit the goal, not read yet: queued
    with a score at or over ``RELEVANT`` and not stored as a good page."""
    row = con.execute(
        "SELECT count(*) FROM queue q WHERE q.prio >= ? AND NOT EXISTS "
        "(SELECT 1 FROM pages p WHERE p.url = q.url AND p.status = 'ok')",
        (RELEVANT,),
    ).fetchone()
    return int(row[0] or 0)


def goal_count(con: sqlite3.Connection) -> int:
    """Goal pages of one index (the ``goal_pages`` rows, counted)."""
    row = con.execute(
        "SELECT count(*) FROM pages p WHERE p.status = 'ok' "
        "AND coalesce(p.xcanon, '') = '' AND EXISTS (SELECT 1 FROM page_goal g "
        "WHERE g.url = p.url AND g.content >= ?)",
        (RELEVANT,),
    ).fetchone()
    return int(row[0] or 0)


def completeness(con: sqlite3.Connection) -> float:
    """Share of the site's known goal pages that are indexed (0-100)."""
    return complete_pct(goal_count(con), unread_goal(con))


def complete_pct(indexed: int, left: int) -> float:
    """Share of a site's known goal pages that are indexed (0-100)."""
    total = indexed + left
    return 100.0 if not total else round(100.0 * indexed / total, 1)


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


def reader_all() -> int:
    """Re-reads per site with no count limit (``siteindex_reader.ALL``)."""
    from workgraph.agents.study import siteindex_reader as reader

    return reader.ALL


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


def _resumed(resume: dict[str, Any] | None, today: dt.date) -> dict[str, Any] | None:
    """Today's unfinished audit to go on with, else None."""
    if not isinstance(resume, dict) or not resume.get("partial"):
        return None
    if resume.get("day") != today.isoformat():
        return None
    return resume


@featurelog.feature("page-audit")
def run(
    paths: Any,
    cfg: Any,
    today: dt.date,
    log: Any,
    deadline: float | None = None,
    resume: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit every goal page of every site; returns the day's summary
    (also written to ``doctor/page_audit.json``).

    ``deadline`` (``time.monotonic()``): stop before the next site once it
    has passed, with ``partial`` set and the sites audited so far in
    ``done``; at least one site is audited per run, so the audit always
    moves on. ``resume``: today's partial summary; its sites are not audited
    again. Without them every site is audited in one go (``site doctor``)."""
    goals, ver, sem = _context(paths, cfg)
    hosts = store.hosts(paths)
    reread = int(getattr(cfg, "site_reread_per_day", 0) or 0) if cfg else 0
    if reread and not getattr(cfg, "site_goal_limits", True):
        reread = reader_all()  # no count limit on goal pages: all stale ones
    have = _resumed(resume, today)
    if have is not None:
        have["sites"] = len(hosts)
        return _audit_hosts(
            paths, have, hosts, goals, ver, sem, today, log, deadline, reread
        )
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
        "unread": 0,
        "per_day": int(getattr(cfg, "site_pages_per_day", 0) or 0),
        "hosts": {},
        "complete": {},
        "learned": {"cut": 0, "boiler": 0, "sites": 0},
        "learned_today": {},
        "unexplained": [],
        "done": [],
        "partial": False,
    }
    return _audit_hosts(
        paths, out, hosts, goals, ver, sem, today, log, deadline, reread
    )


def _audit_hosts(
    paths: Any,
    out: dict[str, Any],
    hosts: list[str],
    goals: list[Any],
    ver: str,
    sem: Any,
    today: dt.date,
    log: Any,
    deadline: float | None,
    reread: int = 0,
) -> dict[str, Any]:
    """Audit the sites not in ``out["done"]`` until ``deadline``. ``reread``
    > 0: also queue up to that many goal pages per site read by an older
    page reader (``siteindex_reader``)."""
    from workgraph.agents.study import siteindex_reader as reader

    fixed: Counter[str] = Counter(out.get("fixed") or {})
    queued: Counter[str] = Counter(out.get("queued") or {})
    done = out.setdefault("done", [])
    seen = set(done)
    out["partial"] = False
    ran = 0
    from workgraph.agents.study import siteindex_goal_index as gidx

    strict = bool(goals) and gidx.enabled(paths)  # goal_only: goal pages only
    for host in hosts:
        if host in seen:
            continue
        if deadline is not None and ran and time.monotonic() >= deadline:
            out["partial"] = True
            break
        ran += 1
        done.append(host)
        try:
            with store.connect(paths, host, create=False) as con:
                if realign(con, goals, ver, sem):
                    out["realigned"].append(host)
                if strict:
                    moved = gidx.sync(con)
                    if moved["hidden"] or moved["back"]:
                        idx = out.setdefault("goal_index", {"hidden": 0, "back": 0})
                        idx["hidden"] += moved["hidden"]
                        idx["back"] += moved["back"]
                got = audit(con, today)
                if reread:
                    rr = reader.queue(con, today, reread)
                    tally = out.setdefault("reader", {"queued": 0, "left": 0})
                    tally["queued"] += rr["queued"]
                    tally["left"] += rr["left"]
        except sqlite3.Error as exc:  # an empty or foreign graph.db
            out["failed"].append(f"{host} ({type(exc).__name__}: {exc})")
            continue
        out["audited"] += 1
        out["pages"] += got["pages"]
        out["waiting"] += got["waiting"]
        out["healed"] += got["healed"]
        out["open"] += got["open"]
        out["unread"] += got["unread"]
        if got["unread"]:
            out["complete"][host] = {
                "indexed": got["pages"],
                "unread": got["unread"],
                "pct": complete_pct(got["pages"], got["unread"]),
            }
        fixed.update(got["fixed"])
        queued.update(got["queued"])
        _add_learned(out, host, got)
        if got["wrong"] or got["fixed"] or got["queued"]:
            out["hosts"][host] = {
                k: got[k] for k in ("pages", "fixed", "queued", "wrong")
            }
    out["fixed"], out["queued"] = dict(fixed), dict(queued)
    if out["partial"]:
        log(
            f"goal page audit: {len(done)} of {len(hosts)} sites so far "
            f"({out['pages']} goal pages); out of time for this run, the next "
            "run goes on from the next site"
        )
        return out
    log(
        f"goal page audit: {out['pages']} goal pages on {out['audited']} of "
        f"{out['sites']} sites; fixed {sum(fixed.values())}, "
        f"{sum(queued.values())} queued to read again, {out['healed']} healed, "
        f"{len(out['realigned'])} sites scored again for the latest goal; "
        f"{complete_pct(out['pages'], out['unread'])}% of known goal pages "
        f"indexed ({out['unread']} found, not read yet)"
    )
    rr = out.get("reader") or {}
    if rr.get("queued") or rr.get("left"):
        log(
            f"page reader changed: {rr.get('queued', 0)} goal pages queued to "
            f"read again with the latest rules, {rr.get('left', 0)} wait for "
            "the next days"
        )
    return out


def _add_learned(out: dict[str, Any], host: str, got: dict[str, Any]) -> None:
    """One site's learned fault kinds added to the day's summary."""
    have = got.get("learned") or {}
    if have.get("cut") or have.get("boiler"):
        out["learned"]["sites"] += 1
    for k in ("cut", "boiler"):
        out["learned"][k] += int(have.get(k, 0))
    if got.get("learned_today"):
        out["learned_today"][host] = got["learned_today"]
    out["unexplained"] += got.get("unexplained") or []


def _counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda x: -x[1]))


def _complete_lines(got: dict[str, Any]) -> list[str]:
    """How complete each site's goal pages are (found but not read yet)."""
    pages, left = int(got.get("pages", 0)), int(got.get("unread", 0))
    sites, done = int(got.get("sites", 0)), int(got.get("audited", 0))
    full = done - len(got.get("complete") or {})
    out = [
        f"- complete: {complete_pct(pages, left)}% of known goal pages indexed; "
        f"{full} of {sites} sites have every goal page they found indexed"
    ]
    if not left:
        return out
    per_day = int(got.get("per_day", 0) or 0)
    eta = (
        f", about {-(-left // per_day)} days at {per_day} pages a day"
        if per_day
        else ""
    )
    out.append(
        f"- found and predicted to fit your goal, not read yet: {left}{eta} "
        "(the crawl reads them first by predicted fit)"
    )
    rows = sorted(
        (got.get("complete") or {}).items(), key=lambda x: (-x[1]["unread"], x[0])
    )
    for host, r in rows[: SHOWN // 2]:
        out.append(
            f"  - {host}: {r['pct']}% ({r['indexed']} indexed, {r['unread']} to read)"
        )
    if len(rows) > SHOWN // 2:
        out.append(f"  - ... and {len(rows) - SHOWN // 2} more sites (page_audit.json)")
    return out


def lines(got: dict[str, Any]) -> list[str]:
    """The report section for one day's ``run`` summary."""
    why = causes()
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
    out += _complete_lines(got)
    wrong = [
        (h, w) for h, r in (got.get("hosts") or {}).items() for w in r.get("wrong", [])
    ]
    out.append(f"- still wrong after {MAX_TRIES} re-reads: {len(wrong)}")
    for k in sorted({w["issue"] for _, w in wrong}):
        out.append(f"  - {k}: {ISSUES[k]}")
    for _h, w in sorted(wrong, key=lambda x: x[1]["url"])[:SHOWN]:
        out.append(
            f"  - {w['url']} ({w['issue']}, {w['chars']} chars, "
            f"{w['tries']} tries; {why.get(w['cause'], w['cause'])})"
        )
    if len(wrong) > SHOWN:
        out.append(f"  - ... and {len(wrong) - SHOWN} more (page_audit.json)")
    return out + faults.lines(got)

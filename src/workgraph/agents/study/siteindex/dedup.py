# SPDX-License-Identifier: Apache-2.0
"""One copy of each page in a website index (ADR-0077 §39, goal crawl).

- ``canonical``: the page's own ``<link rel="canonical">`` when it points to
  another URL of the same site: that URL is read instead;
- ``simhash``: a 64-bit fingerprint of the main text; two pages whose
  fingerprints differ in at most ``NEAR`` bits are the same text (a mirror,
  a print copy, the same post under two categories): the later one is kept
  as ``duplicate`` and points to the first (``pages.canon``), but only
  when their titles agree too: on a templated site (a course whose lesson
  text loads in the browser) every page carries the same sidebar, so the
  fingerprints match while the titles name different lessons.

URL noise (tracking parameters, fragments) is already dropped by
``siteindex_extract.norm_url``; AMP, print and other-language copies get a
zero score before they are fetched (``siteindex_score``).
"""

from __future__ import annotations

import hashlib
import html
import re
import sqlite3
import urllib.parse

from workgraph.agents.study.siteindex import store, terms
from workgraph.agents.study.siteindex.extract import host_of, norm_url

NEAR = 3  # bits
MIN_WORDS = 60  # shorter texts are not compared (a listing, a stub)
_CANON = re.compile(r"<link\b[^>]*\brel\s*=\s*[\"']?canonical[\"']?[^>]*>", re.I | re.S)
_HREF = re.compile(r"href\s*=\s*[\"']?([^\"'<>\s]+)", re.I)


def _canon(raw: str, url: str) -> tuple[str, bool]:
    """(canonical URL of a page or "" for none or itself, on the same site)."""
    m = _CANON.search(raw[:300_000])
    h = _HREF.search(m.group(0)) if m else None
    if not h:
        return "", False
    try:
        c = norm_url(urllib.parse.urljoin(url, html.unescape(h.group(1).strip())))
    except ValueError:  # a canonical urllib refuses ("https://[https://x")
        return "", False
    me = norm_url(url)
    if c == me or not c.startswith(("http://", "https://")):
        return "", False
    a, b = host_of(c), host_of(me)
    return c, a == b or a.endswith("." + b) or b.endswith("." + a)


def canonical(raw: str, url: str) -> str:
    """The same-site canonical URL of a page, or "" (none, or itself)."""
    c, same = _canon(raw, url)
    return c if same else ""


def elsewhere(raw: str, url: str) -> str:
    """The canonical URL of a page that names another site as its home, or ""."""
    c, same = _canon(raw, url)
    return "" if same else c


def simhash(text: str) -> str:
    """Hex fingerprint of ``text`` ("" when too short to compare)."""
    ws = terms.words(text[:60000])
    if len(ws) < MIN_WORDS:
        return ""
    grams = [" ".join(ws[i : i + 3]) for i in range(len(ws) - 2)]
    acc = [0] * 64
    for g in grams:
        h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            acc[bit] += 1 if h >> bit & 1 else -1
    val = sum(1 << bit for bit in range(64) if acc[bit] > 0)
    return f"{val:016x}"


def distance(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def same_title(a: str, b: str) -> bool:
    """Could two page titles name the same page? Yes when one title's words
    are all in the other ("Kafka Exercise" and "Kafka Exercise | Site"), or
    when either has no words to tell by."""
    wa, wb = set(terms.words(a or "")), set(terms.words(b or ""))
    if not wa or not wb:
        return True
    return wa <= wb or wb <= wa


def twin(con: sqlite3.Connection, url: str, h: str, title: str = "") -> str:
    """Another kept page with (nearly) the same text and a matching title
    (``same_title``), or ""."""
    if not h:
        return ""
    for row in con.execute(
        "SELECT url, hash, title FROM pages WHERE status='ok' AND hash!='' AND url!=?",
        (url,),
    ):
        if distance(h, row[1]) <= NEAR and same_title(title, row[2] or ""):
            return str(row[0])
    return ""


RULE = 2  # 2: a twin needs a matching title too (meta ``dedup_rule``)


def release(con: sqlite3.Connection) -> int:
    """Once per index after the duplicate rule changed: forget the pages it
    marked ``duplicate`` (rows with no text, only ``canon``) so the inventory
    queues them again and they are checked by today's rule. How many."""
    if (store.get_meta(con, "dedup_rule") or 1) >= RULE:
        return 0
    cur = con.execute("DELETE FROM pages WHERE status='duplicate'")
    store.set_meta(con, "dedup_rule", RULE)
    return int(cur.rowcount or 0)

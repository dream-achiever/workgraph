# SPDX-License-Identifier: Apache-2.0
"""Fault kinds the goal page audit learns from each site's own pages.

``siteindex_pageaudit`` fixes the kinds of fault it has a name for. Every
hand scan of the index found new kinds (three passes on 2026-12-13), so a
check written for one wording misses the next site's. This module finds
faults by how a page differs from the other goal pages of its own site, not
by a fixed wording, learns the site's lines once, and keeps them (meta
``page_learned``) so they hold after the pages are fixed:

- ``cut``: a line that ends at least ``CUT_MIN`` of the site's unusually
  short goal pages (under ``SHORT_SHARE`` of the site's median length), when
  the pages ending with it are under ``CUT_RATIO`` of the length of the
  site's pages without it and it speaks of access (``_ACCESS``: subscribe,
  sign in, member, premium, paid, unlock ...), is where the site cuts a page
  (a paywall, sign-in or "premium content" box in a wording no rule knows).
  A footer or date on every page fails the length test; a related-post title
  ending short pages fails the access test and is reported instead. Every
  page ending with it, of any length, is read again. Measured on
  2026-12-13: algomaster.io premium lessons end with "This content is for
  premium members only.Subscribe Now" (33 pages; its long previews end with
  it too).
- ``boiler``: a line on at least ``BOILER_SHARE`` of the site's goal pages
  (an ad, course promo, newsletter box or menu) is taken out of each page's
  text, offline, when the page keeps at least half its text. Measured on a
  copy of the index: 986 lines on 143 sites, taken out of 8,819 goal pages
  ("AlgoMonster Discount (50% OFF)" on javarevisited, "Partner - Moderne"
  on baeldung, "Join Medium for free" on Medium blogs).
- ``junk``: invisible characters (zero-width space, byte order mark, control
  characters) are removed, offline. Measured: 625 goal pages.

The first run on that copy learned 7 cut markers (6 real paywalls: Substack
"Already a paid subscriber? Sign in", ByteByteGo "Or purchase a paid
subscription.", algomaster's two) and queued 124 pages; the next day it
changed nothing.

Short pages none of the kinds explain are reported grouped by their last
line (``unexplained``), so a new kind shows up in the daily report without a
hand scan. Nothing here runs a model.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

META = "page_learned"  # {"cut": {line: day}, "boiler": {line: day}}
SITE_MIN = 8  # goal pages a site needs before its own lines are learned
MEDIAN_MIN = 2000  # a site of short pages has no "unusually short" page
SHORT_SHARE = 0.25  # under this share of the site's median length: short
CUT_MIN = 3  # short pages that must end with the same line
CUT_RATIO = 0.5  # pages ending with a cut line: under half the others' length
CUT_WORDS = 4  # a cut line says something ("23 November 2023" does not)
TAIL_LINES = 2  # last lines of a page a cut marker is looked for in
BOILER_SHARE = 0.3  # share of the site's goal pages a boilerplate line is on
BOILER_MIN = 5  # and at least this many pages
LINE_MIN, LINE_MAX = 15, 300  # characters of a line that can be learned
BOILER_LINE_MIN = 30  # a shorter repeated line ("Read more") is left alone
KEEP_SHARE = 0.5  # a page keeps this share of its text after the strip
SHOWN = 8  # unexplained groups shown in the report

# zero-width space/non-joiner, word joiner, byte order mark, soft hyphen and
# control characters; the zero-width joiner stays (it builds emoji)
_JUNK = re.compile("[\u200b\u200c\u2060\ufeff\xad\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class Learned:
    """One site's learned lines and what was learned today."""

    cut: set[str] = field(default_factory=set)
    boiler: set[str] = field(default_factory=set)
    new: dict[str, list[str]] = field(default_factory=dict)
    stored: dict[str, dict[str, str]] = field(default_factory=dict)


def norm(line: str) -> str:
    return " ".join(line.split())


def junk(text: str) -> bool:
    return bool(_JUNK.search(text or ""))


def unjunk(text: str) -> str:
    """``text`` without invisible characters (a form feed becomes a line)."""
    return _JUNK.sub("", (text or "").replace("\x0c", "\n"))


def prose(text: str) -> Iterator[str]:
    """Normalised lines outside code blocks."""
    code = False
    for raw in text.split("\n"):
        if _FENCE.match(raw):
            code = not code
            continue
        if not code and raw.strip():
            yield norm(raw)


def _learnable(line: str, least: int = LINE_MIN) -> bool:
    return least <= len(line) <= LINE_MAX and not line.startswith(("#", "|"))


_ALPHA = re.compile(r"[^\W\d_]{2,}")
# words a paywall, sign-in or upsell box uses, in any order or wording
_ACCESS = re.compile(
    r"\b(?:subscri\w*|sign(?:ed)?[ -]?(?:in|up)|log[ -]?in|members?(?:hip)?\b"
    r"|premium|paid|unlock\w*|upgrade\w*|purchase\w*|free trial|full access"
    r"|(?:continue|keep) reading|register\w*|paywall)",
    re.I,
)


def tail(text: str) -> list[str]:
    return list(prose(text))[-TAIL_LINES:]


def is_cut(text: str, cut: Iterable[str]) -> bool:
    """The page ends with a line where its site cuts pages."""
    marks = set(cut)
    return bool(marks) and any(ln in marks for ln in tail(text))


def unboiler(text: str, boiler: set[str]) -> str:
    """``text`` without the site's boilerplate lines (code blocks kept); the
    text itself when the strip would take half of it."""
    if not boiler:
        return text
    out, code = [], False
    for raw in text.split("\n"):  # splitlines() also splits on U+2028
        if _FENCE.match(raw):
            code = not code
        if code or norm(raw) not in boiler:
            out.append(raw)
    if len(out) == text.count("\n") + 1:
        return text  # nothing taken out: the text stays byte for byte
    new = "\n".join(out)
    if len(new.strip()) < KEEP_SHARE * len(text.strip()):
        return text
    return new


def _short(texts: list[str]) -> tuple[float, set[int]]:
    """(site median length, indexes of its unusually short pages)."""
    if len(texts) < SITE_MIN:
        return 0.0, set()
    lens = [len(t.strip()) for t in texts]
    med = float(statistics.median(lens))
    if med < MEDIAN_MIN:
        return med, set()
    return med, {i for i, n in enumerate(lens) if n < SHORT_SHARE * med}


def _cuttable(line: str) -> bool:
    return (
        _learnable(line)
        and len(_ALPHA.findall(line)) >= CUT_WORDS
        and bool(_ACCESS.search(line))
    )


def _cuts(line: str, texts: list[str]) -> bool:
    """Pages ending with ``line`` are much shorter than the pages without it."""
    ending, without = [], []
    for t in texts:
        if line in tail(t):
            ending.append(len(t.strip()))
        elif line not in set(prose(t)):
            without.append(len(t.strip()))
    if len(without) < CUT_MIN:
        return False
    return statistics.median(ending) < CUT_RATIO * statistics.median(without)


def learn(texts: list[str], had: dict[str, Any], day: str) -> Learned:
    """Learn one site's cut markers and boilerplate lines from its goal page
    texts; ``had`` is the stored ``META`` (kept: a fixed page no longer
    shows the line it was fixed for)."""
    cut = dict((had or {}).get("cut") or {})
    boiler = dict((had or {}).get("boiler") or {})
    got = Learned(new={"cut": [], "boiler": []})
    _med, short = _short(texts)
    ends: Counter[str] = Counter()
    for i in short:
        ends.update({ln for ln in tail(texts[i]) if _cuttable(ln)})
    for ln, n in ends.items():
        if n >= CUT_MIN and ln not in cut and _cuts(ln, texts):
            cut[ln] = day
            got.new["cut"].append(ln)
    if len(texts) >= SITE_MIN:
        seen: Counter[str] = Counter()
        for t in texts:
            seen.update({ln for ln in prose(t) if _learnable(ln, BOILER_LINE_MIN)})
        least = max(BOILER_MIN, BOILER_SHARE * len(texts))
        for ln, n in seen.items():
            if n >= least and ln not in boiler and ln not in cut:
                boiler[ln] = day
                got.new["boiler"].append(ln)
    boiler = {k: v for k, v in boiler.items() if k not in cut}
    got.cut, got.boiler = set(cut), set(boiler)
    got.new = {k: v for k, v in got.new.items() if v}
    got.stored = {"cut": cut, "boiler": boiler}
    return got


def unexplained(
    rows: list[tuple[str, str]], explained: set[str]
) -> list[dict[str, Any]]:
    """Unusually short goal pages no fault kind explains: (url, text) rows of
    one site; one entry per page with its length and last line."""
    med, short = _short([t for _u, t in rows])
    out = []
    for i in sorted(short):
        url, text = rows[i]
        if url in explained:
            continue
        last = tail(text)
        out.append(
            {
                "url": url,
                "chars": len(text.strip()),
                "median": int(med),
                "last": (last[-1] if last else "")[:120],
            }
        )
    return out


def lines(got: dict[str, Any]) -> list[str]:
    """Report lines: kinds learned today and short pages left unexplained."""
    learned = got.get("learned") or {}
    out = [
        f"- learned from each site's own pages: {learned.get('cut', 0)} cut "
        f"markers, {learned.get('boiler', 0)} boilerplate lines on "
        f"{learned.get('sites', 0)} sites"
    ]
    for host, kinds in sorted((got.get("learned_today") or {}).items()):
        for ln in (kinds.get("cut") or [])[:3]:
            out.append(f'  - new cut marker on {host}: "{ln[:100]}" (read again)')
        n = len(kinds.get("boiler") or [])
        if n:
            out.append(f"  - {host}: {n} new boilerplate lines (taken out)")
    left = got.get("unexplained") or []
    out.append(
        f"- short goal pages no fault kind explains yet: {len(left)} "
        "(likely a new kind; grouped by how they end)"
    )
    groups: Counter[tuple[str, str]] = Counter()
    for u in left:
        host = str(u.get("url", "")).split("/")[2:3] or [""]
        groups[(host[0], str(u.get("last", "")))] += 1
    for (host, last), n in groups.most_common(SHOWN):
        out.append(f'  - {host}: {n} pages ending "{last[:80]}"')
    return out

# SPDX-License-Identifier: Apache-2.0
"""How deeply a page covers one topic: about it, a section on it, or a mention (§39.5).

The coverage grid used to count a page for a topic whenever the topic's words
were in the title or in *any* heading. A list of forty interview questions
("5. Design WhatsApp Read Receipts", "10. Design Splitwise") then "covered"
every problem it named, and a blog's archive page ("High Scalability (Page 2)")
covered every post title it listed, so the grid said a case study was there
when only its name was. ``depth`` tells them apart:

- ``focus``: the topic is in the page's title or first heading: the page is
  about it;
- ``section``: the topic is a heading of a page that teaches several things
  (an article, a course chapter): it is taught there;
- ``mention``: the topic is one item of a *collection*: a listing page, a
  site's home page, page 2+ / a date archive of a blog, or a page whose
  title reads like a list ("... Interview Questions", "Top 10 ...", "Best
  ... Courses") and whose
  headings are peers (numbered "1.", "Prompt 2:", or most starting with the
  same word, "Design a Parking Lot", "Design a Rate Limiter"). It names the
  topic, it does not teach it. Numbered sections of a one-subject article
  ("1. DNS lookup", "2. TCP handshake") stay a ``section``.

``solves`` says a page works a design problem out: it has at least
``SOLVES_MIN`` solution-shaped headings (requirements, API, data model,
high-level design, class diagram, deep dive, trade-offs...). The grid counts
a worked solution that is about its topic as something to *read* as well as
to practise.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

from workgraph.agents.study import siteindex_senses as senses
from workgraph.agents.study import siteindex_terms as terms

FOCUS, SECTION, MENTION = "focus", "section", "mention"
COUNTS = (FOCUS, SECTION)  # depths the grid counts toward a target
COLLECTION_MIN = 5  # numbered peer headings that make a page a collection
COLLECTION_SHARE = 0.25  # ... and at least this share of all its headings
SOLVES_MIN = 2
# kinds that are lists of other pages; a course or roadmap ToC still teaches.
# "blog" is also given to a post with a short path (go.dev/blog/jsonv2), so
# it is a list only at the blog's own root (/blog, /engineering/).
LIST_KINDS = frozenset({"problem-list"})
BLOG_ROOTS = frozenset(
    {
        "blog",
        "blogs",
        "posts",
        "post",
        "articles",
        "article",
        "news",
        "engineering",
        "newsletter",
        "stories",
    }
)

_ITEM = re.compile(
    r"^\s*(?:#?\d{1,3}\s*[.):\-]|(?:prompt|question|q|problem|module|chapter|"
    r"part|day|week|step|lesson|round|example)\s*#?\d{1,3}\b)",
    re.I,
)
_LIST_TITLE = re.compile(
    r"\b(?:questions|problems|exercises|top \d+|\d+ (?:best|top|must|common|"
    r"popular)|best \w+(?: \w+)? (?:courses|books|resources|blogs|tools)|"
    r"list of|interview experiences?|roundup|round-up)\b",
    re.I,
)
_PAGED = re.compile(r"(?:/page/\d+|[?&](?:page|p)=\d+)", re.I)
_DATE_ARCHIVE = re.compile(r"/(?:19|20)\d\d(?:/[01]?\d)?/?$")
_SOLUTION = tuple(
    tuple(terms.words(p))
    for p in (
        "functional requirements",
        "requirements",
        "api design",
        "api endpoints",
        "data model",
        "database schema",
        "schema design",
        "high level design",
        "low level design",
        "class diagram",
        "deep dive",
        "trade offs",
        "capacity estimation",
        "back of the envelope",
        "bottlenecks",
        "core entities",
        "design patterns used",
    )
)


def is_collection(url: str, kind: str, headings: list[str], title: str = "") -> bool:
    """A page that lists other things rather than teaching one."""
    if (kind or "") in LIST_KINDS:
        return True
    path = urllib.parse.urlsplit(url).path
    if _PAGED.search(url) or _DATE_ARCHIVE.search(path):
        return True
    parts = [p for p in path.split("/") if p]
    if not parts:  # a home page lists the site; it teaches no one topic
        return True
    if kind == "blog" and parts[-1].lower() in BLOG_ROOTS:
        return True
    if not _LIST_TITLE.search(title or (headings[0] if headings else "")):
        return False  # numbered sections of one subject teach it
    least = max(COLLECTION_MIN, COLLECTION_SHARE * len(headings))
    if sum(1 for h in headings if _ITEM.match(str(h))) >= least:
        return True  # "1. Design X", "Prompt 2: ...", "Module 3: ..."
    # unnumbered peers: "Design a Parking Lot", "Design a Rate Limiter", ...
    first: dict[str, int] = {}
    for h in headings[1:]:
        w = _ITEM.sub("", str(h)).strip().split(" ", 1)[0].lower()
        if len(w) >= 3 and w.isalpha():
            first[w] = first.get(w, 0) + 1
    return max(first.values(), default=0) >= least


def depth(
    stems: tuple[str, ...],
    url: str,
    title: str,
    headings: list[str],
    kind: str = "",
    topic: dict[str, Any] | None = None,
) -> str:
    """``focus``, ``section``, ``mention`` or "" (topic not in title/headings).
    ``topic`` (a goal topic) drops a heading that reads as the word's other
    meaning (``siteindex_senses``)."""

    def hit(x: object) -> bool:
        bag = set(terms.words(str(x)))
        return bool(terms.match(stems, bag)) and (
            topic is None or senses.fits(topic, bag)
        )

    if any(hit(x) for x in [title, *headings[:1]] if x):
        return FOCUS
    if not any(hit(h) for h in headings[1:]):
        return ""
    return MENTION if is_collection(url, kind, headings, title) else SECTION


def solves(headings: list[str]) -> bool:
    """The page works a design problem out (solution-shaped headings)."""
    found = set()
    for h in headings:
        bag = set(terms.words(str(h)))
        for i, p in enumerate(_SOLUTION):
            if p and terms.match(p, bag) == 1.0:
                found.add(i)
    # "requirements" alone and "functional requirements" are one signal
    return len(found - {0} if 1 in found else found) >= SOLVES_MIN

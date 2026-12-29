# SPDX-License-Identifier: Apache-2.0
"""How relevant a link or a page is to the person's goals (ADR-0077 §39).

Two scores, both 0..1, with the reasons kept:

- ``content``: is this page itself useful for the goal?
- ``hub``: does it lead to useful pages (a course's table of contents, a
  roadmap, a topic's tag page, a problem list)?

``link`` scores a URL *before* it is fetched, from its link text, its URL
words, the page it was found on and its place in a series; ``page`` scores
it again from the real title, headings and text. Fixed rules only (no model,
no network), so the same page always gets the same score.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from typing import Any

from workgraph.agents.study.core import promo
from workgraph.agents.study.siteindex import notlesson, offtrack, senses, terms
from workgraph.agents.study.siteindex import quality as qual
from workgraph.agents.study.siteindex.extract import (
    _DASHES,
    _KIND_URL,
    LISTING,
    host_of,
    own_title,
)
from workgraph.agents.study.siteindex.goal import Goal

RELEVANT = 0.5  # a page at or above this is relevant to the goal
QUEUE_MIN = 0.3  # a link at or above this (content or hub) is fetched
BORDER = (0.35, 0.6)  # pages a local model may move (siteindex_score_model)

_NEG = re.compile(
    r"/(?:log-?in|sign-?in|sign-?up|register|account|profile|settings|cart|"
    r"checkout|pricing|plans|privacy|terms|legal|cookies?|contact|about(?:-us)?|"
    r"careers?|jobs|press|search|feedback|subscribe|unsubscribe|donate|"
    r"advertise|sponsors?|affiliates?|newsletter-signup)(?:/|$)",
    re.I,
)
_TAXONOMY = re.compile(
    r"/(?:tags?|topics?|categor(?:y|ies)|labels?|series)/[^/]+/?$", re.I
)
# lists the pattern above misses: a category inside a category
# (/category/java/java-list) and Medium's and Stack Exchange's /tagged/x. All
# 269 such pages on 39 sites were lists of posts (2026-12-27). "topics" and
# "series" stay out: blog.dropbox.com keeps its articles under /topics/x/.
_TAXONOMY_DEEP = re.compile(
    r"/tagged/[^/]+/?$|/(?:tags?|categor(?:y|ies))/(?:[^/]+/)+[^/]+/?$", re.I
)
_DATE_ARCHIVE = re.compile(r"/(?:19|20)\d\d(?:/[01]?\d)?/?$")
# headings that start a list of *other* posts: a blog section page
# ("Infrastructure - Dropbox": Infrastructure, Featured, then other posts'
# titles) or an article's sidebar (crio.do: "Latest posts", "Featured posts"
# under an employment-bond essay, whose LLM and RAG post titles made it an
# ai-engineer page). Headings from the first one on are not the page's own.
_SECTION_HEAD = re.compile(
    r"^(?:featured(?: posts| articles| stories)?|all (?:posts|articles|stories)|"
    r"(?:latest|recent|popular|newest) (?:blog )?(?:posts|articles|stories|news)|"
    # the cards under an article ("Continue Reading": three other posts whose
    # titles made a React page look like one on LLMs). "Next steps", "Further
    # reading", "See also" and "Comments" stay: they are often its own
    r"(?:continue|keep) reading|read next|"
    r"(?:related|similar|more|recommended) (?:posts?|articles?|stories|blogs?|reads?|"
    r"reading|guides|content|resources)|more like this|recommended from medium|"
    r"you (?:may|might) also like)\W*$",
    re.I,
)
_PAGE_N = re.compile(r"(?:/page/|[?&](?:page|p)=)(\d+)", re.I)
_VARIANT = re.compile(r"/(?:amp|print|embed|feed|rss|atom)/?$", re.I)
_LOCALE = re.compile(
    r"^/(?:fr|de|es|it|pt|ja|ko|zh|ru|nl|pl|tr|ar|hi|id|vi|uk|sv|cs|he|"
    r"zh-cn|zh-tw|pt-br|es-es|es-419|fr-fr|de-de|ja-jp|ko-kr)(?:/|$)",
    re.I,
)
# A listing of other posts read as an article (random audit, 2026-12-13):
# "Engineering | Heroku" (/blog/category/engineering/), "Discord Blog",
# "60 posts tagged with engineering | Weaviate", "Robinhood Engineering
# Blog" (an aggregator's feed page) scored 0.5-0.9 from the topic words of
# the posts they list. Such a page is a hub, never an article.
LISTING_CAP = 0.3
_LISTING_TITLE = re.compile(
    r"^\d+\s+(?:posts|articles|stories)\b|"
    r"\b(?:posts|articles|stories)\s+(?:tagged|filed under)\b|"
    r"^(?:latest|recent|all|newest|popular)\s+(?:posts|articles|stories)\b|"
    r"\barchives?$|"
    r"^(?:engineering|tech|technology|developers?)(?:\s+blog)?$",
    re.I,
)
_BLOG_NAME = re.compile(r"\bblog$", re.I)  # "Discord Blog", "X Engineering Blog"
_DATED_POST = re.compile(r"/(?:19|20)\d\d/[01]?\d/.+")
_ARTICLE_START = re.compile(r"^(?:how|why|what|when|where|i|we|my|our)\b", re.I)


_JOIN = f" |-:{_DASHES}"  # between the parts of a title
# "Redis weekly update #7 - Full of keys": a numbered issue with its own subject
_ISSUE = re.compile(r"^(\w[\w .-]*?)\s+weekly\s+update\s*#?\d+$", re.I)


def page_title(title: str, url: str = "") -> str:
    """``own_title``, also when the site writes its name first: "ByteByteGo |
    How Does CDN Work?" on bytebytego.com. All 270 guides there were scored
    as pages called "ByteByteGo" (2026-12-28).
    Kept out of ``extract``: an edit there makes ``reader`` read every goal
    page again."""
    head = own_title(title)
    if m := _ISSUE.match(head):  # what this issue is about, not its number
        about = own_title((title or "").strip()[len(head) :].lstrip(_JOIN))
        if about and not about.startswith("<"):
            return f"{m.group(1)}: {about}"
    host = host_of(url)
    if not head or not host:
        return head
    name = re.sub(r"[^a-z0-9]", "", head.lower())
    labels = host.split(".")
    if name not in (re.sub(r"[^a-z0-9]", "", x) for x in (host, *labels[-2:-1])):
        return head
    rest = (title or "").strip()[len(head) :]
    return own_title(rest.lstrip(_JOIN)) or head


def listing_page(url: str, title: str) -> str:
    """Why ``url`` is a list of other posts, or "" (an article)."""
    path = urllib.parse.urlsplit(url).path
    if _TAXONOMY.search(path) or _TAXONOMY_DEEP.search(path):
        return "topic or tag page"
    if _page_no(url) > 1:
        return "listing page"
    if _DATE_ARCHIVE.search(path):
        return "date archive"
    t = (title or "").strip()
    if _LISTING_TITLE.search(t):
        return "list of posts"
    if (
        _BLOG_NAME.search(t)
        and len(t.split()) <= 4
        and not _ARTICLE_START.search(t)
        # a dated address is a post on a blog that titles every post with
        # its own name (blog.cleancoder.com/uncle-bob/2012/05/15/NODB.html)
        and not _DATED_POST.search(path)
    ):
        return "blog home page"
    return ""


_HUB_URL = re.compile(
    r"/(?:courses?|learn|tracks?|paths?|tutorials?|guides?|roadmaps?|"
    r"problems?|problemset|problem-list|practice|cheat-?sheets?|"
    r"interview-questions|handbook|docs|book|chapters?|blog|articles|"
    r"topics?|series|index|toc|contents|curriculum|syllabus)/?$",
    re.I,
)


@dataclass
class Score:
    content: float = 0.0
    hub: float = 0.0
    why: list[str] = field(default_factory=list)
    goal: str = ""

    @property
    def best(self) -> float:
        return max(self.content, self.hub)

    def as_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "content": round(self.content, 3),
            "hub": round(self.hub, 3),
            "why": self.why,
        }


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def field_score(
    goal: Goal,
    text: str,
    page: AbstractSet[str] | None = None,
    alone: AbstractSet[str] = frozenset(),
) -> tuple[float, list[str]]:
    """Weighted share of the goal's topics found in ``text`` (saturates at 1).

    ``page``: stems of the whole page, to judge which meaning a topic word
    has (``siteindex_senses``). A title "Parking lot" alone reads as the LLD
    problem; the body (Rust, mutex, lock) says it is a lock library.
    ``alone``: vague topics nothing else on the page backs (``_alone``); each
    counts for ``ALONE`` of its weight."""
    bag = terms.bag(text)
    if not bag:
        return 0.0, []
    if goal.exclude and bag & set(goal.exclude):
        return 0.0, ["excluded word"]
    total, hits = 0.0, []
    for t in goal.topics:
        m = terms.match(tuple(t["stems"]), bag)
        # the field itself (a title saying "Calendar") and the whole page
        # (a body full of Rust and mutex) must both read the track's meaning
        if m and senses.fits(t, bag) and (page is None or senses.fits(t, page | bag)):
            total += m * float(t["w"]) * (ALONE if t["label"] in alone else 1.0)
            hits.append(str(t["label"]))
    return _clip(total), hits


# clear topics of other tracks that back a vague word. Read on 2026-12-28: about
# half of the 569 pages that three bring back fit the goal, fewer of the 581
# more that two would.
OTHERS = 3
Clear = Sequence[dict[str, Any]]


def _clear(goals: list[Goal]) -> Clear:
    """Every topic of every track that is enough alone, each once."""
    vague = {tuple(t["stems"]) for g in goals for t in g.topics if t.get("vague")}
    out = {tuple(t["stems"]): t for g in goals for t in g.topics}
    return [t for st, t in out.items() if st not in vague]


ALONE = 0.3  # what a vague word is worth with nothing to back it
OPENING = 1500  # characters of text that say what a page is about
SURE = 0.5  # stored meaning (0..1) at or above this backs a vague word


_THREAD = re.compile(r"/t/[^/]+/\d+/?$")  # a forum thread's address


def single(topic: dict[str, Any]) -> bool:
    return len(topic["stems"]) == 1


# words that say nothing beside a vague one: "data integration" is no second
# sign for "integration", "graph algorithms" is one for "algorithms"
_EMPTY = frozenset({"data", "system", "computer", "cloud"})


def _adds(topic: dict[str, Any], own: AbstractSet[str]) -> bool:
    """The topic says more than the vague words ``own``."""
    rest = {str(s) for s in topic["stems"]} - own
    return bool(rest) and (own.isdisjoint(topic["stems"]) or not rest <= _EMPTY)


_IN_COURSE = re.compile(r"/(?:courses?|course-play)/[^/]+/", re.I)


def _one_word_is_enough(url: str, kind: str, sure: float) -> bool:
    """A practice problem and a lesson inside a course name their subject in
    one word: "/courses/system-design/caching" is "Caching". Not when the
    stored meaning disagrees ("Transport Processes", chemical engineering)."""
    if 0 < sure < SURE:
        return False
    return kind == "problem" or (
        kind in ("lesson", "course")
        and bool(_IN_COURSE.search(urllib.parse.urlsplit(url).path))
    )


def _alone(
    goal: Goal,
    title: str,
    head: str,
    body: str,
    whole: AbstractSet[str],
    sure: float,
    thread: bool = False,
    every: Clear = (),
    place: str = "",
) -> frozenset[str]:
    """Vague topics (``senses.VAGUE``) that no other topic of the track backs
    in the title, headings or opening text, nor the page's stored meaning, nor
    ``OTHERS`` clear topics of the other tracks (``every``: "Monitoring and
    Alerting" that opens with sharding and load balancing), nor its ``place``: a
    clear topic in its folders or the site part of its title
    ("/system-design-advanced/", "| Operating Systems |"). In a forum
    ``thread`` (one person's question) every single word is vague."""
    if sure >= SURE:
        return frozenset()
    seen = terms.bag(title) | terms.bag(head)
    weak = [
        t
        for t in goal.topics
        if (t.get("vague") or (thread and single(t)))
        and terms.match(tuple(t["stems"]), seen)
    ]
    if not weak:  # most pages: the opening text is not split for nothing
        return frozenset()
    front = terms.bag(f"{title} {head} {body[:OPENING]}")
    own = {str(s) for t in weak for s in t["stems"]}
    if (
        len(
            {str(t["label"]) for t in weak}
            | {
                str(t["label"])
                for t in goal.topics
                if _adds(t, own)
                and terms.match(tuple(t["stems"]), front)
                and senses.fits(t, whole)
            }
        )
        > 1
    ):
        return frozenset()
    if not thread:
        around = terms.bag(place)
        full = [
            t
            for t in every
            if _adds(t, own)
            and terms.match(tuple(t["stems"]), front | around) == 1.0
            and senses.fits(t, whole)
        ]
        if sum(1 for t in full if terms.match(tuple(t["stems"]), front) == 1.0) >= (
            OTHERS
        ) or any(terms.match(tuple(t["stems"]), around) == 1.0 for t in full):
            return frozenset()
    return frozenset(str(t["label"]) for t in weak)


# a long post that keeps coming back to its title's vague word and speaks of
# other subjects of the goal is about that word: "Reflections on software
# performance", "How we rolled out one of the largest Python 3 migrations".
# On 249 judged pages the vague word alone marked 47 good and 202 not; these
# signs keep mostly the good ones (2026-12-28).
ESSAY_WORDS = 700
ESSAY_TIMES = 5  # the word in the text
ESSAY_TOPICS = 5  # clear topics of any track in the text
# When the word comes back often, a post needs fewer subjects and a tutorial or
# lesson counts too ("A decade of major cache incidents", "Hash Join Algorithm").
# Read on the whole index: tutorials that name two to four subjects were mostly
# about people ("ownership economy") or data science (2026-12-29).
OFTEN = 8
OFTEN_TOPICS = {"post": 3, "blog": 3, "tutorial": 5, "lesson": 5}


# the same words in another field: "Convolutional Neural Networks" is no
# networking, "Improve Performance in your iOS Applications" no backend work
_ELSEWHERE = re.compile(
    r"\b(?:neural (?:network|net)s?|ios|iphone|android|mobile|react|browsers?|"
    r"web (?:vitals|performance)|front-?end|social app|generally available|"
    r"welcomes?|the future of)\b",
    re.I,
)
# the word about people or statistics, not machines: no short cut (``OFTEN``)
_PEOPLE = re.compile(
    r"\bperformance (?:reviews?|management|calibrations?|conversations?)\b|"
    r"\b(?:social|bayesian|adversarial|professional|support|alumni) networks?\b",
    re.I,
)
_TELLS = re.compile(r"\b(?:how|why|what|when|story|lessons?|inside|behind)\b", re.I)
_TEAM = re.compile(r"^(?:eng|engineering|tech)\.|\.(?:engineering|tech)$|/engineering/")


def _own_product(url: str, title: str) -> bool:
    """A post named after its site's product ("Building a dashboard in Checkmk"
    on checkmk.com) sells it, unless it tells how or why or a team writes it."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    brand = host.split(".")[-2] if "." in host else ""
    if len(brand) < 3 or not re.search(rf"\b{re.escape(brand)}", title, re.I):
        return False
    if _TELLS.search(title):
        return False
    return not (_TEAM.search(host) or _TEAM.search(parts.path))


def _essay(
    goal: Goal,
    row: dict[str, Any],
    title: str,
    whole: AbstractSet[str],
    every: Clear,
) -> bool:
    """A written-out post or lesson about its title's vague word, not an
    announcement nor a page of a product's manual."""
    kind = str(row.get("kind") or "")
    url = str(row.get("url") or "")
    if kind not in OFTEN_TOPICS or _THREAD.search(urllib.parse.urlsplit(url).path):
        return False
    if qual.dated(url, title) or _ELSEWHERE.search(title) or _own_product(url, title):
        return False
    said = terms.bag(title)
    weak = [
        [str(x) for x in t["stems"]]
        for t in goal.topics
        if t.get("vague") and terms.match(tuple(t["stems"]), said) == 1.0
    ]
    if not weak:
        return False
    stems = terms.words(str(row.get("text") or "")[:20000])
    if len(stems) < ESSAY_WORDS:
        return False
    times = max(min(stems.count(x) for x in w) for w in weak)
    need = ESSAY_TOPICS if times >= ESSAY_TIMES and kind in ("post", "blog") else 0
    if times >= OFTEN and not notlesson.is_docs(url) and not _PEOPLE.search(title):
        need = OFTEN_TOPICS[kind]
    if not need:
        return False
    own = {x for w in weak for x in w}
    named = sum(
        1
        for t in every
        if _adds(t, own)
        and terms.match(tuple(t["stems"]), whole) == 1.0
        and senses.fits(t, whole)
    )
    return named >= need


def _folders(row: dict[str, Any]) -> str:
    """The words of the folders the page is in, not of its own address."""
    return terms.slug_words(str(row.get("url") or "").rstrip("/").rsplit("/", 1)[0])


BACKED = 0.55  # a section or heading names a clear topic and the text agrees


def _whole(goal: Goal, words: AbstractSet[str], page: AbstractSet[str]) -> set[str]:
    """Topics with every word in ``words``: "change ... data" is no "change
    data capture" here."""
    return {
        str(t["label"])
        for t in goal.topics
        if terms.match(tuple(t["stems"]), words) == 1.0 and senses.fits(t, page)
    }


def _backed(
    goal: Goal,
    row: dict[str, Any],
    heads: list[Any],
    whole: AbstractSet[str],
    alone: AbstractSet[str],
) -> float:
    """The page's place (its folders and the site part of its title) or one of
    its first headings names a clear topic, and the text names ``BACK`` more:
    "Find Median from Data Stream | LeetCode" never says so in its own title."""
    place = terms.bag(f"{_folders(row)} {row.get('title') or ''}")
    vague = {str(t["label"]) for t in goal.topics if t.get("vague")}
    # late headings are often the site's own ("Try our coding agent")
    top = terms.bag(" ".join(str(x) for x in heads[:TOP_HEADS]))
    named = (_whole(goal, place, whole) - vague) | (_whole(goal, top, whole) - alone)
    if not named:
        return 0.0
    body = terms.bag(str(row.get("text") or "")[:20000])
    return BACKED if len(_whole(goal, body, whole) - named) >= BACK else 0.0


BACK = 3
TOP_HEADS = 8


def own_headings(heads: list[Any]) -> list[Any]:
    """Headings before the first "Latest posts"/"Featured"/"All posts" one."""
    for i, h in enumerate(heads):
        if _SECTION_HEAD.match(str(h).strip()):
            return list(heads[:i])
    return list(heads)


def url_kind(url: str) -> str:
    path = urllib.parse.urlsplit(url).path
    return next((k for k, pat in _KIND_URL if pat.search(path)), "")


def _page_no(url: str) -> int:
    m = _PAGE_N.search(url)
    return int(m.group(1)) if m else 0


# "(7936) Title - YouTube": an unread-notification count before a browser tab
# title and the video site's name after it are not the link's words ("YouTube"
# matched the topic "design YouTube", so every video link scored 0.3)
_TAB_COUNT = re.compile(r"^\(\d+\)\s+")
_VIDEO_TAIL = re.compile("\\s+[-|\u2013\u2014]\\s+YouTube\\s*$", re.I)


def clean_title(title: str) -> str:
    """A link or tab title without a notification count or " - YouTube"."""
    return _VIDEO_TAIL.sub("", _TAB_COUNT.sub("", (title or "").strip()))


_INDEX_FILE = re.compile(r"/index\.\w+$", re.I)


def _off_shelf(goal: Goal, url: str, anchor: str) -> Goal:
    """``goal`` without the product topics (``senses.SHELF``) that only a
    folder of the address names, not the page's own part nor its link text."""
    marked = [t for t in goal.topics if t.get("shelf")]
    if not marked:
        return goal
    slug = terms.slug_words(url)
    whole = terms.bag(slug)
    named = [t for t in marked if terms.match(tuple(t["stems"]), whole)]
    if not named:  # nearly every link
        return goal
    path = _INDEX_FILE.sub("", urllib.parse.urlsplit(url).path).rstrip("/")
    own = terms.bag(terms.slug_words("/" + path.rsplit("/", 1)[-1]))
    # a sitemap link has no text of its own: its address stands in for it
    if anchor.strip() != slug.strip():
        own = own | terms.bag(anchor)
    out = [t for t in named if not terms.match(tuple(t["stems"]), own)]
    if not out:
        return goal
    return replace(goal, topics=[t for t in goal.topics if t not in out])


def _link_one(
    goal: Goal, url: str, anchor: str, parent: float, child: bool, nxt: bool
) -> Score:
    s = Score(goal=goal.name)
    anchor = clean_title(anchor)
    if url in goal.not_useful:
        s.why.append("marked not useful")
        return s
    if url in goal.useful:
        s.content, s.why = 1.0, ["marked useful"]
        return s
    if why := promo.why(url, anchor):  # never read for the goal, never indexed
        s.why.append(why)
        return s
    path = urllib.parse.urlsplit(url).path
    goal = _off_shelf(goal, url, anchor)
    a, ah = field_score(goal, anchor)
    u, uh = field_score(goal, terms.slug_words(url))
    topical = max(a, 0.9 * u)
    if ah or uh:
        s.why.append("words: " + ", ".join(dict.fromkeys(ah + uh))[:120])
    if _NEG.search(path) or _VARIANT.search(path) or _LOCALE.search(path):
        s.why.append("account, legal, variant or other-language page")
        return s
    n = _page_no(url)
    if n > 1:  # page 2, 3... of a listing: a hub that fades
        s.hub = _clip(0.4 - 0.06 * n + 0.3 * topical)
        s.why.append(f"listing page {n}")
        return s
    if _DATE_ARCHIVE.search(path):
        s.hub = 0.25
        s.why.append("date archive")
        return s
    inherit = parent * (1.0 if (child or nxt) else 0.4)
    s.content = 0.75 * topical + 0.25 * inherit
    if nxt and parent >= RELEVANT:  # the next lesson of a relevant series
        s.content = max(s.content, 0.9 * parent)
        s.why.append("next in a relevant series")
    elif child and parent >= RELEVANT:
        s.content = max(s.content, 0.7 * parent)
        s.why.append("inside a relevant course or list")
    kind = url_kind(url)
    if kind and kind in goal.kinds and topical:
        s.content += 0.1
        s.why.append(f"{kind} page wanted")
    if _TAXONOMY.search(path):  # a tag page: worth it only for a goal topic
        s.hub, s.content = (0.4 + 0.6 * topical) if topical else 0.0, 0.0
        s.why.append("topic or tag page")
    elif _HUB_URL.search(path) or path in ("", "/"):
        s.hub = 0.35 + 0.6 * topical
        s.why.append("section index")
    _off_track(goal, anchor, url, s)
    s.content = _clip(s.content)
    s.hub = _clip(s.hub)
    return s


def _off_track(goal: Goal, title: str, url: str, s: Score) -> None:
    """Another role's page or a salary page keeps ``offtrack.OFF`` of it."""
    f, why = offtrack.penalty(goal, title, url)
    if why:
        s.content *= f
        s.hub *= f
        s.why.append(why)


def link(
    goals: list[Goal],
    url: str,
    anchor: str = "",
    parent: float = 0.0,
    child: bool = False,
    nxt: bool = False,
) -> Score:
    """The best goal's score for a link not fetched yet."""
    best = Score()
    for g in goals:
        s = _link_one(g, url, anchor, parent, child, nxt)
        if s.best > best.best or not best.goal:
            best = s
    return best


def _page_one(goal: Goal, row: dict[str, Any], every: Clear = ()) -> Score:
    url = str(row.get("url") or "")
    s = Score(goal=goal.name)
    if url in goal.not_useful:
        s.why.append("marked not useful")
        return s
    if url in goal.useful:
        s.content, s.why = 1.0, ["marked useful"]
        return s
    title = page_title(str(row.get("title") or ""), url)
    if why := promo.why(url, title, str(row.get("text") or "")):
        s.why.append(why)  # promotional or paid: no content, no hub value
        return s
    heads = own_headings(row.get("headings") or [])
    head = " ".join(str(x) for x in heads[:40])
    body = str(row.get("text") or "")[:20000]
    whole = terms.bag(f"{title} {head} {body}")
    sure = float((row.get("meaning") or {}).get(goal.name) or 0.0)
    thread = bool(_THREAD.search(urllib.parse.urlsplit(url).path))
    # the title without the page's own part: "| Operating Systems | Site"
    site = str(row.get("title") or "").replace(title, " ")
    place = f"{_folders(row)} {site}"
    alone = (
        frozenset()
        if _one_word_is_enough(url, str(row.get("kind") or ""), sure)
        else _alone(goal, title, head, body, whole, sure, thread, every, place)
    )
    if alone and _essay(goal, row, title, whole, every):
        alone = frozenset()
    t, th = field_score(goal, title, whole, alone)
    h, hh = field_score(goal, head, whole, alone)
    b, bh = field_score(goal, body, whole, alone)
    b = _clip(b / 3)  # the body must name several goal topics to count alone
    s.content = max(
        0.45 * t + 0.25 * h + 0.30 * b,
        0.75 * t,
        0.6 * h if len(hh) >= 2 else 0,
        _backed(goal, row, heads, whole, alone),
    )
    for lab, xs in (("title", th), ("headings", hh), ("text", bh)):
        if xs:
            s.why.append(f"{lab}: " + ", ".join(xs[:4]))
    if alone & {*th, *hh}:
        s.why.append("vague word alone")
    kind = str(row.get("kind") or "page")
    if s.content and kind in goal.kinds:
        s.content += 0.1
        s.why.append(f"{kind} wanted")
    elif kind not in goal.kinds and kind != "page":
        s.content -= 0.1
        s.why.append(f"{kind} not wanted")
    tier = str(row.get("tier") or "")
    if goal.level and tier:
        if goal.level == "expert" and tier == "foundation":
            s.content -= 0.1
            s.why.append("beginner level")
        elif goal.level == tier:
            s.content += 0.05
    _quality_and_age(goal, row, s)
    out = row.get("outline") or []
    links = row.get("links") or []
    items = out if len(out) >= 3 else links
    if items:
        good = sum(
            1
            for u, a in items
            if _link_one(goal, u, a, 0, False, False).best >= QUEUE_MIN
        )
        share = good / len(items)
        listing = kind in LISTING or (
            len(out) >= 8 and len(str(row.get("text") or "")) < 3000
        )
        s.hub = (0.3 + 0.7 * share) if listing else 0.8 * share
        if good:
            s.why.append(f"leads to {good} goal pages")
    _not_an_article(url, title, s, str(row.get("text") or ""))
    _off_track(goal, title, url, s)
    s.content, s.hub = _clip(s.content), _clip(s.hub)
    return s


def _not_an_article(url: str, title: str, s: Score, text: str = "") -> None:
    """A list of other posts is not read as a lesson: its content score is
    capped at ``LISTING_CAP``; its hub score (it leads to lessons) stays.
    A page whose text was not captured is left alone: that is a reading
    failure (``siteindex_unread``), not a page that is off the goal. Pages of
    a kind that is never a lesson (``siteindex_notlesson``: API listings, old
    manuals, translations, comments, notices) are capped the same way."""
    why = listing_page(url, title) or notlesson.why(url, title, text)
    if why and s.content > LISTING_CAP:
        s.content = LISTING_CAP
        s.why.append(f"{why}, not an article")


def cap_listing(row: dict[str, Any], scores: dict[str, Score]) -> None:
    """``_not_an_article`` once more after the page's meaning moved its scores
    (``siteindex_semantic.adjust``): it lifted a tag page capped at 0.3 back
    to 0.6, so 247 lists of posts were indexed as articles (2026-12-26)."""
    url = str(row.get("url") or "")
    title = page_title(str(row.get("title") or ""), url)
    text = str(row.get("text") or "")
    if not listing_page(url, title) and not notlesson.why(url, title, text):
        return
    for s in scores.values():
        if not any(w.startswith("marked") for w in s.why):
            _not_an_article(url, title, s, text)


def _quality_and_age(goal: Goal, row: dict[str, Any], s: Score) -> None:
    """Depth and age (siteindex_quality): neutral at quality 0.5; a thin page
    loses 0.1 more; an old page of an ageing goal loses up to 0.2."""
    if s.content <= 0:
        return
    q = row.get("quality")
    if q is not None and float(q) >= 0:
        s.content *= 0.9 + 0.2 * float(q)
        if float(q) < 0.2:
            s.content -= 0.1
            s.why.append("thin page")
    pub = str(row.get("published") or "")
    left = qual.freshness(pub, goal.half_life, row.get("today"))
    if left < 0.95 and qual.dated(str(row.get("url") or ""), str(row.get("title"))):
        s.content -= 0.2 * (1 - left)
        s.why.append(f"published {pub[:7]}: {left:.0%} of its value left")


def page(goals: list[Goal], row: dict[str, Any]) -> dict[str, Score]:
    """Every goal's score for a fetched page (``row``: url, title, headings,
    text, kind, tier, outline, links; optional quality, published, today)."""
    every = _clear(goals)
    return {g.name: _page_one(g, row, every) for g in goals}


def best(scores: dict[str, Score]) -> Score:
    return max(scores.values(), key=lambda s: (s.content, s.hub), default=Score())

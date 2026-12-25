# SPDX-License-Identifier: Apache-2.0
"""What one web page holds, as the site index sees it (ADR-0077 §39).

The parser step of the site index: from a page's HTML, without any model,

- its **kind** (course, lesson, tutorial, blog, post, interview, problem-list,
  problem, cheatsheet, roadmap, video, docs, page) from its address and its
  own content;
- its **headings**, **section** (first path segment) and **tier**;
- its **structure**: a course's lesson links in page order, the next page,
  interview questions (headings that ask), cheatsheet entries (table rows,
  definition lists, "term: meaning" items), a problem's difficulty, embedded
  videos, the topics it covers (its headings), the company it is about;
- its **in-site links** (where the crawler goes next) and its feed.

The rules are generic (address words and HTML shape), so they work on any
site; nothing here names a company.
"""

from __future__ import annotations

import html as _html
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from workgraph.agents.study.notes import kb

MAX_LINKS = 400
# a repository's file list is not a lesson list: dotfiles and plain files
_FILE_ENTRY = re.compile(
    r"^\.|^(?:readme|license|licence|changelog|contributing|package(?:-lock)?|"
    r"makefile|dockerfile)\b|\.(?:md|json|ya?ml|toml|lock|txt|cfg|ini|js|ts|py|"
    r"java|go|rs|sh|xml|html|css)$",
    re.I,
)
# pages that list other pages: their headings are other pages' titles
LISTING = {"course", "blog", "problem-list", "roadmap"}
MAX_ITEMS = 200
SIGNIN_TEXT = 300  # a page this short that asks you to sign in is a wall

_A = re.compile(r"<a\s([^<>]*?)>(.*?)</a>", re.I | re.S)
_HREF = re.compile(r"href\s*=\s*[\"']?([^\"'<>\s]+)", re.I)
_REL_NEXT = re.compile(
    r"<link[^>]+rel=[\"']next[\"'][^>]*href=[\"']([^\"']+)|"
    r"<link[^>]+href=[\"']([^\"']+)[\"'][^>]*rel=[\"']next[\"']",
    re.I,
)
_H = re.compile(r"<h([1-3])\b[^>]*>(.*?)</h\1>", re.I | re.S)
_TR = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
_TD = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.I | re.S)
_DT = re.compile(r"<dt\b[^>]*>(.*?)</dt>\s*<dd\b[^>]*>(.*?)</dd>", re.I | re.S)
_LI = re.compile(r"<li\b[^>]*>(.*?)</li>", re.I | re.S)
_IFRAME = re.compile(
    r"<iframe[^>]+src=[\"']([^\"']*(?:youtube(?:-nocookie)?\.com/embed|"
    r"player\.vimeo\.com)[^\"']*)",
    re.I,
)
_FEED = re.compile(
    r"<link[^>]+type=[\"']application/(?:rss|atom)\+xml[\"'][^>]*>", re.I
)
_DASHES = "\u2013\u2014"  # en and em dash
_TERM = re.compile(
    rf"^\s*([^:\-{_DASHES}]{{2,60}}?)\s*(?::|\s[-{_DASHES}]\s)\s*(.{{8,400}})$", re.S
)
_NUM = re.compile(r"^\s*(?:q(?:uestion)?\s*)?\d+[.):\s-]+\s*", re.I)
_DIFF = re.compile(r"\bdifficulty\W{0,3}(easy|medium|hard)\b", re.I)
_DIFF_BADGE = re.compile(r"^(easy|medium|hard)$", re.I)
_SIGNIN = re.compile(
    r"\b(sign|log) ?in\b.{0,80}\b(to (continue|view|access|read|unlock)|"
    r"required)|\b(premium|subscribe|upgrade) to (unlock|access|continue)",
    re.I | re.S,
)
_DATE_PATH = re.compile(r"/(?:19|20)\d\d/(?:[01]?\d/)?")
_SKIP_LINK = re.compile(
    r"\.(?:png|jpe?g|gif|svg|webp|ico|css|js|pdf|zip|gz|mp4|mp3|woff2?)$|"
    r"/(?:login|signin|sign-in|signup|sign-up|register|logout|account|cart|"
    r"checkout|pricing|settings|privacy|terms|cookie|cdn-cgi|wp-admin|"
    r"wp-json|feed|tag|tags|author|authors|share|print|"
    # code-host app pages (issues, pull requests...): not lessons
    r"issues|pulls?|discussions|actions|projects|security|pulse|graphs|"
    r"stargazers|forks|watchers|network|commits?|branches|releases|compare|"
    r"blame|raw|edit|subscription|notifications|sponsors|"
    # a script's empty value in a link (bugfree.ai /course/undefined)
    r"undefined|null|NaN)(?:/|$)",
    re.I,
)

# address words per kind, most specific first
_KIND_URL: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "cheatsheet",
        re.compile(
            r"cheat-?sheets?|last-minute|quick-?reference|" r"/notes?/|revision",
            re.I,
        ),
    ),
    ("roadmap", re.compile(r"/roadmaps?(?:/|$)", re.I)),
    ("interview", re.compile(r"interview|/company/|/companies/", re.I)),
    (
        "problem-list",
        re.compile(
            r"/(?:problemset|problems|practice|"
            r"problem-list|lists?|sheet|study-plan)/?$",
            re.I,
        ),
    ),
    ("problem", re.compile(r"/(?:problems?|challenges?|exercises?|kata)/[^/]+", re.I)),
    ("lesson", re.compile(r"/(?:lessons?|lectures?|chapters?|modules?|units?)/", re.I)),
    (
        "course",
        re.compile(
            r"/(?:courses?|learn|tracks?|paths?|bootcamp|"
            r"curriculum|academy)(?:/|$)",
            re.I,
        ),
    ),
    ("tutorial", re.compile(r"tutorials?|/guides?(?:/|$)|/handbook|/book/", re.I)),
    ("video", re.compile(r"/(?:videos?|watch|playlist|webinars?)(?:/|$)", re.I)),
    ("docs", re.compile(r"/(?:docs?|documentation|reference|api|manual)(?:/|$)", re.I)),
    (
        "blog",
        re.compile(
            r"/(?:blog|posts?|articles?|news|engineering|"
            r"newsletter|stories)(?:/|$)",
            re.I,
        ),
    ),
)


@dataclass
class Extract:
    url: str
    title: str = ""
    text: str = ""
    kind: str = "page"
    section: str = ""
    tier: str = "intermediate"
    headings: list[str] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)  # in-site
    outline: list[tuple[str, str]] = field(default_factory=list)  # child pages
    next_url: str = ""
    questions: list[str] = field(default_factory=list)
    cheats: list[tuple[str, str]] = field(default_factory=list)
    difficulty: str = ""
    videos: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    company: str = ""
    feed: str = ""
    wall: bool = False
    canonical: str = ""  # same-site rel=canonical URL when it is another page
    # tag/topic pages (left out of ``links``): the goal crawl reads one only
    # when its tag names a goal topic (siteindex_frontier)
    tags: list[tuple[str, str]] = field(default_factory=list)
    # depth, structure and date (siteindex_quality.signals) and links to
    # other websites (source discovery)
    signals: dict[str, Any] = field(default_factory=dict)
    cites: list[tuple[str, str]] = field(default_factory=list)
    # lessons the site says you finished (a signed-in read; siteindex_courses)
    done: list[str] = field(default_factory=list)

    def as_page(self) -> dict[str, Any]:
        from workgraph.agents.study.siteindex import quality as qual

        row: dict[str, Any] = {
            "url": self.url,
            "title": self.title,
            "kind": self.kind,
            "section": self.section,
            "headings": self.headings,
            "text": self.text,
            "tier": self.tier,
        }
        if self.signals:
            row["quality"] = qual.quality(self.signals, self.kind)
            row["published"] = str(self.signals.get("published") or "")
        return row


def plain(fragment: str) -> str:
    return " ".join(_html.unescape(kb.html_to_text(fragment)).split())


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def norm_url(url: str) -> str:
    """No fragment, no query (except a page number), no trailing slash noise.
    A backslash in the path is a slash, as browsers read it: escaped links in
    a page's script (``.../\\\\\\``) were saved as failing pages (infoq.com,
    2026-12-12)."""
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qsl(p.query)
    keep = [(k, v) for k, v in q if k.lower() in ("page", "p")]
    path = re.sub(r"/{2,}", "/", (p.path or "/").replace("\\", "/"))
    return urllib.parse.urlunsplit(
        (p.scheme.lower(), p.netloc.lower(), path, urllib.parse.urlencode(keep), "")
    )


def same_site(url: str, host: str) -> bool:
    h = host_of(url)
    return h == host or (
        h.endswith("." + host) and h.split(".")[0] in ("blog", "learn")
    )


_BASE = re.compile(r"<base\b[^>]*\bhref\s*=\s*[\"']([^\"']+)[\"']", re.I)


def doc_base(url: str, raw: str) -> str:
    """The address relative links resolve against: the page's ``<base
    href>`` (6figr.com ``<base href="/">``: without it ``in/salary/x`` on
    ``/in/salary/y`` was read as ``/in/salary/in/salary/x``), else ``url``.
    A base on another site is ignored (links stay on the page's site)."""
    m = _BASE.search(raw[:200_000])
    if not m:
        return url
    base = join(url, _html.unescape(m.group(1).strip()))
    if not base.startswith(("http://", "https://")) or host_of(base) != host_of(url):
        return url
    return base


_SCHEME_SLASH = re.compile(r"^(https?):/*(?=[^/])", re.I)
_INNER_SCHEME = re.compile(r"https?:/", re.I)
_BROKEN_SCHEME = re.compile(r"https?:/(?!/)", re.I)


def join(base: str, href: str) -> str:
    """``urljoin``, or "" for a link urllib refuses ("https://[https://x":
    one such link on together.ai failed the whole page, 2026-12-25)."""
    try:
        return urllib.parse.urljoin(base, href)
    except ValueError:
        return ""


def repair_href(href: str) -> str:
    """A typo'd link as the site wrote it, made usable, or "" when it cannot
    be: levels.fyi wrote ``href="(https:/levels.fyi/standard)"`` and the join
    made ``/blog/(https:/levels.fyi/standard)``, a page that never exists
    (2026-12-23). Brackets/quotes around it go, ``https:/x`` becomes
    ``https://x``; a relative link with a scheme inside it is dropped."""
    h = href.strip().strip("()<>[]'\" ")
    if h != href.strip() and _INNER_SCHEME.match(h):
        href = h  # only unwrap a wrapped absolute link; "(x)" paths stay
    href = _SCHEME_SLASH.sub(
        lambda m: m.group(1).lower() + "://", href.strip(), count=1
    )
    if not href.lower().startswith(("http://", "https://")) and _BROKEN_SCHEME.search(
        href
    ):
        return ""  # "x/https:/y": never a page ("/web/1/https://y" is kept)
    return href


def links(raw: str, base: str, host: str) -> list[tuple[str, str]]:
    out: dict[str, str] = {}
    for attrs, inner in _A.findall(raw[:3_000_000]):
        m = _HREF.search(attrs)
        if not m:
            continue
        href = repair_href(_html.unescape(m.group(1).strip()))
        if not href:
            continue
        if href.startswith(("mailto:", "javascript:", "tel:", "#")):
            continue
        url = norm_url(join(base, href))
        if not url.startswith(("http://", "https://")) or not same_site(url, host):
            continue
        if _SKIP_LINK.search(urllib.parse.urlsplit(url).path):
            continue
        out.setdefault(url, plain(inner)[:120])
        if len(out) >= MAX_LINKS:
            break
    return list(out.items())


_TAG_PATH = re.compile(r"/(?:tags?|topics?|categor(?:y|ies))/[^/]+/?$", re.I)


def tag_links(raw: str, base: str, host: str) -> list[tuple[str, str]]:
    """Same-site tag and category page links with their text."""
    out: dict[str, str] = {}
    for attrs, inner in _A.findall(raw[:3_000_000]):
        m = _HREF.search(attrs)
        if not m:
            continue
        href = repair_href(_html.unescape(m.group(1).strip()))
        if not href:
            continue
        url = norm_url(join(base, href) or "/")
        if same_site(url, host) and _TAG_PATH.search(urllib.parse.urlsplit(url).path):
            out.setdefault(url, plain(inner)[:120])
        if len(out) >= 100:
            break
    return list(out.items())


def own_title(title: str) -> str:
    """The page's own part of its title, without " | Site name"."""
    return re.split(rf"\s[|\-{_DASHES}:]\s", title or "", maxsplit=1)[0].strip()


_PAPER = re.compile(
    r"^(?:arxiv\.org/(?:abs|html)/|openreview\.net/forum|dl\.acm\.org/doi/|"
    r"(?:www\.)?usenix\.org/conference/[^/]+/presentation/|aclanthology\.org/|"
    r"proceedings\.(?:neurips|mlr)\.(?:cc|press)/|papers\.nips\.cc/paper)",
    re.I,
)


def kind_of(url: str, title: str, ex: Extract) -> str:
    path = urllib.parse.urlsplit(url).path.lower()
    if _PAPER.match(host_of(url) + path):
        return "paper"  # a research paper's page (arXiv, USENIX, ACM...)
    head = own_title(title).lower()  # never the site's name: it names every page
    words = f"{path} {head}"
    if ex.videos and len(ex.text) < 2500:
        return "video"
    if len(ex.cheats) >= 8 and re.search(r"cheat|reference|notes|syntax", words):
        return "cheatsheet"
    for kind, pat in _KIND_URL:
        if not (
            pat.search(path)
            or (kind in ("cheatsheet", "interview", "roadmap") and pat.search(head))
        ):
            continue
        if kind == "interview" and len(ex.questions) < 3 and "/compan" not in path:
            if "question" in words or "experience" in words:
                return "interview"
            continue  # "interview" alone (a guide about interviews): look further
        if (
            len(ex.outline) < 3
            and (ex.next_url or (kind == "course" and len(ex.text) > 1500))
            and kind in ("course", "tutorial")
        ):
            return "lesson"  # one page inside a course, not its table of contents
        if kind == "blog" and (_DATE_PATH.search(path) or path.count("/") >= 3):
            return "post"
        return kind
    if _DATE_PATH.search(path):
        return "post"
    if ex.difficulty and len(ex.text) < 8000:
        return "problem"
    if len(ex.questions) >= 5:
        return "interview"
    if ex.next_url:
        return "lesson"
    if len(ex.headings) >= 6 and len(ex.text) >= 4000:
        # a long page in sections: a write-up on an engineering blog's own
        # host (blog.cloudflare.com/<slug>), else a tutorial
        return "post" if is_blog_host(host_of(url)) and path != "/" else "tutorial"
    return "page"


_BLOG_HOST = re.compile(
    r"(?:^|\.)(?:blog|blogs|engineering|eng|tech|techblog)\.|blog|"
    r"\.(?:blog|engineering|tech)$"
)


def is_blog_host(host: str) -> bool:
    """An engineering or personal blog's own host: blog.cloudflare.com,
    netflixtechblog.com, slack.engineering, dropbox.tech, x.blog."""
    return bool(_BLOG_HOST.search(host or ""))


def _questions(heads: list[str], raw: str) -> list[str]:
    out = [h for h in heads if h.endswith("?") and 12 <= len(h) <= 300]
    if len(out) < 3:
        for li in _LI.findall(raw[:1_500_000]):
            t = plain(li)
            if t.endswith("?") and 12 <= len(t) <= 300 and _NUM.match(t + " "):
                out.append(t)
    return [_NUM.sub("", q).strip() for q in dict.fromkeys(out)][:MAX_ITEMS]


def _cheats(raw: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for row in _TR.findall(raw[:1_500_000]):
        if "<td" not in row.lower():
            continue  # a header row names the columns; it is not a fact
        cells = [plain(c) for c in _TD.findall(row)]
        cells = [c for c in cells if c]
        if len(cells) >= 2 and 1 < len(cells[0]) <= 80 and len(cells[1]) >= 2:
            out.append((cells[0], " — ".join(cells[1:3])[:400]))
    for dt_, dd in _DT.findall(raw[:1_500_000]):
        a, b = plain(dt_), plain(dd)
        if a and b:
            out.append((a[:80], b[:400]))
    if len(out) < 5:
        for li in _LI.findall(raw[:1_500_000]):
            if "<a " in li.lower() and len(li) < 300:
                continue  # a link list, not a fact
            m = _TERM.match(plain(li))
            if m:
                out.append((m.group(1).strip(), m.group(2).strip()))
    seen: set[str] = set()
    uniq = []
    for a, b in out:
        if a.lower() in seen or a.lower() in ("name", "command", "term", "#"):
            continue
        seen.add(a.lower())
        uniq.append((a, b))
    return uniq[:MAX_ITEMS]


def _topic(h: str) -> str:
    t = _NUM.sub("", h).strip(" :-" + _DASHES).lower()
    t = re.sub(r"[^a-z0-9+#. ]+", " ", t)
    t = " ".join(t.split())
    if len(t) < 3 or len(t) > 60 or len(t.split()) > 6 or t in _NOT_TOPIC:
        return ""
    return t


_NOT_TOPIC = {
    "introduction",
    "conclusion",
    "summary",
    "references",
    "related articles",
    "table of contents",
    "contents",
    "comments",
    "share",
    "more",
    "overview",
    "next steps",
    "further reading",
    "recommended",
    "about",
    "faq",
    "faqs",
    "similar reads",
    "related posts",
    "subscribe",
    "footer",
    "menu",
    "example",
    "examples",
    "output",
    "solution",
    "approach",
    "code",
    "explanation",
}


def extract(url: str, raw: str) -> Extract:
    """Everything the index keeps from one page (``raw`` is its HTML)."""
    from workgraph.agents.study.browser import bookmarks
    from workgraph.agents.study.learnsites import sites

    host = host_of(url)
    ex = Extract(url=url)
    ex.title, ex.text = sites.page_text(raw)
    ex.headings = [t for _, h in _H.findall(raw[:3_000_000]) if (t := plain(h))][:300]
    from workgraph.agents.study.siteindex.title import better

    ex.title = better(url, ex.title, ex.headings, raw)  # not "Medium"
    path = urllib.parse.urlsplit(url).path
    segs = [s for s in path.split("/") if s]
    ex.section = f"/{segs[0]}/" if len(segs) > 1 else "/"
    base = doc_base(url, raw)
    ex.links = links(raw, base, host)
    ex.tags = tag_links(raw, base, host)
    here = path.rstrip("/") + "/"
    ex.outline = [
        (u, t)
        for u, t in ex.links
        if urllib.parse.urlsplit(u).path.startswith(here)
        and urllib.parse.urlsplit(u).path.rstrip("/") + "/" != here
        and t
        and not _FILE_ENTRY.search(t)
    ][:MAX_ITEMS]
    m = _REL_NEXT.search(raw[:500_000])
    if m:
        nxt = join(url, m.group(1) or m.group(2))
        ex.next_url = norm_url(nxt) if nxt else ""
    else:
        for u, t in ex.links:
            if re.match(
                r"^(?:next\b|next (?:lesson|chapter|article|page|tutorial)"
                r"|continue\b)",
                t,
                re.I,
            ):
                ex.next_url = u
                break
    ex.questions = _questions(ex.headings, raw)
    ex.cheats = _cheats(raw)
    d = _DIFF.search(ex.text[:1500]) or next(
        (
            m
            for line in ex.text[:1500].splitlines()
            if (m := _DIFF_BADGE.match(line.strip()))
        ),
        None,
    )
    ex.difficulty = d.group(1).lower() if d else ""
    ex.videos = list(dict.fromkeys(_IFRAME.findall(raw[:2_000_000])))[:20]
    f = _FEED.search(raw[:300_000])
    if f and (h := _HREF.search(f.group(0))):
        ex.feed = join(url, _html.unescape(h.group(1)))
    ex.kind = kind_of(url, ex.title, ex)
    from workgraph.agents.study.siteindex import courses as siteindex_courses

    siteindex_courses.apply(ex, raw)  # a syllabus the page builds in script
    if ex.kind not in ("problem",):
        ex.difficulty = ex.difficulty if ex.kind == "problem-list" else ""
    listing = ex.kind in LISTING or (len(ex.outline) >= 8 and len(ex.text) < 3000)
    ex.topics = (
        [] if listing else [t for h in ex.headings[1:40] if (t := _topic(h))][:20]
    )
    if ex.kind in ("lesson", "tutorial", "post", "cheatsheet") and ex.headings:
        first = _topic(ex.headings[0]) or _topic(ex.title.split("|")[0].split(" - ")[0])
        if first:
            ex.topics.insert(0, first)
    ex.topics = list(dict.fromkeys(ex.topics))
    ex.company, _ = bookmarks._company_signal(url, ex.title)
    kind_for_tier = (
        "tutorial" if ex.kind in ("lesson", "course", "tutorial") else ex.kind
    )
    ex.tier = bookmarks.tier_of(kind_for_tier, f"{ex.title} {url}", ex.difficulty)
    ex.wall = len(ex.text) < SIGNIN_TEXT * 4 and bool(_SIGNIN.search(ex.text[:3000]))
    from workgraph.agents.study.siteindex.dedup import canonical

    ex.canonical = canonical(raw, url)
    from workgraph.agents.study.siteindex import quality as qual

    ex.signals = qual.signals(raw, ex.text, ex.headings, url)
    ex.cites = qual.cites(raw, url)
    return ex

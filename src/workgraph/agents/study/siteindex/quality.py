# SPDX-License-Identifier: Apache-2.0
"""Is a page worth reading, and how old is it? (ADR-0077 §39.4)

``signals`` reads a page's HTML once (when it is read) for what rules can
see: words of main text, code blocks, figures, sections, the date it was
published, and the other websites it cites (``cites``, for source
discovery). ``quality`` turns them into 0..1; a *thin* page (few words,
not a problem, question list or cheatsheet, which are short by nature) gets
a low value. ``freshness`` is how much of a page's value is left after its
age, for goals whose topics age (``Goal.half_life``).

Fixed rules only: the same page always gets the same values.
"""

from __future__ import annotations

import datetime as dt
import html as _html
import re
import urllib.parse
from typing import Any

from workgraph import clock

THIN_WORDS = 250
# short by nature: one problem, a list or table of contents, a video page
SHORT_OK = (
    "problem",
    "problem-list",
    "question",
    "interview",
    "cheatsheet",
    "video",
    "course",
    "roadmap",
)
MAX_CITES = 60

_CODE = re.compile(r"<pre\b|<code\b[^>]*class=[\"'][^\"']*(?:language|hljs)", re.I)
_FIG = re.compile(r"<(?:figure|svg|img)\b", re.I)
_DATE_META = re.compile(
    r"<meta[^>]+(?:property|name|itemprop)=[\"'](?:article:published_time|"
    r"datePublished|date|pubdate|publish-date|dc\.date)[\"'][^>]*content=[\"']"
    r"(\d{4}-\d{2}-\d{2})",
    re.I,
)
_DATE_META_REV = re.compile(
    r"<meta[^>]+content=[\"'](\d{4}-\d{2}-\d{2})[^\"']*[\"'][^>]*(?:property|name|"
    r"itemprop)=[\"'](?:article:published_time|datePublished|date|pubdate)[\"']",
    re.I,
)
_DATE_LD = re.compile(r"\"datePublished\"\s*:\s*\"(\d{4}-\d{2}-\d{2})")
_DATE_TIME = re.compile(r"<time[^>]+datetime=[\"'](\d{4}-\d{2}-\d{2})", re.I)
_DATE_URL = re.compile(r"/((?:19|20)\d\d)/([01]\d)/(?:([0-3]\d)/)?")
_A = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
_HREF = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.I)
_TAG = re.compile(r"<[^>]+>")
# hosts that are never a learning source of their own
NOT_SOURCE = (
    "twitter.com",
    "x.com",
    "facebook.com",
    "linkedin.com",
    "instagram.com",
    "reddit.com",
    "youtube.com",
    "youtu.be",
    "t.co",
    "bit.ly",
    "google.com",
    "goo.gl",
    "apple.com",
    "amazon.com",
    "amzn.to",
    "discord.gg",
    "discord.com",
    "t.me",
    "whatsapp.com",
    "pinterest.com",
    "tiktok.com",
    "gravatar.com",
    "cloudflare.com",
    "creativecommons.org",
    "w3.org",
    "schema.org",
    "patreon.com",
    "buymeacoffee.com",
    "ko-fi.com",
    "paypal.com",
    "feedburner.com",
    "disqus.com",
    "wordpress.org",
    "web.archive.org",
    # aggregators and huge platforms: cited everywhere, never one source
    "github.com",
    "gist.github.com",
    "stackoverflow.com",
    "stackexchange.com",
    "wikipedia.org",
    "news.ycombinator.com",
    "lobste.rs",
    "docs.google.com",
    "drive.google.com",
    "archive.org",
)
# blog platforms: a person's own subdomain is a source, the platform is not
PLATFORMS = ("substack.com", "medium.com", "github.io", "wordpress.com", "blogspot.com")


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def _not_source(host: str) -> bool:
    return host in PLATFORMS or any(
        host == h or host.endswith("." + h) for h in NOT_SOURCE
    )


def published(raw: str, url: str = "") -> str:
    """The page's publish date (YYYY-MM-DD) or ""."""
    head = raw[:400_000]
    for pat in (_DATE_META, _DATE_META_REV, _DATE_LD, _DATE_TIME):
        m = pat.search(head)
        if m:
            return m.group(1)
    m = _DATE_URL.search(urllib.parse.urlsplit(url).path)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3) or '01'}"
    return ""


def cites(raw: str, url: str) -> list[tuple[str, str]]:
    """Links to *other* websites (url, link text), at most ``MAX_CITES``."""
    own = _host(url)
    base = ".".join(own.split(".")[-2:])
    out: dict[str, str] = {}
    for attrs, inner in _A.findall(raw[:3_000_000]):
        m = _HREF.search(attrs)
        if not m:
            continue
        try:
            u = urllib.parse.urljoin(url, _html.unescape(m.group(1).strip()))
        except ValueError:  # a link urllib refuses ("https://[https://x")
            continue
        if not u.startswith(("http://", "https://")):
            continue
        h = _host(u)
        if not h or "." not in h or h in (own, base) or h.endswith("." + base):
            continue
        if _not_source(h):
            continue
        text = " ".join(_html.unescape(_TAG.sub(" ", inner)).split())[:120]
        out.setdefault(u.split("#")[0], text)
        if len(out) >= MAX_CITES:
            break
    return list(out.items())


def signals(raw: str, text: str, headings: list[str], url: str = "") -> dict[str, Any]:
    return {
        "words": len(text.split()),
        "code": len(_CODE.findall(raw[:3_000_000])),
        "figures": len(_FIG.findall(raw[:3_000_000])),
        "sections": len(headings),
        "published": published(raw, url),
    }


def quality(sig: dict[str, Any], kind: str) -> float:
    """0..1: depth and structure; a thin page scores 0.2 or less."""
    words = int(sig.get("words") or 0)
    if kind in SHORT_OK:
        return 0.7 if words >= 40 else 0.4
    if words < THIN_WORDS:
        return round(0.2 * words / THIN_WORDS, 3)
    q = 0.35 + 0.35 * min(1.0, words / 1500)
    q += 0.1 if int(sig.get("sections") or 0) >= 3 else 0.0
    q += 0.12 if int(sig.get("code") or 0) else 0.0
    q += 0.08 if int(sig.get("figures") or 0) else 0.0
    return round(min(1.0, q), 3)


def from_text(text: str, headings: list[str], kind: str) -> float:
    """Quality of a page kept before signals existed (text only)."""
    return quality({"words": len(text.split()), "sections": len(headings)}, kind)


# what ties a page to its date: a version, a year, news, a release
_DATED = re.compile(
    r"\b(?:19|20)\d\d\b|\bv?\d+\.\d+|\b(?:announc\w*|introduc(?:es|ing)|releas\w*|"
    r"launch\w*|now (?:available|supports?|open)|coming (?:soon|to)|preview|beta|"
    r"what'?s new|news(?:letter)?|weekly|monthly|roundup|recap|digest|changelog|"
    r"roadmap|updates?|upgrad\w*|deprecat\w*|state of|trends?|survey|this week)\b",
    re.I,
)
_DATED_PATH = re.compile(r"/(?:news|press|releases?|changelog|announcements?)/", re.I)


def dated(url: str, title: str) -> bool:
    """News, a release or a page bound to a version loses value with age; a
    lasting idea does not ("Graceful behavior at capacity", 2023, was hidden
    for its age alone)."""
    path = urllib.parse.urlsplit(url).path
    return bool(_DATED.search(title or "") or _DATED_PATH.search(path))


def freshness(pub: str, half_life: int, today: dt.date | None = None) -> float:
    """Share of value left (1.0 = new or ageless); unknown dates count as new."""
    if not half_life or not pub:
        return 1.0
    try:
        age = ((today or clock.today()) - dt.date.fromisoformat(pub[:10])).days
    except ValueError:
        return 1.0
    return 1.0 if age <= 0 else float(0.5 ** (age / half_life))

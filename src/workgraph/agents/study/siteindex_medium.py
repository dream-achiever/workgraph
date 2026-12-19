# SPDX-License-Identifier: Apache-2.0
"""Medium-hosted blogs read through their public RSS feed (ADR-0077 §39).

Medium answers automated page reads with a Cloudflare 403, on medium.com and on
its custom domains alike (netflixtechblog.com, tech.instacart.com,
blog.flipkart.tech, itnext.io ...), so whole engineering blogs were stored as
``blocked``. The same host serves ``/feed`` (and ``/feed/tagged/<tag>``) without
a block: the latest ten posts with their full text. A blocked page of such a
blog is read from that feed; a listing page becomes the feed's post links, so
the crawl queues the posts. A post too old to be in the feed still goes to the
Internet Archive, as before.

A publication's front page on medium.com is not blocked: it answers with the
app's empty shell (title "Medium", links only to ``/followers`` and
``/subpage/...``), so it was stored as read and no post was ever queued
(2026-12-13). ``instead_of_shell`` reads such a page from the feed too, and
``requeue_shells`` reads the shells stored before that once more.
"""

from __future__ import annotations

import html
import re
import sqlite3
import urllib.error
import urllib.parse
from collections.abc import Callable

from workgraph import report
from workgraph.agents.study.siteindex_extract import Extract, extract
from workgraph.agents.study.siteindex_refresh import VIA as REREAD

Fetch = Callable[[str], bytes]

_ITEM = re.compile(r"<item>(.*?)</item>", re.S)
_TAG = re.compile(r"/tagged/([\w-]+)")
# a Medium post URL ends in "-<hex id>" (8 to 12 hex digits)
_POST_ID = re.compile(r"-([0-9a-f]{8,12})/?$")


def _cdata(item: str, tag: str) -> str:
    m = re.search(rf"<{tag}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>", item, re.S)
    return m.group(1).strip() if m else ""


def feed_url(url: str) -> str:
    """The Medium feed that would list ``url`` ('' when there is none)."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower()
    if not host:
        return ""
    segs = [s for s in p.path.split("/") if s]
    tag = _TAG.search(p.path)
    if host in ("medium.com", "www.medium.com"):
        if not segs or segs[0] in ("feed", "tag", "m", "p", "search"):
            return ""
        base = f"https://medium.com/feed/{segs[0]}"
        return f"{base}/tagged/{tag.group(1)}" if tag else base
    base = f"https://{host}/feed"
    return f"{base}/tagged/{tag.group(1)}" if tag else base


def post_id(url: str) -> str:
    path = urllib.parse.urlsplit(url).path
    m = _POST_ID.search(path)
    return m.group(1) if m else ""


def _listing(url: str) -> bool:
    """The blog's home (or a publication's on medium.com) or a tag page: the
    pages its feed lists. Other paths (guessed /docs, /course) are not."""
    p = urllib.parse.urlsplit(url)
    segs = [s for s in p.path.split("/") if s]
    if p.netloc.lower() in ("medium.com", "www.medium.com"):
        segs = segs[1:]
    return not segs or (len(segs) == 2 and segs[0] == "tagged")


def _on_medium(url: str) -> bool:
    return urllib.parse.urlsplit(url).netloc.lower() in ("medium.com", "www.medium.com")


def is_shell(url: str, ex: Extract) -> bool:
    """A Medium blog's front or tag page read as the app's empty shell: no
    link to any post. On medium.com always checked; on a custom domain only
    when the page calls itself just "Medium"."""
    if not (_on_medium(url) or ex.title.strip() == "Medium"):
        return False
    if not feed_url(url) or not _listing(url):
        return False
    # Medium's own footer links its posts (press kit, jobs): only a post of
    # this blog (same publication, or same custom domain) counts
    blog = _blog_key(url)
    return not any(
        post_id(u) and _blog_key(u) == blog for u, _ in [*ex.links, *ex.outline]
    )


def _blog_key(url: str) -> str:
    """The blog a page belongs to: ``medium.com/<publication>`` or the host."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    if host == "medium.com":
        segs = [s for s in p.path.split("/") if s]
        return f"{host}/{segs[0].lower()}" if segs else host
    return host


SHELLS_META = "medium_shell_reread"  # day the stored shells were queued again


def requeue_shells(con: sqlite3.Connection, day: str) -> int:
    """Once per index: medium.com front and tag pages stored without a link
    to any post of their own blog (the empty shell, whatever its title) are
    read again (as a re-read, so the 30-day freshness does not skip them),
    now through the feed. Returns pages queued."""
    from workgraph.agents.study import siteindex_store as store

    if store.get_meta(con, SHELLS_META):
        return 0
    n = 0
    rows = con.execute(
        "SELECT url, title FROM pages WHERE status='ok' AND url LIKE '%medium.com/%'"
    ).fetchall()
    for url, title in rows:
        if not (_on_medium(url) and _listing(url)):
            continue
        links = [
            (str(d)[2:], "")
            for (d,) in con.execute("SELECT dst FROM edges WHERE src=?", (f"p:{url}",))
        ]
        if is_shell(url, Extract(url=url, title=title or "", links=links)):
            store.enqueue(con, url, 0, 2.5, REREAD)
            n += 1
    store.set_meta(con, SHELLS_META, day)
    return n


def _clean(link: str) -> str:
    """A feed link without its ``?source=rss...`` tracking query."""
    p = urllib.parse.urlsplit(link)
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))


class Feeds:
    """Medium feeds fetched once per crawl run (None = not a Medium feed)."""

    def __init__(self, get: Fetch) -> None:
        self.get = get
        self.cache: dict[str, list[tuple[str, str, str, str]] | None] = {}
        self.names: dict[str, str] = {}  # feed -> the blog's own name
        self.read_ok = 0

    def items(self, feed: str) -> list[tuple[str, str, str, str]] | None:
        """(link, id, title, html) of each post, or None when ``feed`` is not
        a Medium feed (not found, blocked, another platform)."""
        if feed in self.cache:
            return self.cache[feed]
        out: list[tuple[str, str, str, str]] | None = None
        try:
            xml = self.get(feed).decode("utf-8", errors="replace")
        except Exception as exc:  # no feed here: the caller tries the archive
            report.exception("study-sites", "items", exc, expected=report.READ_ERRORS)
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()  # never leave the answer's body open
            xml = ""
        if "<generator>Medium</generator>" in xml:
            out = []
            head = xml.split("<item>", 1)[0]
            name = html.unescape(_cdata(head, "title"))
            self.names[feed] = re.sub(r"\s+-\s+Medium$", "", name)
            for item in _ITEM.findall(xml):
                link = _clean(html.unescape(_cdata(item, "link")))
                guid = _cdata(item, "guid")
                pid = guid.rsplit("/", 1)[-1] if "/p/" in guid else post_id(link)
                body = _cdata(item, "content:encoded")
                if link and body:
                    out.append((link, pid, _cdata(item, "title"), body))
        self.cache[feed] = out
        return out

    def instead_of_shell(self, url: str, ex: Extract) -> Extract | None:
        """The feed's post list for a page read as Medium's empty shell, or
        None (a real page, or no feed: the shell stays as read)."""
        return self.read(url) if is_shell(url, ex) else None

    def read(self, url: str) -> Extract | None:
        """``url`` read from its blog's Medium feed, or None (not Medium, or a
        post no longer in the latest posts)."""
        feed = feed_url(url)
        items = self.items(feed) if feed else None
        if not items:
            return None
        pid = post_id(url)
        if pid:
            for _link, iid, title, body in items:
                if iid == pid:
                    page = (
                        f"<html><head><title>{html.escape(title)}</title></head>"
                        f"<body><article><h1>{html.escape(title)}</h1>{body}"
                        "</article></body></html>"
                    )
                    ex = extract(url, page)
                    self.read_ok += 1
                    return ex
            return None  # an older post: the archive may have it
        if not _listing(url):
            return None  # a page that is not a post (or a guessed path)
        # the blog's home or a tag page: the feed's posts are its links
        links = "".join(
            f'<li><a href="{html.escape(link)}">{html.escape(title)}</a></li>'
            for link, _, title, _ in items
        )
        name = html.escape(f"Latest posts: {self.names.get(feed) or feed}")
        page = (
            f"<html><head><title>{name}</title></head><body><main><ul>"
            f"{links}</ul></main></body></html>"
        )
        ex = extract(url, page)
        self.read_ok += 1
        return ex

# SPDX-License-Identifier: Apache-2.0
"""Learning sites hiding in your browser bookmarks (``study sites bookmarks``).

Years of bookmarks hold the blogs and interview-prep sites you once found
useful and then forgot. This reads the ``Bookmarks`` file of every Chromium
browser profile (Chrome, Brave, Edge, Arc, Chromium), groups the bookmarks by
site, and scores each site against the catalog's fields (databases, llm,
system-design, ...) using the bookmark titles, folder names and URL words.
Sites you already use, sites in the built-in catalog and big general platforms
are left out. ``--check`` then confirms each suggestion gives at least one
readable article, and ``--add`` puts the ones that do into your sites.

Everything is read on this Mac; nothing about your bookmarks is saved or
sent anywhere, except the fetches of the suggested sites when you check them.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import report
from workgraph.agents.study.core import signin
from workgraph.agents.study.feeds import UA, Fetch
from workgraph.agents.study.learnsites import sites

MIN_HITS = 2  # field words a site's bookmarks must contain
READABLE = 1500  # characters of article text that count as readable
TRIES = 5  # pages tried per site before giving up
# General platforms: a bookmark there says nothing about the host as a site.
PLATFORMS = {
    "google.com", "docs.google.com", "drive.google.com", "mail.google.com",
    "youtube.com", "github.com", "gitlab.com", "bitbucket.org", "linkedin.com",
    "facebook.com", "twitter.com", "x.com", "reddit.com", "amazon.com",
    "stackoverflow.com", "notion.so", "chatgpt.com", "claude.ai",
    "atlassian.net", "slack.com", "zoom.us", "web.whatsapp.com", "instagram.com",
}  # fmt: skip
BRANDS = ("google", "amazon", "youtube", "bing", "yahoo", "microsoft", "apple")
# Hosts that are a company's internal tools, not public learning sites.
INTERNAL = {
    "wiki", "jira", "confluence", "intranet", "sso", "login", "auth", "git",
    "gitlab", "jenkins", "grafana", "kibana", "portal", "vpn", "mail", "outlook",
}  # fmt: skip
BOILERPLATE = {
    "index", "about", "contact", "privacy", "privacy-policy", "terms",
    "terms-of-service", "terms_and_conditions", "terms-and-conditions", "legal",
    "cookies", "cookie-policy", "careers", "jobs", "pricing", "login", "signup",
    "faq", "help", "support", "imprint", "impressum", "disclaimer", "sitemap",
}  # fmt: skip
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#-]+")


@dataclass
class Suggestion:
    host: str
    url: str  # scheme://host/
    paths: list[str]
    fields: dict[str, int]
    bookmarks: int
    titles: list[str] = field(default_factory=list)
    readable: str = ""  # the article that proved it readable, after a check

    @property
    def score(self) -> int:
        return sum(self.fields.values())

    def row(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "paths": self.paths,
            "topics": sorted(self.fields, key=lambda f: -self.fields[f]),
            "bookmarks": self.bookmarks,
            **({"readable": self.readable} if self.readable else {}),
        }


def files(home: Path, profile: str = "") -> list[tuple[str, Path]]:
    """``(browser, Bookmarks file)`` of every Chromium profile, or only
    ``profile`` (a folder such as ``Default``, or the signed-in email)."""
    out = []
    for browser, rel in signin.BROWSERS.items():
        root = home / rel
        if not root.is_dir():
            continue
        for folder, who in signin._profiles(root).items():
            if profile and profile.lower() not in (folder.lower(), who.lower()):
                continue
            f = root / folder / "Bookmarks"
            if f.is_file():
                out.append((browser, f))
    return out


def read(path: Path) -> list[tuple[str, str, str]]:
    """``(title, url, folder path)`` of every bookmark in one file."""
    try:
        roots = json.loads(path.read_text(encoding="utf-8")).get("roots") or {}
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return []

    def walk(node: Any, folder: str) -> Iterator[tuple[str, str, str]]:
        if not isinstance(node, dict):
            return
        if node.get("type") == "url" and node.get("url"):
            yield str(node.get("name") or ""), str(node["url"]), folder
        for child in node.get("children") or []:
            name = str(node.get("name") or "") if node.get("type") == "folder" else ""
            yield from walk(child, f"{folder}/{name}".strip("/") if name else folder)

    return [b for r in roots.values() for b in walk(r, "")]


def _skip(host: str) -> bool:
    if not host or "." not in host or host.startswith(("localhost", "127.", "10.")):
        return True
    if re.fullmatch(r"[\d.:]+", host):
        return True
    if host.split(".")[0] in INTERNAL:  # a company's wiki, Jira, Git, SSO
        return True
    if any(f".{brand}." in f".{host}" for brand in BRANDS):  # google.co.in, ...
        return True
    return host in PLATFORMS or any(host.endswith("." + p) for p in PLATFORMS)


def _common_path(urls: list[str]) -> list[str]:
    """``["/blog/"]`` when most bookmarks sit under one first path segment."""
    firsts: Counter[str] = Counter()
    for u in urls:
        seg = urllib.parse.urlsplit(u).path.strip("/").split("/")[0]
        firsts[seg] += 1
    seg, n = firsts.most_common(1)[0]
    return [f"/{seg}/"] if seg and n >= max(2, 0.6 * len(urls)) else []


def suggest(
    bookmarks: list[tuple[str, str, str]],
    table: dict[str, set[str]],
    skip_hosts: set[str],
    min_hits: int = MIN_HITS,
) -> list[Suggestion]:
    """Sites among ``bookmarks`` that fit a field, best first."""
    from workgraph.agents.study.learnsites import sites_catalog

    by_host: dict[str, list[tuple[str, str, str]]] = {}
    scheme: dict[str, str] = {}
    for title, url, folder in bookmarks:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https"):
            continue
        host = sites.host_of(url)
        if _skip(host) or host in skip_hosts:
            continue
        by_host.setdefault(host, []).append((title, url, folder))
        scheme.setdefault(host, f"{parts.scheme}://{parts.netloc}/")
    out = []
    for host, rows in by_host.items():
        words = []
        for title, url, folder in rows:
            path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
            words += [title, folder, " ".join(_WORD.findall(path.replace("-", " ")))]
        hits = sites_catalog.fields_of(" ".join(words), table)
        if sum(hits.values()) < min_hits:
            continue
        out.append(
            Suggestion(
                host=host,
                url=scheme[host],
                paths=_common_path([u for _, u, _ in rows]),
                fields=hits,
                bookmarks=len(rows),
                titles=sorted({t for t, _, _ in rows if t})[:3],
            )
        )
    out.sort(key=lambda s: (-s.score, -s.bookmarks, s.host))
    return out


def article_like(url: str, under: list[str]) -> bool:
    """A page that can be an article: not the home, a section index or a
    legal/about page, and named by a slug (``/blog/how-raft-works``)."""
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    if not path or path in {p.rstrip("/") for p in under}:
        return False
    last = path.rsplit("/", 1)[-1].lower().removesuffix(".html")
    if last in BOILERPLATE:
        return False
    return "-" in last or "_" in last or path.count("/") >= 3


def readable(s: Suggestion, get: Fetch, pause: float = 1.0) -> str:
    """The first article of ``s`` with ``READABLE`` characters of text, or ""."""
    site = {"url": s.url, "paths": s.paths, "tier": "expert", "kind": "sitemap"}
    try:
        rp, urls, _ = sites.listing(site, get)
    except report.READ_ERRORS:  # a) the site's list cannot be read
        return ""
    except Exception:  # c) anything else: recorded
        report.exception("study-sites", "list a suggested site's pages")
        return ""
    tried = 0
    for u in sorted(urls, key=lambda k: urls[k] or "", reverse=True):
        if not article_like(u, s.paths) or not rp.can_fetch(UA, u):
            continue
        tried += 1
        try:
            _, text = sites.page_text(get(u).decode("utf-8", errors="replace"))
        except Exception:
            report.exception("study-sites", "readable", expected=report.READ_ERRORS)
            text = ""
        if len(text) >= READABLE:
            return u
        if tried >= TRIES:
            break
        if pause:
            time.sleep(pause)
    return ""


def check_all(
    found: list[Suggestion],
    get: Fetch,
    workers: int = 6,
    log: Callable[[str], None] = lambda m: None,
) -> list[Suggestion]:
    """Set ``readable`` on each suggestion, several sites at once (one fetch at
    a time per site); the readable ones, in their original order."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    with ThreadPoolExecutor(max(1, workers)) as pool:
        jobs = {pool.submit(readable, s, get): s for s in found}
        for job in as_completed(jobs):
            s = jobs[job]
            s.readable = job.result()
            ok = "readable" if s.readable else "no readable article"
            log(f"sites bookmarks: {s.host}: {ok}")
    return [s for s in found if s.readable]

# SPDX-License-Identifier: Apache-2.0
"""Read the learning-site catalog for one concept, on demand (ADR-0077 §26).

Syncing all ~200 catalog sites in full would take hours and fill the disk with
pages no concept ever needs. Instead, for the day's concept:

1. the concept and the role's focus are put into fields (``[[field]]`` words
   in ``sites-catalog.toml``: "B-tree index" -> databases);
2. the page lists (sitemap, feed, index links) of that field's catalog sites
   are read and kept for ``LISTING_DAYS`` (``sites/listings/<host>.json``);
   lists kept from earlier days are searched too, whatever their field;
3. the pages whose address names the concept are fetched (robots.txt
   respected, a few per site) and saved in the library like a synced site's;
4. when fewer than ``ENOUGH`` saved pages fit the concept, the links those
   pages make to *other* sites are followed: what an expert cites is how
   more good sites are found. Such a site is recorded (``via: linked``) and
   shown by ``study sites list``, so you can add it for good.

``sites.matching`` then grounds the answers, the primer, the key points and
the diagrams on all of them ([R1] ...). Only public pages are read.
"""

from __future__ import annotations

import datetime as dt
import re
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock as _clock
from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, write_json
from workgraph.agents.study.feeds import UA, Fetch, fetch
from workgraph.agents.study.learnsites import sites
from workgraph.agents.study.learnsites import sites_catalog as cat
from workgraph.agents.study.notes import kb

Log = Callable[[str], None]
LISTING_DAYS = 14  # a site's page list is read again after this long
CONCEPT_DAYS = 14  # a concept is looked up again after this long
FIELD_SITES = 12  # catalog sites of the concept's fields considered per concept
NEW_LISTINGS = 8  # page lists fetched per lookup (more come on later days)
MAX_PAGES = 8  # pages fetched per lookup
PER_SITE = 2  # from one site, so one prolific blog does not crowd out the rest
LINKED_PAGES = 4  # pages from new sites the good pages link to
ENOUGH = sites.MATCH_K  # saved pages that fit: no need to look further
MAX_SECONDS = 150.0
PAUSE_S = 0.3
LINKED_TIER = "reference"  # a site found through a link is trusted a bit less
# hosts whose pages are not articles (social, video, shops, link shorteners)
# or are read another way (Wikipedia: refs.py)
_SKIP_HOST = re.compile(
    r"(^|\.)(twitter\.com|x\.com|t\.co|facebook\.com|instagram\.com|linkedin\.com|"
    r"youtube\.com|youtu\.be|tiktok\.com|reddit\.com|news\.ycombinator\.com|"
    r"amazon\.[a-z.]+|goodreads\.com|wikipedia\.org|wikimedia\.org|"
    r"web\.archive\.org|bit\.ly|discord\.(gg|com)|patreon\.com|"
    r"buymeacoffee\.com|mastodon\.social|bsky\.app|threads\.net)$",
    re.I,
)


_FILE = re.compile(r"(/index)?\.(html?|php|aspx?|md)$|/index/?$")
RARE_SHARE = 0.005  # a word in at most this share of addresses is distinctive


def _has(word: str, text: str) -> bool:
    """``word`` as a whole word or its plural ("leader" not in "leadership")."""
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(s|es)?(?![a-z0-9])", text))


def rare_word(words: list[str], slugs: list[str]) -> str:
    """The concept's most distinctive word over these addresses ("b-tree" in
    "B-tree index"): the one in the fewest of them, at least 4 letters, and
    rare. When that word is in none ("raft"), "": a page must then match
    two words, not just a common one ("leader")."""
    if len(words) < 2 or not slugs:
        return ""
    limit = max(3, int(len(slugs) * RARE_SHARE))
    df = {w: sum(1 for s in slugs if _has(w, s)) for w in words if len(w) >= 4}
    if not df:
        return ""
    n, word = min((n, w) for w, n in df.items())
    return word if 0 < n <= limit else ""


def _named_host(host: str) -> bool:
    """A link's host is a public-looking name, not an IP or a local name.
    ``feeds.fetch`` also refuses any host that resolves to a non-public
    address, on every redirect; this keeps a fake ``get`` safe too."""
    import ipaddress

    name = host.split(":", 1)[0].strip("[]").lower()
    try:
        ipaddress.ip_address(name)
        return False
    except ValueError:
        pass
    return "." in name and not name.endswith((".local", ".localhost", ".internal"))


def listings_dir(paths: HubPaths) -> Path:
    return sites.library_dir(paths) / "listings"


def slug_words(url: str) -> str:
    """The words in a page's address (``/blog/b-tree`` -> ``blog b tree``)."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path).lower()
    path = _FILE.sub("", path)  # "/a/index.html" -> "/a/": not the word "index"
    # hyphens stay ("b-tree" is a concept word); "-" between words still
    # separates them for the whole-word match in ``kb.lexical``
    return " ".join(re.findall(r"[a-z0-9+#-]+", path))


def url_score(words: list[str], url: str, text: str = "") -> float:
    """0..1: share of the concept's words in the address (and a link's text)."""
    hay = f"{slug_words(url)} {text.lower()}"
    return sum(_has(w, hay) for w in words) / len(words) if words else 0.0


def fits(words: list[str], url: str, rare: str = "", text: str = "") -> bool:
    """Two of the concept's words (all of a one-word concept), or its rare one."""
    hay = f"{slug_words(url)} {text.lower()}"
    hits = sum(_has(w, hay) for w in words)
    return hits >= min(2, len(words)) or bool(rare and _has(rare, hay))


def field_scores(
    concept: str, focus: str, table: dict[str, set[str]]
) -> dict[str, int]:
    """Field -> weight: the concept's own words count twice the focus's."""
    out: dict[str, int] = {}
    for f, n in cat.fields_of(concept, table).items():
        out[f] = out.get(f, 0) + 2 * n
    for f, n in cat.fields_of(focus, table).items():
        out[f] = out.get(f, 0) + n
    return out


def candidates(
    rows: list[dict[str, Any]], fields: dict[str, int], skip: set[str]
) -> list[dict[str, Any]]:
    """Catalog sites of the concept's fields, best fit first (catalog order
    among equals); sites in ``skip`` (already synced in full) left out."""
    scored = []
    for i, row in enumerate(rows):
        if sites.host_of(row["url"]) in skip:
            continue
        s = sum(fields.get(t, 0) for t in row["topics"])
        if s:
            scored.append((-s, i, row))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [r for _, _, r in scored[:FIELD_SITES]]


def _listing_file(paths: HubPaths, host: str) -> Path:
    return listings_dir(paths) / f"{re.sub(r'[^a-z0-9.-]', '_', host)}.json"


def cached_listing(paths: HubPaths, host: str, today: dt.date) -> dict[str, str] | None:
    data = read_obj(_listing_file(paths, host))
    try:
        age = (today - dt.date.fromisoformat(str(data.get("fetched")))).days
    except ValueError:
        return None
    urls = data.get("urls")
    if age >= LISTING_DAYS or not isinstance(urls, dict):
        return None
    return {str(u): str(d) for u, d in urls.items()}


def _save_listing(
    paths: HubPaths, host: str, urls: dict[str, str], today: dt.date
) -> None:
    write_json(_listing_file(paths, host), {"fetched": today.isoformat(), "urls": urls})


def fresh_listings(paths: HubPaths, today: dt.date) -> list[str]:
    """Hosts whose page list is still fresh (searched whatever their field)."""
    out = []
    for f in sorted(listings_dir(paths).glob("*.json")):
        host = f.stem
        if cached_listing(paths, host, today) is not None:
            out.append(host)
    return out


def _register(
    paths: HubPaths, host: str, via: str, tier: str, today: dt.date, source: str = ""
) -> None:
    data = read_obj(sites.lookup_path(paths))
    raw = data.get("hosts")
    hosts: dict[str, Any] = raw if isinstance(raw, dict) else {}
    old = hosts.get(host)
    row: dict[str, Any] = old if isinstance(old, dict) else {}
    row = {
        "via": row.get("via") or via,
        "tier": row.get("tier") or tier,
        "first": row.get("first") or today.isoformat(),
        "pages": int(row.get("pages") or 0) + 1,
        **({"from": row.get("from") or source} if (row.get("from") or source) else {}),
    }
    hosts[host] = row
    data["hosts"] = hosts
    write_json(sites.lookup_path(paths), data)


def _concept_key(concept: str) -> str:
    return " ".join(kb.terms(concept)) or concept.strip().lower()


def looked_up(paths: HubPaths, concept: str, today: dt.date) -> bool:
    """The concept was looked up in the last ``CONCEPT_DAYS`` days."""
    seen = read_obj(sites.lookup_path(paths)).get("concepts")
    last = seen.get(_concept_key(concept)) if isinstance(seen, dict) else None
    try:
        return (today - dt.date.fromisoformat(str(last))).days < CONCEPT_DAYS
    except ValueError:
        return False


def _mark(paths: HubPaths, concept: str, today: dt.date) -> None:
    data = read_obj(sites.lookup_path(paths))
    raw = data.get("concepts")
    seen: dict[str, Any] = raw if isinstance(raw, dict) else {}
    seen[_concept_key(concept)] = today.isoformat()
    data["concepts"] = dict(list(seen.items())[-500:])  # bounded
    write_json(sites.lookup_path(paths), data)


class _Run:
    """One lookup: its fetch, clock, robots per host and what it read."""

    def __init__(
        self,
        paths: HubPaths,
        get: Fetch,
        log: Log,
        today: dt.date,
        clock: Callable[[], float],
        max_seconds: float,
        pause: float,
    ) -> None:
        self.paths, self.get, self.log, self.today = paths, get, log, today
        self.clock, self.started, self.max_seconds = clock, clock(), max_seconds
        self.pause = pause
        self.robots: dict[str, sites.Robots] = {}
        self.failed_hosts = 0
        self.read: list[str] = []
        self.linked: list[str] = []
        self.listed = 0
        self.resolves: Callable[[str], bool] = lambda h: sites._resolves(h)

    def out_of_time(self) -> bool:
        return bool(self.max_seconds) and self.clock() - self.started > self.max_seconds

    def deadline(self) -> float:
        """The limit as a ``time.monotonic()`` value for ``sites.listing`` (0 =
        none). A test clock is not monotonic time: then no deadline, as before."""
        if not self.max_seconds or self.clock is not time.monotonic:
            return 0.0
        return self.started + self.max_seconds

    def offline(self) -> bool:
        return self.failed_hosts >= sites.OFFLINE_AFTER

    def allowed(self, url: str) -> bool:
        host = sites.host_of(url)
        if host not in self.robots:
            parts = urllib.parse.urlsplit(url)
            self.robots[host], _ = sites._robots(
                f"{parts.scheme}://{parts.netloc}/", self.get
            )
        return self.robots[host].can_fetch(UA, url)

    def page(self, url: str, site: dict[str, Any], via: str, source: str = "") -> bool:
        """Fetch, check and save one page; True when it was kept."""
        if sites._file(self.paths, url).exists():
            return False
        if not self.resolves(sites.host_of(url)):
            self.failed_hosts += 1
            return False
        try:
            if not self.allowed(url):
                return False
            raw = self.get(url).decode("utf-8", errors="replace")
            self.failed_hosts = 0
        except Exception as exc:
            report.exception("study-sites", "page", exc, expected=report.READ_ERRORS)
            if isinstance(exc, OSError):
                self.failed_hosts += 1
            self.log(f"sites lookup: {url}: {type(exc).__name__}: {str(exc)[:80]}")
            return False
        finally:
            if self.pause:
                time.sleep(self.pause)
        title, text = sites.page_text(raw)
        if len(text) < sites.MIN_CHARS:
            return False
        sites._save(
            self.paths, site, self.today, url, title, "", text,
            sites.out_links(raw, url),
        )  # fmt: skip
        _register(self.paths, sites.host_of(url), via, site["tier"], self.today, source)
        return True


def _catalog_pages(
    run: _Run, words: list[str], rows: list[dict[str, Any]], max_pages: int
) -> None:
    """Fetch the catalog pages whose address names the concept."""
    by_host = {sites.host_of(r["url"]): r for r in rows}
    listed: list[tuple[str, dict[str, Any]]] = []
    for host, row in by_host.items():
        urls = cached_listing(run.paths, host, run.today)
        if urls is None:
            if run.listed >= NEW_LISTINGS or run.out_of_time() or run.offline():
                continue
            if not run.resolves(host):
                run.failed_hosts += 1
                run.log(f"sites lookup: {host}: cannot resolve")
                continue
            run.listed += 1
            try:  # the lookup's own limit bounds a huge sitemap index too
                _, urls, _ = sites.listing(row, run.get, run.log, run.deadline())
                run.failed_hosts = 0
            except Exception as exc:  # one site down: the others still count
                report.exception(
                    "study-sites",
                    "_catalog_pages",
                    exc,
                    handled=report.Handled.ISOLATE,
                    expected=report.READ_ERRORS,
                )
                run.failed_hosts += isinstance(exc, OSError)
                run.log(f"sites lookup: {host}: no page list ({exc})")
                continue
            if not run.out_of_time():  # a list cut short is not kept for 14 days
                _save_listing(run.paths, host, urls, run.today)
        listed += [(u, row) for u in urls]
    slugs = {u: slug_words(u) for u, _ in listed}
    rare = rare_word(words, list(slugs.values()))
    found: list[tuple[float, int, str, dict[str, Any]]] = []
    for order, (url, row) in enumerate(listed):
        if fits(words, url, rare):  # best share of the concept's words first
            found.append((-url_score(words, url), order, url, row))
    found.sort(key=lambda x: (x[0], x[1]))
    per: dict[str, int] = {}
    for _, _, url, row in found:
        if len(run.read) >= max_pages or run.out_of_time() or run.offline():
            break
        host = sites.host_of(url)
        if per.get(host, 0) >= PER_SITE:
            continue
        if run.page(url, row, "catalog"):
            per[host] = per.get(host, 0) + 1
            run.read.append(url)


def _linked_pages(run: _Run, words: list[str], concept: str) -> None:
    """Pages on other sites that the pages fitting the concept link to."""
    fitting = [p for _, p in sites.matching(run.paths, concept, k=10)]
    known = {sites.host_of(s["url"]) for s in sites.load(run.paths)}
    links: list[tuple[float, int, str, str]] = []
    order = 0
    for page in fitting:
        for link in page.get("links") or []:
            if not isinstance(link, dict):
                continue
            url, text = str(link.get("url") or ""), str(link.get("text") or "")
            host = sites.host_of(url)
            if not host or not _named_host(host) or _SKIP_HOST.search(host):
                continue
            if host in known:
                continue
            if fits(words, url, "", text):
                links.append((-url_score(words, url, text), order, url, page["url"]))
                order += 1
    links.sort(key=lambda x: (x[0], x[1]))
    hosts: set[str] = set()
    for _, _, url, source in links:
        if len(run.linked) >= LINKED_PAGES or run.out_of_time() or run.offline():
            break
        host = sites.host_of(url)
        if host in hosts:
            continue
        parts = urllib.parse.urlsplit(url)
        site = {
            "url": f"{parts.scheme}://{parts.netloc}/",
            "paths": [],
            "tier": LINKED_TIER,
        }
        if run.page(url, site, "linked", source):
            hosts.add(host)
            run.linked.append(url)


def lookup(
    paths: HubPaths,
    concept: str,
    focus: str = "",
    get: Fetch | None = None,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    force: bool = False,
    max_pages: int = MAX_PAGES,
    max_seconds: float = MAX_SECONDS,
    pause: float = PAUSE_S,
    clock: Callable[[], float] = time.monotonic,
    rows: list[dict[str, Any]] | None = None,
    table: dict[str, set[str]] | None = None,
    resolves: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Read the catalog (and the sites it links to) for ``concept``; what
    was read. Skipped when the concept was looked up recently (``force``
    to do it anyway) or enough saved pages already fit it."""
    today = today or _clock.today()
    words = kb.terms(concept)
    out: dict[str, Any] = {"concept": concept, "fields": [], "read": [], "linked": []}
    if not words:
        return {**out, "skipped": "no words to look for"}
    if not force and looked_up(paths, concept, today):
        return {**out, "skipped": f"looked up in the last {CONCEPT_DAYS} days"}
    have = len(sites.matching(paths, concept))
    if not force and have >= ENOUGH:
        _mark(paths, concept, today)
        return {**out, "skipped": f"{have} saved page(s) already fit"}
    rows = cat.load() if rows is None else rows
    table = cat.fields() if table is None else table
    fields = field_scores(concept, focus, table)
    out["fields"] = sorted(fields, key=lambda f: -fields[f])
    configured = {sites.host_of(s["url"]) for s in sites.load(paths)}
    chosen = candidates(rows, fields, configured)
    by_host = {sites.host_of(r["url"]): r for r in rows}
    for host in fresh_listings(paths, today):  # earlier lists cost nothing
        row = by_host.get(host)
        if row is not None and host not in configured and row not in chosen:
            chosen.append(row)
    run = _Run(paths, get or fetch, log, today, clock, max_seconds, pause)
    if resolves is not None:
        run.resolves = resolves
    _catalog_pages(run, words, chosen, max_pages)
    if len(sites.matching(paths, concept)) < ENOUGH and not run.offline():
        _linked_pages(run, words, concept)
    out.update(read=run.read, linked=run.linked, listed=run.listed)
    if run.offline():
        out["stopped"] = "offline"
    elif run.out_of_time():
        out["stopped"] = f"{max_seconds:.0f}-s limit"
    else:
        _mark(paths, concept, today)  # cut short: tried again next run
    log(
        f"sites lookup: {concept!r} fields {', '.join(out['fields'][:4]) or 'none'}; "
        f"{len(chosen)} catalog site(s), {run.listed} new page list(s), "
        f"{len(run.read)} page(s) read, {len(run.linked)} from linked site(s)"
    )
    return out


def found_sites(paths: HubPaths) -> list[tuple[str, dict[str, Any]]]:
    """Hosts read on demand, linked ones first (candidates to add for good)."""
    hosts = sites.lookup_hosts(paths)
    return sorted(hosts.items(), key=lambda kv: (kv[1].get("via") != "linked", kv[0]))

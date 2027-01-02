# SPDX-License-Identifier: Apache-2.0
"""Learning sites you study on, kept as a local library of reference texts.

``~/.agents/study/sites.json`` lists sites (guides, blogs, course pages) the
developer learns from. ``sync`` reads each site's sitemap, keeps the pages
under the chosen ``paths`` that robots.txt allows, and saves their main text
under ``~/.agents/study/sites/<host>/`` (a page is fetched again only when its
``lastmod`` changes). ``matching`` then hands the pages that fit a concept to
``refs.corpus``, so the day's answers are written and checked against them
and cite them like any other reference ([R1] ...). Reading the library needs
no network and no model.

Only public pages are read: a page behind a sign-in gives the sign-in page,
which is too short or off topic and is dropped.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import re
import socket
import time
import urllib.parse
import urllib.robotparser
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from workgraph import clock as _clock
from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub.feeds import UA, Fetch, fetch
from workgraph.agents.hub.feeds import safe_xml as safe_xml
from workgraph.agents.study.config import read_obj, study_dir, write_json
from workgraph.agents.study.core import promo
from workgraph.agents.study.learnsites.sites_listing import THIN_SITEMAP as THIN_SITEMAP
from workgraph.agents.study.learnsites.sites_listing import Log as Log
from workgraph.agents.study.learnsites.sites_listing import Robots as Robots
from workgraph.agents.study.learnsites.sites_listing import _robots as _robots
from workgraph.agents.study.learnsites.sites_listing import host_of as host_of
from workgraph.agents.study.learnsites.sites_listing import listing as listing
from workgraph.agents.study.learnsites.sites_listing import sitemap_urls as sitemap_urls
from workgraph.agents.study.learnsites.sites_listing import wanted as wanted
from workgraph.agents.study.notes import kb

TIERS = ("official", "expert", "reference")
KINDS = ("sitemap", "praxistao")  # how a site is read
SIGNIN = ("none", "cookies")  # cookies: your browser's session, read each sync
MAX_PAGES = 80  # new or changed pages fetched per site per sync (be gentle)
MIN_CHARS = 600  # shorter: a sign-in wall, an index or an empty shell
MAX_CHARS = 120_000
PAUSE_S = 0.5  # between page fetches on one site
# page fetches on one site that fail on the network in a row (timeouts, resets)
# before the site waits for its next sync: 20 timeouts of ~30 s on one site
# held a daily pack for 20 min (2026-12-10); HTTP 429 stops the site at once
NET_FAILS_IN_ROW = 3
AUTO_DAYS = 7  # generate syncs the library when it is older than this
REFETCH_DAYS = 30  # a page with no date (no lastmod) is fetched again after this
MATCH_MIN = 0.5  # concept words in the title (full) or only the text (half)
MATCH_K = 3
BOOKMARK_BOOST = 1.25  # a page you bookmarked beats an equal page you did not


def config_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "sites.json"


def library_dir(paths: HubPaths) -> Path:
    return study_dir(paths) / "sites"


def load(paths: HubPaths) -> list[dict[str, Any]]:
    """The configured sites: ``{url, paths, tier}``; bad rows skipped."""
    out = []
    for row in read_obj(config_path(paths)).get("sites") or []:
        if not isinstance(row, dict) or not host_of(str(row.get("url") or "")):
            continue
        tier = str(row.get("tier") or "expert")
        out.append(
            {
                "url": str(row["url"]),
                "paths": [str(p) for p in row.get("paths") or [] if str(p)],
                "tier": tier if tier in TIERS else "expert",
                "kind": str(row.get("kind") or "sitemap"),
                **({"keychain": str(row["keychain"])} if row.get("keychain") else {}),
                **({"browser_profile": str(row["browser_profile"])}
                   if row.get("browser_profile") else {}),
                **({"courses": [str(c) for c in row["courses"]]}
                   if isinstance(row.get("courses"), list) else {}),
                **({"signin": "cookies"} if row.get("signin") == "cookies" else {}),
                # added from your bookmarks' sections (bookmarks_sites.py)
                **({"source": str(row["source"])} if row.get("source") else {}),
                **({"budget": int(row["budget"])}
                   if str(row.get("budget") or "").isdigit() else {}),
                **({"seeds": [str(u) for u in row["seeds"]][:200]}
                   if isinstance(row.get("seeds"), list) else {}),
            }
        )  # fmt: skip
    return out


def save(paths: HubPaths, sites: list[dict[str, Any]]) -> None:
    data = read_obj(config_path(paths))
    data["sites"] = sites
    write_json(config_path(paths), data)


def removed(paths: HubPaths) -> set[str]:
    """Hosts you removed: the automatic adders (bookmarks) never add them back."""
    rows = read_obj(config_path(paths)).get("removed") or []
    return {str(h) for h in rows if isinstance(h, str) and h}


def _set_removed(paths: HubPaths, hosts: set[str]) -> None:
    data = read_obj(config_path(paths))
    if hosts or data.get("removed"):
        data["removed"] = sorted(hosts)
        write_json(config_path(paths), data)


def add(
    paths: HubPaths,
    url: str,
    under: list[str],
    tier: str,
    kind: str = "sitemap",
    signin: str = "none",
    profile: str = "",
) -> dict[str, Any]:
    parts = urllib.parse.urlsplit(url if "://" in url else f"https://{url}")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"{url!r} is not a web address")
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if signin not in SIGNIN:
        raise ValueError(f"signin must be one of {', '.join(SIGNIN)}")
    if signin == "cookies" and parts.scheme != "https":
        raise ValueError("--signin cookies needs an https:// site")
    site: dict[str, Any] = {
        "url": f"{parts.scheme}://{parts.netloc}/",
        "paths": [p if p.startswith("/") else f"/{p}" for p in under],
        "tier": tier,
        "kind": kind,
        **({"signin": signin} if signin != "none" else {}),
        **({"browser_profile": profile} if profile else {}),
    }
    rest = [s for s in load(paths) if host_of(s["url"]) != host_of(site["url"])]
    save(paths, [*rest, site])
    gone = removed(paths)
    if host_of(site["url"]) in gone:  # added again by you: no longer removed
        _set_removed(paths, gone - {host_of(site["url"])})
    return site


def remove(paths: HubPaths, url: str) -> bool:
    host = host_of(url if "://" in url else f"https://{url}")
    sites = load(paths)
    kept = [s for s in sites if host_of(s["url"]) != host]
    save(paths, kept)
    if len(kept) != len(sites):
        _set_removed(paths, removed(paths) | {host})
    looked = lookup_hosts(paths)
    if host in looked:  # read on demand: stop that too
        del looked[host]
        write_json(lookup_path(paths), {"hosts": looked})
        return True
    return len(kept) != len(sites)


# --------------------------------------------------------------------- pages
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_MAIN = re.compile(r"<(main|article)\b.*?</\1>", re.S | re.I)
_CHROME = re.compile(r"<(nav|header|footer|aside|form)\b.*?</\1>", re.S | re.I)
_BODY = re.compile(r"<body\b.*?(?:</body>|\Z)", re.S | re.I)
# the first <main>/<article> is a headline card, not the post (antirez.com:
# `<article>` holds only the title, the post sits in a later element): when it
# reads under THIN_MAIN characters and the body holds MAIN_SHARE times more,
# the largest such element is used, else the body (2026-12-20)
THIN_MAIN = 400
MAIN_SHARE = 3


def _main_html(raw: str) -> str:
    """The HTML holding the page's text: its first ``<main>``/``<article>``,
    unless that is a thin card beside a much longer body."""
    body = _MAIN.search(raw)
    if body is None:
        return raw

    def size(html: str) -> int:
        return len(" ".join(kb.html_to_text(_CHROME.sub(" ", html)).split()))

    first = body.group(0)
    if size(first) >= THIN_MAIN:
        return first
    whole = _BODY.search(raw)
    page = whole.group(0) if whole else raw
    if size(page) < MAIN_SHARE * max(size(first), 1) or size(page) < THIN_MAIN:
        return first
    best = max((m.group(0) for m in _MAIN.finditer(raw)), key=size)
    return best if size(best) >= THIN_MAIN else page


def page_text(raw: str) -> tuple[str, str]:
    """(title, main text) of an HTML page: ``<main>``/``<article>`` when there
    is one, without navigation, header, footer, forms, ad and promo boxes and
    marketing lines (``siteindex_ads``; a page that is half ads keeps its
    text: the review judges a marketing page)."""
    from workgraph.agents.study.core import ads

    m = _TITLE.search(raw)
    title = " ".join(kb.html_to_text(m.group(1)).split()) if m else ""
    html = _CHROME.sub(" ", _main_html(raw))

    def tidy(t: str) -> str:
        t = re.sub(r"[ \t]+", " ", t)
        return re.sub(r"\n\s*\n+", "\n\n", t).strip()

    whole = tidy(kb.html_to_text(html))
    text = tidy(kb.html_to_text(html, drop_ads=True))
    if len(text) < ads.KEEP_SHARE * len(whole):
        text = whole  # an ad word on the page's own wrapper: keep the page
    return title, ads.drop_lines(text)[:MAX_CHARS]


def _file(paths: HubPaths, url: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", urllib.parse.urlsplit(url).path.lower())
    slug = slug.strip("-")[:70] or "index"
    digest = hashlib.sha1(url.encode()).hexdigest()[:8]
    return library_dir(paths) / host_of(url) / f"{slug}-{digest}.json"


def _rate_limited(paths: HubPaths, url: str, today: dt.date, log: Log) -> None:
    """HTTP 429: pause the host for the rest of the day (``site_pause``)."""
    from workgraph.agents.study.core import site_pause

    now = dt.datetime.combine(today, _clock.local().time())
    site_pause.pause(paths, host_of(url), 1, "HTTP 429", now)
    log(f"sites: {host_of(url)}: rate limited; skipped for the rest of today")


def sync_site(
    paths: HubPaths,
    site: dict[str, Any],
    get: Fetch = fetch,
    log: Log = lambda m: None,
    max_pages: int = MAX_PAGES,
    pause: float = PAUSE_S,
    today: dt.date | None = None,
    deadline: float = 0.0,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """Fetch the site's new or changed pages; counts of what happened.

    ``deadline`` (a ``clock()`` value): no page fetch starts after it, so one
    slow site cannot hold the run past its limit (css-tricks.com held a
    daily pack 30 min, 2026-12-10). HTTP 429 pauses the host for the rest of
    the day (``site_pause``), so no later run that day asks it again."""
    today = today or _clock.today()
    if site.get("kind") == "praxistao":
        from workgraph.agents.study.learnsites import praxistao

        def keep(url: str, title: str, key: str, text: str) -> Path:
            return _save(paths, site, today, url, title, key, text)

        counts = praxistao.sync(
            paths, site, keep, lambda u: read_obj(_file(paths, u)), log, max_pages, get
        )
        _stamp(paths, site["url"], today)
        return counts
    if site.get("signin") == "cookies" and get is fetch:
        get = signed_fetch(site, log)
    counts = {"listed": 0, "fetched": 0, "kept": 0, "unchanged": 0, "skipped": 0}
    drop = no_promo(paths)
    on_clock = bool(deadline) and clock is time.monotonic  # listing: monotonic
    limited: list[str] = []  # a 429 while listing: no page is asked either

    def get_listing(u: str) -> bytes:
        try:
            return get(u)
        except Exception as exc:
            if getattr(exc, "code", None) == 429:
                limited.append(u)
            raise

    rp, urls, unreadable = listing(
        site, get_listing, log, deadline if on_clock else 0.0
    )
    if limited:
        _rate_limited(paths, limited[0], today, log)
        counts["listed"] = len(urls)
        return counts
    todo = sorted(urls)
    counts["listed"] = len(todo)
    in_row = 0  # network failures in a row on this site
    for url in todo:
        f = _file(paths, url)
        old = read_obj(f)
        if old and _fresh(old, urls[url], today):
            counts["unchanged"] += 1
            continue
        if not rp.can_fetch(UA, url):
            counts["skipped"] += 1
            continue
        if counts["fetched"] >= max_pages:
            break  # the rest come on the next sync
        if deadline and clock() >= deadline:
            log(f"sites: {host_of(url)}: time limit reached; the rest wait")
            break
        counts["fetched"] += 1
        try:
            raw = get(url).decode("utf-8", errors="replace")
            title, text = page_text(raw)
        except Exception as exc:
            report.exception(
                "study-sites",
                "sync_site",
                exc,
                handled=report.Handled.ISOLATE,
                expected=report.READ_ERRORS,
            )
            log(f"sites: {url}: {type(exc).__name__}: {str(exc)[:100]}")
            code = getattr(exc, "code", None)
            if code == 429:
                _rate_limited(paths, url, today, log)
                break
            in_row = in_row + 1 if isinstance(exc, OSError) and code is None else 0
            if in_row >= NET_FAILS_IN_ROW:
                log(
                    f"sites: {host_of(url)}: {in_row} network errors in a row; "
                    "the rest wait"
                )
                break
            continue
        finally:
            if pause:
                time.sleep(pause)
        in_row = 0
        if len(text) < MIN_CHARS or (drop and promo.why(url, title, text)):
            counts["skipped"] += 1  # too short, or promotional or paid
            continue
        _save(paths, site, today, url, title, urls[url], text, out_links(raw, url))
        counts["kept"] += 1
    if counts["listed"] or not unreadable:
        _stamp(paths, site["url"], today)  # unreachable (offline): due again next run
    return counts


# one tag at a time ([^<>] cannot run past a tag): linear on hostile pages
_LINK = re.compile(
    r"<a\s[^<>]*?href\s*=\s*[\"']?([^\"'#<>\s]+)[^<>]*>([^<]{0,160})", re.I
)
MAX_LINKS = 60  # outbound links kept per page (where its author points to)


def out_links(raw: str, base: str) -> list[dict[str, str]]:
    """Links from a page to other sites, with their anchor text: what an
    expert cites is where to look for more good sites (sites_lookup.py)."""
    import html as _html

    here = host_of(base)
    out: dict[str, str] = {}
    for href, anchor in _LINK.findall(raw[:2_000_000]):
        url = urllib.parse.urljoin(base, _html.unescape(href.strip()))
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        if host_of(url) == here or parts.path.strip("/") == "":
            continue
        url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        out.setdefault(url, " ".join(_html.unescape(anchor).split())[:120])
        if len(out) >= MAX_LINKS:
            break
    return [{"url": u, "text": t} for u, t in out.items()]


def signed_fetch(
    site: dict[str, Any],
    log: Log,
    read: Callable[..., dict[str, str]] | None = None,
    base: Callable[..., bytes] = fetch,
    live: Callable[[str], dict[str, str]] | None = None,
) -> Fetch:
    """``fetch`` that sends your browser's current cookies for this site to
    this site only (read once per sync, so a fresh sign-in is picked up).
    ``live``: how to read the study Chrome's session when the cookie files
    cannot be decrypted (default: ``live_cookies`` from a running one)."""
    from workgraph.agents.study.core import cookies

    origin = urllib.parse.urlsplit(site["url"])
    host = origin.netloc.lower()
    if origin.scheme != "https":
        log(f"sites: {host}: sign-in cookies are only sent over https; skipped")
        return base
    if cookies.google_host(host):  # public pages only: never your Google session
        return base
    from workgraph.agents.study.core import upcall

    si = upcall.module("workgraph.agents.study.siteindex.signin")
    # the site's own profile, else the one you gave to website indexing
    profile = site.get("browser_profile", "") or si.scope(Path.home())
    jar = (read or cookies.for_host)(Path.home(), host, profile, log)
    if not jar and read is None:  # the study Chrome's own session (ADR-0077 §39.1)
        siteindex_autosignin = upcall.module(
            "workgraph.agents.study.siteindex.autosignin"
        )

        jar = (live or siteindex_autosignin.live_cookies)(host)
    elif jar and (read is None or live is not None):
        # a readable profile holds only tracking cookies (_ga, _fbp) while the
        # session sits in the study Chrome, whose file cannot be decrypted:
        # sending the tracking jar read every course page as 401 (bytebytego)
        if not si.has_session(list(jar)):
            siteindex_autosignin = upcall.module(
                "workgraph.agents.study.siteindex.autosignin"
            )

            got = (live or siteindex_autosignin.live_cookies)(host)
            if si.has_session(list(got)):
                jar = got
    if not jar:
        log(f"sites: {host_of(site['url'])}: not signed in in your browser "
            "(sign in there again); reading public pages only")  # fmt: skip
        return base
    cookie = cookies.header(jar)

    def get(url: str) -> bytes:
        to = urllib.parse.urlsplit(url)
        if to.scheme == "https" and to.netloc.lower() == host:  # exact origin
            return base(url, {"Cookie": cookie})
        return base(url)

    return get


def _fresh(old: dict[str, Any], lastmod: str, today: dt.date) -> bool:
    """A saved page needs no fetch: same lastmod, or (no lastmod) recent."""
    if lastmod:
        return old.get("lastmod") == lastmod
    try:
        age = (today - dt.date.fromisoformat(str(old.get("fetched")))).days
    except ValueError:
        return False
    return age < REFETCH_DAYS


def _save(
    paths: HubPaths,
    site: dict[str, Any],
    today: dt.date,
    url: str,
    title: str,
    lastmod: str,
    text: str,
    links: list[dict[str, str]] | None = None,
) -> Path:
    """Store one page; ``lastmod`` is whatever tells a changed page apart;
    ``links`` are its links to other sites (``out_links``)."""
    f = _file(paths, url)
    write_json(
        f,
        {
            "url": url,
            "title": title or url,
            "lastmod": lastmod,
            "fetched": today.isoformat(),
            "tier": site["tier"],
            "text": text[:MAX_CHARS],
            **({"links": links} if links else {}),
        },
    )
    return f


def _state_path(paths: HubPaths) -> Path:
    return library_dir(paths) / "state.json"


def _stamp(paths: HubPaths, url: str, today: dt.date) -> None:
    state = read_obj(_state_path(paths))
    state[host_of(url)] = today.isoformat()
    write_json(_state_path(paths), state)


def due(paths: HubPaths, today: dt.date | None = None) -> list[dict[str, Any]]:
    """Sites not synced in the last ``AUTO_DAYS`` days, never-synced first,
    then the longest ago."""
    today = today or _clock.today()
    state = read_obj(_state_path(paths))
    out = []
    for s in load(paths):
        last = str(state.get(host_of(s["url"])) or "")
        try:
            fresh = (today - dt.date.fromisoformat(last)).days < AUTO_DAYS
        except ValueError:
            fresh, last = False, ""
        if not fresh:
            out.append((last, s))
    out.sort(key=lambda x: x[0])  # stable: config order among equals
    return [s for _, s in out]


def _resolves(host: str) -> bool:
    try:
        socket.getaddrinfo(host, 443)
    except OSError:
        return False
    return True


OFFLINE_AFTER = 2  # hosts in a row that do not resolve: the Mac is offline


def _internet_up() -> bool:
    from workgraph.agents.study.core import upcall

    outage = upcall.module("workgraph.agents.study.siteindex.outage")

    return cast(bool, outage.internet_up_settled())


def sync(
    paths: HubPaths,
    get: Fetch = fetch,
    log: Log = lambda m: None,
    only_due: bool = False,
    max_pages: int = MAX_PAGES,
    max_sites: int = 0,
    max_seconds: float = 0,
    resolves: Callable[[str], bool] = _resolves,
    clock: Callable[[], float] = time.monotonic,
    hosts: set[str] | None = None,
    budgets: bool = False,
    online: Callable[[], bool] | None = None,
    today: dt.date | None = None,
) -> dict[str, dict[str, int]]:
    """Sync every site (or the due ones); ``max_sites`` > 0 caps one run.

    ``max_seconds`` > 0: no new site starts after that long. Offline (a few
    hosts in a row do not resolve) the run stops at once; the sites stay due.
    Without these a daily run spent an hour on DNS errors before its pack.
    ``hosts``: only these sites; ``budgets``: a site's own ``budget`` (pages
    per sync, from your bookmarks there) replaces ``max_pages``.
    ``today``: the day of the pass: paused, due and page age (default: now)."""
    out: dict[str, dict[str, int]] = {}
    todo = due(paths, today) if only_due else load(paths)
    if hosts is not None:
        todo = [s for s in todo if host_of(s["url"]) in hosts]
    from workgraph.agents.study.core import site_pause

    held = site_pause.paused(paths, today)
    if held:  # paused by the daily health check: no DNS wait, no log noise
        skipped = [s for s in todo if host_of(s["url"]) in held]
        todo = [s for s in todo if host_of(s["url"]) not in held]
        if skipped:
            log(f"sites: {len(skipped)} paused domain(s) skipped")
    started = clock()
    unresolved = 0
    up: bool | None = None  # the internet probe, once per streak of failures
    for site in todo[:max_sites] if max_sites > 0 else todo:
        if max_seconds and clock() - started > max_seconds:
            log(f"sites: {max_seconds / 60:.0f}-min limit reached; the rest wait")
            break
        if not resolves(host_of(site["url"])):
            unresolved += 1
            log(f"sites: {host_of(site['url'])}: cannot resolve")
            if unresolved >= OFFLINE_AFTER:
                if up is None:
                    up = (online or _internet_up)()
                if up:
                    continue  # dead domains, not an outage: go on
                log("sites: offline; the rest wait for the next run")
                break
            continue
        unresolved, up = 0, None
        try:
            pages_now = int(site.get("budget") or max_pages) if budgets else max_pages
            limit: dict[str, Any] = (  # no limit: the call is as before
                {"deadline": started + max_seconds, "clock": clock}
                if max_seconds
                else {}
            )
            if today is not None:
                limit["today"] = today
            counts = sync_site(paths, site, get, log, pages_now, **limit)
        except (OSError, ValueError) as exc:  # one site down: the others still run
            log(f"sites: {host_of(site['url'])}: {exc}")
            continue
        log(f"sites: {host_of(site['url'])}: " + json.dumps(counts))
        out[host_of(site["url"])] = counts
    return out


# ------------------------------------------------------------------ library
def lookup_path(paths: HubPaths) -> Path:
    """Hosts read on demand for a concept (``sites_lookup.py``): catalog
    sites you did not add and sites they link to."""
    return library_dir(paths) / "lookup.json"


def lookup_hosts(paths: HubPaths) -> dict[str, dict[str, Any]]:
    hosts = read_obj(lookup_path(paths)).get("hosts")
    return (
        {str(h): v for h, v in hosts.items() if isinstance(v, dict)}
        if (isinstance(hosts, dict))
        else {}
    )


def _hosts(paths: HubPaths) -> list[str]:
    from workgraph.agents.study.core import upcall

    bookmarks_read = upcall.module("workgraph.agents.study.browser.bookmarks_read")

    hosts = {host_of(s["url"]) for s in load(paths)} | set(lookup_hosts(paths))
    hosts |= bookmarks_read.bookmarked_hosts(paths)
    return sorted(hosts)


def no_promo(paths: HubPaths) -> bool:
    """``goal_only``: promotional and paid pages are never saved or used
    (``siteindex_promo``; mandatory note 2026-12-23). Off: as before."""
    from workgraph.agents.study.core import upcall

    gidx = upcall.module("workgraph.agents.study.siteindex.goal_index")

    return cast(bool, gidx.enabled(paths))


def is_promo(row: dict[str, Any]) -> bool:
    """A saved page (or its ``heads`` row) is promotional or paid. The
    opening (``HEAD`` chars) decides like the whole text: a paid teaser is
    shorter than ``siteindex_promo.TEASER_CHARS``."""
    text = str(row.get("text") or row.get("head") or "")
    return bool(promo.why(str(row["url"]), str(row.get("title") or ""), text))


def pages(paths: HubPaths) -> list[dict[str, Any]]:
    """Saved pages of the configured sites, of the hosts read on demand and
    of the pages you bookmarked (a removed site's pages are left out; with
    ``goal_only``, promotional and paid pages too)."""
    drop = no_promo(paths)
    out = []
    for host in _hosts(paths):
        for f in sorted((library_dir(paths) / host).glob("*.json")):
            row = read_obj(f)
            if row.get("url") and row.get("text") and not (drop and is_promo(row)):
                out.append(row)
    return out


HEAD = 4000  # the opening a page is matched on
MATCH_CACHE = ".match-cache.json"


def heads(paths: HubPaths) -> list[dict[str, Any]]:
    """Like :func:`pages`, but only url, title, the opening and the file, from
    a cache keyed by each file's size and time: the library is ~100 MB, and
    reading all of it made every concept lookup take ~25 s. With
    ``goal_only``, promotional and paid pages are left out (``is_promo``)."""
    drop = no_promo(paths)
    lib = library_dir(paths)
    cache = lib / MATCH_CACHE
    old = read_obj(cache).get("files") or {}
    new: dict[str, Any] = {}
    out = []
    for host in _hosts(paths):
        for f in sorted((lib / host).glob("*.json")):
            try:
                st = f.stat()
            except OSError:
                continue
            key, sig = f"{host}/{f.name}", [st.st_mtime_ns, st.st_size]
            row = old.get(key)
            if not (isinstance(row, dict) and row.get("sig") == sig):
                full = read_obj(f)
                row = {"sig": sig, "skip": True}
                if full.get("url") and full.get("text"):
                    row = {
                        "sig": sig,
                        "url": str(full["url"]),
                        "title": str(full.get("title") or ""),
                        "head": str(full["text"])[:HEAD],
                        "bookmarked": bool(full.get("bookmarked")),
                    }
            new[key] = row
            if not row.get("skip") and not (drop and is_promo(row)):
                out.append({**row, "file": str(f)})
    if new != old:  # a cache only: matching still works without it
        with contextlib.suppress(OSError):
            write_json(cache, {"files": new})
    return out


def score(
    words: list[str], page: dict[str, Any], weights: dict[str, float] | None = None
) -> float:
    """0..1.5: concept words in the page title, plus half for its opening;
    a page you bookmarked counts ``BOOKMARK_BOOST`` times. ``weights`` (word
    -> rarity) make a rare word count more than a common one."""
    title = str(page.get("title") or "")
    opening = str(page.get("text") or page.get("head") or "")[:HEAD]
    if weights:
        base = _weighted(words, weights, title, "") + 0.5 * _weighted(
            words, weights, "", opening
        )
    else:
        base = kb.lexical(words, title, "") + 0.5 * kb.lexical(words, "", opening)
    return base * BOOKMARK_BOOST if page.get("bookmarked") else base


def _has(word: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(word)}", text) is not None


def _weighted(
    words: list[str], weights: dict[str, float], head: str, body: str
) -> float:
    total = sum(weights.get(w, 1.0) for w in words)
    if not total:
        return 0.0
    head, body = head.lower(), body.lower()
    got = 0.0
    for w in words:
        got += weights.get(w, 1.0) * (
            1.0 if _has(w, head) else 0.5 if _has(w, body) else 0.0
        )
    return got / total


def matching(
    paths: HubPaths, concept: str, k: int = MATCH_K
) -> list[tuple[float, dict[str, Any]]]:
    """The ``k`` saved pages that fit ``concept`` best, best first.

    Words are weighted by rarity in the library, and the rarest concept word
    must be on the page: "Design a parking lot" once matched "A lot more to
    come" on the common words "lot" and "design" alone."""
    import math

    words = list(dict.fromkeys(kb.terms(concept)))
    if not words:
        return []
    rows = heads(paths)
    seen = [
        {w for w in words if _has(w, f"{r['title']} {r['head']}".lower())} for r in rows
    ]
    df = {w: sum(1 for s in seen if w in s) for w in words}
    n = len(rows)
    weights = {w: math.log((n + 1) / (df[w] + 1)) + 1.0 for w in words}
    rarest: set[str] = set()
    if len(words) > 1 and min(df.values()) < max(df.values()):
        low = min(df.values())
        rarest = {w for w in words if df[w] == low}
    good = []
    for r, s in zip(rows, seen, strict=True):
        if rarest and not rarest & s:
            continue
        sc = score(words, r, weights)
        if sc >= MATCH_MIN:
            good.append((sc, r))
    good.sort(key=lambda x: (-x[0], str(x[1]["url"])))
    out = []
    for sc, r in good:
        full = read_obj(Path(r["file"]))
        if full.get("url") and full.get("text"):
            out.append((sc, full))
        if len(out) >= k:
            break
    return out

# SPDX-License-Identifier: Apache-2.0
"""Read every page you bookmarked into the study library (ADR-0077 §38).

``study bookmarks read`` (and a few pages on every daily run) takes the
bookmarks ``bookmarks.scan`` routed to study, most important first (your
folder said so), and reads each with the reader its site needs
(``bookmarks_readers``). A page that reads is saved next to the learning
sites' pages (``sites._file``) with ``bookmarked: true`` and its type, round,
ladder tier, folders and site facts (difficulty, tags, similar problems,
company tags), so:

- the daily answers prefer what you chose (``sites.matching`` ranks
  bookmarked pages first);
- problems, company questions and the reading path come from it
  (``bookmarks_assets``).

A page that does not read keeps its reason in ``read.json`` and is tried again
after ``bookmarks_readers.RETRY`` days for that reason. A page that is gone is
looked for on its site under a new address (same words in the slug): the
moved page is read instead and the old one says where it went.
"""

from __future__ import annotations

import datetime as dt
import re
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable
from typing import Any

from workgraph import clock as _clock
from workgraph import report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.browser import bookmarks
from workgraph.agents.study.browser import bookmarks_readers as rd
from workgraph.agents.study.config import read_obj, write_json
from workgraph.agents.study.core import promo
from workgraph.agents.study.feeds import Fetch, fetch
from workgraph.agents.study.learnsites import sites

Log = Callable[[str], None]
MAX_PAGES = 40  # pages one run reads
MAX_SECONDS = 240.0
PAUSE_S = 0.5  # between two pages of one site
MOVED_MIN = 0.6  # slug words shared with a page for it to count as the moved one
TYPE_RANK = {
    t: i
    for i, t in enumerate(
        (
            "editorial",
            "problem",
            "company-questions",
            "interview-experience",
            "tutorial",
            "course",
            "discussion",
            "article",
            "repo",
            "doc",
            "video",
        )
    )
}

# ledger reason of a promotional or paid page (siteindex_promo); tried again
# after the default retry, like any other reason
PROMO = "promotional"


def ledger_path(paths: HubPaths) -> Any:
    return bookmarks.folder(paths) / "read.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(ledger_path(paths))
    if not isinstance(data.get("pages"), dict):
        data["pages"] = {}
    return data


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    write_json(ledger_path(paths), data)


def hosts_path(paths: HubPaths) -> Any:
    """Hosts with saved bookmarked pages: ``sites.pages`` reads them too."""
    return sites.library_dir(paths) / "bookmarked.json"


def bookmarked_hosts(paths: HubPaths) -> set[str]:
    return {str(h) for h in read_obj(hosts_path(paths)).get("hosts") or []}


def _add_host(paths: HubPaths, host: str) -> None:
    have = bookmarked_hosts(paths)
    if host not in have:
        write_json(hosts_path(paths), {"hosts": sorted(have | {host})})


def _later(today: dt.date, reason: str) -> str:
    return (today + dt.timedelta(days=rd.RETRY.get(reason, 30))).isoformat()


def todo(
    paths: HubPaths, today: dt.date | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """Bookmarks to read now: never read, or failed and due again; most
    important first, then the most useful page types, then the newest."""
    today = today or _clock.today()
    state = load(paths)["pages"]
    out = []
    for url, row in bookmarks.items(paths, "study"):
        if row.get("type") not in bookmarks.READ_TYPES:
            continue
        s = state.get(url)
        if s and (
            s.get("status") == "ok" or str(s.get("retry") or "") > today.isoformat()
        ):
            continue
        out.append((url, row))
    out.sort(key=lambda x: str(x[1].get("added") or ""), reverse=True)  # newest
    # stable: priority, then type; newest first stays among equals
    out.sort(
        key=lambda x: (
            -int(x[1].get("priority") or 0),
            TYPE_RANK.get(str(x[1].get("type")), 99),
        )
    )
    return out


def save_page(
    paths: HubPaths, url: str, row: dict[str, Any], page: rd.Page, today: dt.date
) -> None:
    """Store a read page in the library, marked as bookmarked."""
    meta = {k: v for k, v in page.meta.items() if v not in (None, "", [], {})}
    words = urllib.parse.unquote(urllib.parse.urlsplit(url).path).replace("-", " ")
    tier = bookmarks.tier_of(
        str(row.get("type")),
        f"{page.title} {row.get('title', '')} {words}",
        str(meta.get("difficulty") or ""),
    )
    write_json(
        sites._file(paths, url),
        {
            "url": url,
            "title": page.title or str(row.get("title") or url),
            "lastmod": "",
            "fetched": today.isoformat(),
            "tier": "expert",  # trust: a page you chose to keep
            "text": page.text[: sites.MAX_CHARS],
            "bookmarked": True,
            "type": row.get("type"),
            "round": row.get("round") or "",
            "ladder": tier,
            "priority": int(row.get("priority") or 0),
            "folders": list(row.get("folders") or [])[:5],
            "reader": page.reader,
            **({"company": row["company"]} if row.get("company") else {}),
            **({"meta": meta} if meta else {}),
            **({"links": links} if (links := sites.out_links(page.raw, url)) else {}),
        },
    )
    _add_host(paths, bookmarks.host_of(url))


# -------------------------------------------------------------------- moved
_SLUG_WORD = re.compile(r"[a-z0-9]+")


def slug_words(url: str) -> set[str]:
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    path = re.sub(r"/index\.html?$", "", path)  # static sites: /slug/index.html
    last = path.rsplit("/", 1)[-1].lower()
    return {w for w in _SLUG_WORD.findall(last) if not w.isdigit() and len(w) > 1}


def moved_to(url: str, candidates: list[str]) -> str:
    """The page among ``candidates`` whose slug shares the most words with
    ``url``'s (at least ``MOVED_MIN`` of them), or ""."""
    want = slug_words(url)
    if len(want) < 2:
        return ""
    best, score = "", 0.0
    for c in candidates:
        if c == url:
            continue
        have = slug_words(c)
        s = len(want & have) / len(want | have) if have else 0.0
        if s > score:
            best, score = c, s
    return best if score >= MOVED_MIN else ""


class _Listings:
    """One listing per site per run (the site's sitemap or index links)."""

    def __init__(self, get: Fetch) -> None:
        self.get = get
        self.cache: dict[str, list[str]] = {}

    def of(self, url: str) -> list[str]:
        p = urllib.parse.urlsplit(url)
        host = p.netloc.lower()
        if host not in self.cache:
            site = {  # the whole site: a moved page may change section too
                "url": f"{p.scheme}://{host}/",
                "tier": "expert",
                "kind": "sitemap",
                "paths": [],
            }
            try:
                _, urls, _ = sites.listing(site, self.get)
                self.cache[host] = list(urls)
            except Exception:  # an unreadable site has no moved pages
                report.exception("study", "of", expected=report.READ_ERRORS)
                self.cache[host] = []
        return self.cache[host]


# ---------------------------------------------------------------------- run
def read(
    paths: HubPaths,
    get: Fetch = fetch,
    log: Log = lambda m: None,
    today: dt.date | None = None,
    max_pages: int = MAX_PAGES,
    max_seconds: float = MAX_SECONDS,
    pause: float = PAUSE_S,
    clock: Callable[[], float] = time.monotonic,
    resolves: Callable[[str], bool] | None = None,
    only: str = "",
    online: Callable[[], bool] | None = None,
    keep: Any = None,
) -> dict[str, Any]:
    """Read up to ``max_pages`` due bookmarks; counts and reasons.

    ``keep``: a ``goal_fit.Judge`` (default: the config's, None unless
    ``goal_only`` is on); a page it does not keep is not saved.

    A host that does not resolve while the internet works (another host
    resolved, or ``online`` answers) is a dead domain: it fails with reason
    ``dns`` and waits ``RETRY['dns']`` days. Before, two dead domains first
    in the list made every run stop as "offline" and read nothing."""
    from workgraph.agents.study.core import upcall

    outage = upcall.module("workgraph.agents.study.siteindex.outage")

    today = today or _clock.today()
    if keep is None:
        goal_fit = upcall.module("workgraph.agents.study.siteindex.goal_fit")

        keep = goal_fit.judge(paths)
    resolves = resolves or sites._resolves
    online = online or outage.internet_up_settled
    data = load(paths)
    state = data["pages"]
    listings = _Listings(get)
    started = clock()
    counts: Counter[str] = Counter()
    unresolved: list[tuple[str, dict[str, Any]]] = []
    seen_ok = False  # a host resolved this run
    up: bool | None = None  # the internet probe, once per streak of failures
    last_host = ""

    def dead(url: str, row: dict[str, Any]) -> None:
        state[url] = {
            "at": today.isoformat(),
            "type": row.get("type"),
            "status": "failed",
            "reason": "dns",
            "detail": f"{urllib.parse.urlsplit(url).netloc} does not resolve",
            "retry": _later(today, "dns"),
        }
        counts["failed"] += 1
        counts["failed:dns"] += 1

    def bury() -> None:
        for u, r in unresolved:
            dead(u, r)
        unresolved.clear()

    for url, row in todo(paths, today):
        if only and only not in url:
            continue
        if counts["tried"] >= max_pages:
            break
        if max_seconds and clock() - started > max_seconds:
            log(f"bookmarks: {max_seconds / 60:.0f}-min limit; the rest wait")
            break
        host = bookmarks.host_of(url)
        if not resolves(urllib.parse.urlsplit(url).netloc):
            unresolved.append((url, row))
            if len(unresolved) >= sites.OFFLINE_AFTER:
                if up is None:
                    up = online()
                if not up:
                    log("bookmarks: offline; the rest wait for the next run")
                    counts["stopped"] += 1
                    unresolved.clear()  # not dead: tried again next run
                    break
                bury()  # the internet works: these names are dead domains
            continue
        seen_ok, up = True, None
        bury()  # this name resolved: the ones before it are dead domains
        if pause and host == last_host:
            time.sleep(pause)
        last_host = host
        counts["tried"] += 1
        s = _read_one(paths, url, row, get, today, listings, log, keep)
        state[url] = s
        counts[s["status"]] += 1
        if s["status"] != "ok":
            counts[f"failed:{s['reason']}"] += 1
        if counts["tried"] % 10 == 0:
            _save(paths, data)  # a long run keeps what it read
    if seen_ok:
        bury()  # a dead domain last in the run
    if counts["failed:dns"]:
        log(f"bookmarks: {counts['failed:dns']} on domains that do not resolve")
    data["last_read"] = today.isoformat()
    _save(paths, data)
    return dict(counts)


def _read_one(
    paths: HubPaths,
    url: str,
    row: dict[str, Any],
    get: Fetch,
    today: dt.date,
    listings: _Listings,
    log: Log,
    keep: Any = None,
) -> dict[str, Any]:
    base = {"at": today.isoformat(), "type": row.get("type")}

    def off_goal(u: str, page: rd.Page) -> dict[str, Any] | None:
        """The ledger row when ``keep`` does not keep the page, else None."""
        if keep is None:
            return None
        title = page.title or str(row.get("title") or "")
        # promotional or paid (siteindex_promo): never saved, like off-goal
        why = promo.why(u, title, page.text)
        kind = str(row.get("type") or "page")
        v = PROMO if why else keep.verdict(u, title, page.text, kind)
        if v == "keep":
            return None
        log(f"bookmarks: {url[:90]}: {v}")
        detail = f"{title[:120]} ({why})" if why else title[:120]
        if v == "goal-check" and keep.why_not:
            detail += f" ({keep.why_not})"
        return {
            **base,
            "status": "failed",
            "reason": v,
            "detail": detail,
            "retry": _later(today, v),
        }

    try:
        page = rd.read(url, get)
    except rd.ReadError as exc:
        if exc.reason == "gone" and rd.reader_for(url) in ("page", "workat"):
            new = rd.known_move(url) or moved_to(url, listings.of(url))
            if new:
                try:
                    page = rd.read(new, get)
                except rd.ReadError:
                    pass
                else:
                    if (no := off_goal(new, page)) is not None:
                        return no
                    save_page(paths, url, row, page, today)
                    log(f"bookmarks: {url} moved to {new}")
                    return {
                        **base,
                        "status": "ok",
                        "reader": page.reader,
                        "title": page.title[:120],
                        "chars": len(page.text),
                        "moved_to": new,
                    }
        log(f"bookmarks: {url[:90]}: {exc.reason}")
        return {
            **base,
            "status": "failed",
            "reason": exc.reason,
            "detail": exc.detail[:160],
            "retry": _later(today, exc.reason),
        }
    if (no := off_goal(url, page)) is not None:
        return no
    save_page(paths, url, row, page, today)
    moved = page.meta.get("moved_to")
    return {
        **({"moved_to": moved} if moved else {}),
        **base,
        "status": "ok",
        "reader": page.reader,
        "title": page.title[:120],
        "chars": len(page.text),
    }


def summary(paths: HubPaths) -> dict[str, Any]:
    """Read, failed (by reason) and waiting, over the study bookmarks."""
    state = load(paths)["pages"]
    rows = [
        (u, r)
        for u, r in bookmarks.items(paths, "study")
        if r.get("type") in bookmarks.READ_TYPES
    ]
    ok = sum(1 for u, _ in rows if state.get(u, {}).get("status") == "ok")
    reasons = Counter(
        str(state[u].get("reason"))
        for u, _ in rows
        if state.get(u, {}).get("status") == "failed"
    )
    return {
        "to_read": len(rows),
        "read": ok,
        "failed": dict(reasons.most_common()),
        "waiting": len(rows) - ok - sum(reasons.values()),
    }

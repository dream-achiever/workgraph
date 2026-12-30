# SPDX-License-Identifier: Apache-2.0
"""Re-scope pass: when a site's scope rule changes, out-of-scope pages the new
rule takes in go back to the queue.

The scope rule of a site is what :func:`seed._in_scope` reads: ``whole``, the
seeds and the post roots (``company_posts.roots_in``). It is saved per index
(meta ``scope_rule``). A crawl (and ``study site rescope HOST``) compares it
with the rule now; when it changed, every ``offscope`` page that the OLD rule
left out and the NEW rule takes in is queued again (``via=refresh``: never cut
by the queue cap or a saturated section). Pages put out of search for other
reasons (the doctor's junk shapes, job pages) are out under both rules and
stay where they are.

Idempotent: the same rule moves nothing. Logged: meta ``rescoped`` keeps each
move (day, rule, pages) and the crawl log says how many. Reversible:
:func:`undo` takes a day's pages out of the queue and back to ``offscope``
(the ``company_posts.drop`` move); ``study site rescope HOST --undo DAY``.

Before (2026-12-25): mistral.ai's 29 pages under /news and artificialanalysis
.ai's 288 under /articles, /models ... stayed ``offscope`` for good once the
site was cut to its posts; nothing read them again when the scope widened.
"""

from __future__ import annotations

import sqlite3
import time
import urllib.error
import urllib.parse
from collections.abc import Callable
from typing import Any

from workgraph.agents.study.siteindex import store
from workgraph.agents.study.siteindex.extract import norm_url

RULE_META = "scope_rule"
LOG_META = "rescoped"
KEEP = 20  # moves kept in the log
PRIO = 2.0  # after bookmarks and home, before new links (refresh.PRIO)

Log = Callable[[str], None]


def rule_of(site: dict[str, Any]) -> dict[str, Any]:
    """The parts of ``site`` that decide its scope, as stored."""
    return {
        "whole": bool(site.get("whole", True)),
        "seeds": sorted({norm_url(u) for u in site.get("seeds") or []}),
        "post_roots": sorted(site.get("post_roots") or ()),
        # bookmarks on the host the site moved from are in scope (2026-12-30);
        # a rule saved before lacks this, so those it dropped come back once
        "old_hosts": True,
    }


def _old_host(url: str, site: dict[str, Any]) -> bool:
    from workgraph.agents.study.browser.bookmarks import host_of

    h = host_of(url)
    return bool(h != site["host"] and not h.endswith("." + site["host"]))


def _site_for(site: dict[str, Any], rule: dict[str, Any]) -> dict[str, Any]:
    return site | {
        "whole": rule["whole"],
        "seeds": list(rule["seeds"]),
        "post_roots": tuple(rule["post_roots"]),
    }


def with_roots(con: sqlite3.Connection, site: dict[str, Any]) -> dict[str, Any]:
    """``site`` with its evidence post roots, for a company site cut to its
    posts; the same dict otherwise."""
    if not site.get("company_posts") or site.get("triaged"):
        return site  # a triaged site keeps the roots you chose
    from workgraph.agents.study.siteindex import company_posts

    roots = company_posts.roots_in(con, site["host"])
    return site | {"post_roots": roots} if roots else site


def run(
    con: sqlite3.Connection,
    site: dict[str, Any],
    day: str,
    log: Log = lambda m: None,
) -> int:
    """Queue the ``offscope`` pages the changed rule takes in; how many."""
    from workgraph.agents.study.siteindex import refresh
    from workgraph.agents.study.siteindex.seed import _in_scope

    now = rule_of(site)
    old = store.get_meta(con, RULE_META)
    if old == now:
        return 0
    # no rule saved yet: the rule before post roots existed (same seeds)
    before = (
        _site_for(site, old)
        if isinstance(old, dict) and {"whole", "seeds", "post_roots"} <= set(old)
        else _site_for(site, now | {"post_roots": []})
    )
    dropped = not (isinstance(old, dict) and old.get("old_hosts"))
    queued = {r[0] for r in con.execute("SELECT url FROM queue")}
    moved = [
        u
        for (u,) in con.execute(
            "SELECT url FROM pages WHERE status='offscope' ORDER BY url"
        ).fetchall()
        if u not in queued
        and _in_scope(u, site)
        and (not _in_scope(u, before) or (dropped and _old_host(u, site)))
    ]
    for u in moved:
        store.enqueue(con, u, 1, PRIO, refresh.VIA)
    store.set_meta(con, RULE_META, now)
    if moved:
        past = list(store.get_meta(con, LOG_META, []) or [])
        past.append({"day": day, "rule": now, "was": old, "urls": moved})
        store.set_meta(con, LOG_META, past[-KEEP:])
        log(
            f"{site['host']}: scope changed ({', '.join(now['post_roots']) or 'seeds'}"
            f"): {len(moved)} out-of-scope pages queued again"
        )
    return len(moved)


def find_sections(
    con: sqlite3.Connection,
    site: dict[str, Any],
    get: Callable[[str], bytes],
    day: str,
    log: Log = lambda m: None,
    deadline: float = 0.0,
    fr: Any = None,
) -> int:
    """A company site whose guessed ``/blog`` gave nothing: its post sections
    from its own sitemap, their posts queued. How many were queued.

    ``with_roots`` needs a stored sitemap, which only a site once read whole
    has: an index built from scratch had no evidence and ended at the dead
    guess (mistral.ai, artificialanalysis.ai: 1 page ``gone``, 2026-12-26).
    Nothing is asked when a page is indexed, post roots are known or you chose
    the paths. ``site`` gets the roots (the crawl's scope checks read it); the
    posts are kept in meta ``sitemap``, so later crawls know them too. Only
    pages robots.txt allows are queued."""
    if (
        not site.get("company_posts")
        or site.get("triaged")
        or site.get("post_roots")
        or con.execute("SELECT 1 FROM pages WHERE status='ok' LIMIT 1").fetchone()
    ):
        return 0
    from workgraph import report
    from workgraph.agents.study.feeds import UA
    from workgraph.agents.study.learnsites import sites
    from workgraph.agents.study.siteindex import company_posts
    from workgraph.agents.study.siteindex.company_blogs import under
    from workgraph.agents.study.siteindex.seed import SITEMAP_MAX

    robots, maps = sites._robots(site["url"], get)
    found: dict[str, str] = {}
    roots: tuple[str, ...] = ()
    for m in maps[:3]:
        if deadline and time.monotonic() >= deadline:
            break
        try:
            found.update(
                sites.sitemap_urls(get(m), get, limit=SITEMAP_MAX, deadline=deadline)
            )
        except Exception as exc:
            report.exception(
                "study-sites", "find_sections", exc, expected=report.READ_ERRORS
            )
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            continue
        if roots := company_posts.evidence_roots(found, site["host"]):
            break  # the maps after it are mostly translations
    if not roots:
        return 0
    posts = {
        norm_url(u): mod
        for u, mod in found.items()
        if under(urllib.parse.urlsplit(u).path, roots)
    }
    # the original of each post, not its translations (/es/articles/...)
    plain = {
        u: mod
        for u, mod in posts.items()
        if urllib.parse.urlsplit(u).path.startswith(roots)
    }
    posts = plain or posts
    store.set_meta(con, "sitemap", (store.get_meta(con, "sitemap", {}) or {}) | posts)
    site["post_roots"] = roots
    n = run(con, site, day, log)
    for root in roots:  # the listing: its weekly re-read finds new posts
        u = norm_url(urllib.parse.urljoin(site["url"], root.rstrip("/")))
        if robots.can_fetch(UA, u) and store.page(con, u) is None:
            store.enqueue(con, u, 0, PRIO, "home")
            n += 1
    for u in posts:
        if not robots.can_fetch(UA, u):
            continue
        if fr is not None:  # queued when it fits a goal
            n += int(fr.offer(con, u, "", "sitemap", 1))
        elif store.page(con, u) is None:
            store.enqueue(con, u, 1, 1.0, "sitemap")
            n += 1
    log(
        f"{site['host']}: the guessed blog page holds nothing; posts found under "
        f"{', '.join(roots)} in its sitemap ({len(posts)} listed, {n} queued)"
    )
    return n


def undo(con: sqlite3.Connection, day: str) -> int:
    """Put the pages one day's re-scope moved back out of scope: out of the
    queue, ``offscope`` again, out of search. The new rule stays saved, so
    the next crawl does not move them again while the rule stays the same.
    Returns pages put back."""
    from workgraph.agents.study.siteindex import company_posts

    past = list(store.get_meta(con, LOG_META, []) or [])
    hit = [e for e in past if e.get("day") == day]
    n = 0
    for e in hit:
        for u in e.get("urls") or []:
            store.done(con, u)
            company_posts.drop(con, u, day)
            n += 1
    if hit:
        store.set_meta(con, LOG_META, [e for e in past if e.get("day") != day])
        store.set_meta(con, RULE_META, hit[-1]["rule"])
    return n


def lines(con: sqlite3.Connection, host: str) -> list[str]:
    """The saved rule and each logged move, for ``rescope HOST --show``."""
    rule = store.get_meta(con, RULE_META) or {}
    out = [f"{host}: scope rule {rule or '(not saved yet)'}"]
    for e in store.get_meta(con, LOG_META, []) or []:
        out.append(
            f"  {e.get('day')}: {len(e.get('urls') or [])} pages queued again "
            f"(post roots {', '.join(e['rule'].get('post_roots') or []) or '-'}); "
            f"undo: workgraph agents study site rescope {host} --undo {e.get('day')}"
        )
    return out

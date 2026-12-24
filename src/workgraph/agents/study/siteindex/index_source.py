# SPDX-License-Identifier: Apache-2.0
"""Goal pages from the website index for features beyond the daily pack
(ADR-0077 §39.9).

The daily pack already takes its sources from the pages your website index
scored against your goal (``refs.index_pages``). The other study and career
features did not: notes search, the tutor, readiness, the ladder, company
research, coding practice (report, drill, explain), the incident story bank
and story drafting, mock rounds, the FDE simulator, estimate, and pack
refresh (``news.refresh_index``). This is the one place they ask, so every
feature uses the same rules:

- ``pages``: public, goal-relevant pages that are *about* a topic, best
  first (``siteindex_ground.pages_for``, words only: no model is started, so
  it works outside office hours and on battery);
- ``at_tier``: the same, preferring pages at a ladder tier
  (foundation / intermediate / expert);
- ``company``: interview experiences that name a company (Glassdoor,
  AmbitionBox, LeetCode Discuss) and posts from its own engineering blog;
  title and URL only;
- ``incidents_for``: incident write-ups (postmortems) whose story answers an
  interview theme (``career.stories.THEME_WORDS``).

Every function is read-only and returns [] instead of raising: the index is
optional, so no feature fails or slows down because a site is missing. The
switch is the study setting ``site_ground`` (on by default), the same one the
daily pack uses.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock as _clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

PAGES_K = 3  # pages one feature shows for one topic
TEXT_CHARS = 1500  # page text a model may read (tutor)
INTERVIEW_HOSTS = ("ambitionbox.com", "glassdoor.com", "glassdoor.co.in",
                   "leetcode.com")  # fmt: skip
_LABEL_SKIP = frozenset({"www", "blog", "blogs", "engineering", "eng", "tech",
                         "com", "io", "ai", "co", "org", "net", "dev"})  # fmt: skip


def enabled(paths: HubPaths) -> bool:
    """``site_ground`` is on (default) and at least one site is indexed."""
    from workgraph.agents.study import config
    from workgraph.agents.study.siteindex import store

    try:
        return bool(config.load(paths).site_ground) and bool(store.hosts(paths))
    except (OSError, ValueError):
        return False


def _tiers(paths: HubPaths, rows: list[dict[str, Any]]) -> None:
    """Add each row's ``tier`` (foundation / intermediate / expert or "")."""
    from workgraph.agents.study.siteindex import store

    for host in {str(r["host"]) for r in rows}:
        mine = [r for r in rows if r["host"] == host]
        try:
            with store.connect(paths, host, create=False) as con:
                for r in mine:
                    got = con.execute(
                        "SELECT tier FROM pages WHERE url=?", (r["url"],)
                    ).fetchone()
                    r["tier"] = str(got[0] or "") if got else ""
        except (OSError, sqlite3.Error):
            for r in mine:
                r.setdefault("tier", "")


def pages(
    paths: HubPaths,
    topic: str,
    k: int = PAGES_K,
    skip: set[str] | None = None,
    chars: int = TEXT_CHARS,
) -> list[dict[str, Any]]:
    """Up to ``k`` public goal pages about ``topic``: url, title, host, goal,
    tier and text (cut to ``chars``); [] when off or nothing fits."""
    from workgraph.agents.study.siteindex import ground

    if not topic.strip() or k <= 0 or not enabled(paths):
        return []
    try:
        rows = ground.pages_for(paths, topic, k, skip=skip)
    except Exception:  # c) the index is optional: never breaks a feature; recorded
        from workgraph import report

        report.exception(
            "study-index",
            f"pages for {topic[:60]}",
            handled=report.Handled.OPTIONAL_DEPENDENCY,
        )
        return []
    out = [
        {
            "url": str(r["url"]),
            "title": str(r.get("title") or r["url"]),
            "host": str(r["host"]),
            "goal": float(r.get("goal") or 0.0),
            "text": str(r.get("text") or "")[:chars],
        }
        for r in rows
    ]
    _tiers(paths, out)
    return out


def for_topics(
    paths: HubPaths, topics: list[str], k: int = PAGES_K, skip: set[str] | None = None
) -> list[dict[str, Any]]:
    """Up to ``k`` goal pages over ``topics``, the first topic's first; no
    page twice. [] when off or nothing fits."""
    seen = set(skip or ())
    out: list[dict[str, Any]] = []
    for topic in dict.fromkeys(t for t in topics if t.strip()):
        if len(out) >= k:
            break
        got = pages(paths, topic, k - len(out), skip=seen)
        out += got
        seen |= {p["url"] for p in got}
    return out


HEADING = "From your indexed pages (goal):"
READ_NEXT = "Read next, from your indexed pages (goal):"  # after a practice round


def block(found: list[dict[str, Any]], heading: str = HEADING) -> list[str]:
    """Terminal lines: ``heading`` then one indented ``line`` per page; []
    when there is none, so a feature prints nothing new without an index."""
    return [heading, *(f"  {line(p)}" for p in found)] if found else []


def topic_lines(
    paths: HubPaths, topics: list[str], heading: str = READ_NEXT, k: int = PAGES_K
) -> list[str]:
    """``block`` of ``for_topics``: what a practice command prints after its
    own result; [] without an index or a fitting page (output unchanged)."""
    return block(for_topics(paths, topics, k), heading) if topics else []


def at_tier(paths: HubPaths, topic: str, tier: str, k: int = 1) -> list[dict[str, Any]]:
    """Pages about ``topic`` at ``tier`` first, then the others; ``k`` kept."""
    found = pages(paths, topic, max(k, PAGES_K * 2))
    found.sort(key=lambda r: r.get("tier") != tier)  # stable: best first within
    return found[:k]


def role_topic(paths: HubPaths, role: str) -> str:
    """The role's next concept not studied yet (its title when all are)."""
    from workgraph.agents.hub import curriculum
    from workgraph.agents.study.core import upcall

    runner = upcall.module("workgraph.agents.study.pack.runner")

    try:
        r = curriculum.load_roles(paths).get(role)
        if r is None:
            return ""
        done = {
            str(h.get("concept", "")).lower()
            for h in runner.load_state(paths).get("history", [])
        }
    except (OSError, ValueError):
        return ""
    return next((c for c in r.concepts if c.lower() not in done), str(r.title))


def for_role(paths: HubPaths, role: str, tier: str) -> dict[str, Any] | None:
    """One goal page for the role's next concept at its ladder ``tier``."""
    topic = role_topic(paths, role) if role else ""
    got = at_tier(paths, topic, tier) if topic else []
    return got[0] if got else None


BUDGET_S = 10.0  # seconds of new lookups per command; the rest come next run
KEPT = ("title", "url", "host", "tier")  # what the cache keeps of a page


def cache_path(paths: HubPaths) -> Path:
    from workgraph.agents.study.config import study_dir

    return study_dir(paths) / "index-pages.json"


def _load_cache(paths: HubPaths, day: str) -> dict[str, Any]:
    try:
        data = json.loads(cache_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dict(data.get("pages") or {}) if data.get("day") == day else {}


def _save_cache(paths: HubPaths, day: str, pages_: dict[str, Any]) -> None:
    f = cache_path(paths)
    with contextlib.suppress(OSError):
        f.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(f, json.dumps({"day": day, "pages": pages_}))


def for_roles(
    paths: HubPaths,
    wanted: list[tuple[str, str]],
    budget: float = BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> dict[tuple[str, str], dict[str, Any]]:
    """``for_role`` for many (role, tier) pairs, in the given order (your
    priority roles first). One lookup reads every site's database (0.6-10 s
    with 330 sites), so results, misses too, are kept for the day
    (``cache_path``) and new lookups stop after ``budget`` seconds: a role not
    reached gets its page on the next run. Only pairs with a page are returned."""
    todo = [w for w in dict.fromkeys(wanted) if w[0]]
    if not todo or not enabled(paths):
        return {}
    day = _clock.today().isoformat()
    cache = _load_cache(paths, day)
    start, changed = clock(), False
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for role, tier in todo:
        topic = role_topic(paths, role)
        key = f"{role}|{tier}|{topic}"
        if key not in cache:
            if clock() - start >= budget:
                continue
            got = at_tier(paths, topic, tier) if topic else []
            cache[key] = {k: got[0][k] for k in KEPT} if got else None
            changed = True
        if cache[key]:
            out[(role, tier)] = dict(cache[key])
    if changed:
        _save_cache(paths, day, cache)
    return out


def _token(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", company.lower())


def _own_host(host: str, token: str) -> bool:
    from workgraph.agents.study.siteindex import companies

    if not token:
        return False
    if companies.brand_of(host) == token:
        return True
    labels = [x for x in host.lower().split(".") if x not in _LABEL_SKIP]
    return token in labels


def _names(title: str, url: str, company: str) -> bool:
    low = f"{title} {url}".lower()
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower()) if w]
    if not words:
        return False
    return (
        re.search(r"\b" + r"[\s\-_/]*".join(map(re.escape, words)) + r"\b", low)
        is not None
    )


def company(
    paths: HubPaths, name: str, k: int = PAGES_K
) -> dict[str, list[dict[str, str]]]:
    """``interviews``: interview-experience pages naming ``name``; ``posts``:
    goal-relevant posts from its own engineering blog. Title, URL, host only
    (the research page is private, so pages behind your sign-in count)."""
    from workgraph.agents.study.siteindex import company_posts as posts
    from workgraph.agents.study.siteindex import store
    from workgraph.agents.study.siteindex.extract import LISTING

    out: dict[str, list[dict[str, str]]] = {"interviews": [], "posts": []}
    token = _token(name)
    if not token or not enabled(paths):
        return out
    for host in store.hosts(paths):
        h = host.lower().removeprefix("www.")
        interview = any(h == d or h.endswith("." + d) for d in INTERVIEW_HOSTS)
        own = not interview and _own_host(h, token)
        if not (interview or own):
            continue
        try:
            with store.connect(paths, host, create=False) as con:
                rows = con.execute(
                    "SELECT p.url, p.title, "
                    "(SELECT MAX(content) FROM page_goal g WHERE g.url=p.url) goal, "
                    "p.kind "
                    "FROM pages p WHERE p.status='ok' AND p.archived=0 "
                    "ORDER BY goal DESC, p.bookmarked DESC"
                ).fetchall()
        except (OSError, sqlite3.Error):
            continue
        blog = own and posts.is_blog_host(h)
        for url, title, goal, kind in rows:
            row = {"url": str(url), "title": str(title or url), "host": host}
            if interview and _names(str(title or ""), str(url), name):
                listing = kind in LISTING or "/discuss/topic/" in str(url)
                row["listing"] = "1" if listing else ""
                out["interviews"].append(row)
            elif (
                own
                and kind not in LISTING
                and (blog or posts.is_post(str(url)))  # posts, not product docs
                and (goal is None or goal >= _relevant())
            ):
                out["posts"].append(row)
    # a list of links (LeetCode's topic page) after the experiences themselves
    out["interviews"].sort(key=lambda r: bool(r.pop("listing", "")))
    return {key: rows[:k] for key, rows in out.items()}


def _relevant() -> float:
    from workgraph.agents.study.siteindex import ground

    return float(ground.RELEVANT)


def incidents_for(
    paths: HubPaths, themes: list[str], k: int = 1
) -> dict[str, list[dict[str, str]]]:
    """For each theme in ``themes``, up to ``k`` complete incident write-ups
    from the index whose story answers it (title, url, host)."""
    stories = feature_hooks.load("career.stories")
    from workgraph.agents.study.siteindex import star

    out: dict[str, list[dict[str, str]]] = {t: [] for t in themes}
    if not themes or not enabled(paths):
        return out
    day = _clock.today().isoformat()
    cache = _load_cache(paths, day)
    key = f"incidents|{k}"  # every theme at once: one scan of every page
    if isinstance(cache.get(key), dict):
        return {t: list(cache[key].get(t) or []) for t in themes}
    try:
        found = star.incidents(paths)
    except Exception:  # optional, like every index read here
        _report.exception("study", "incidents_for")
        return out
    out = {t: [] for t in stories.THEMES}
    for inc in found:
        if not inc.get("complete"):
            continue
        outline = inc.get("outline") or {}
        text = " ".join([str(inc["title"]), *(s for v in outline.values() for s in v)])
        for t in stories.themes_of(text):
            if t in out and len(out[t]) < k:
                out[t].append(
                    {"url": str(inc["url"]), "title": str(inc["title"]),
                     "host": str(inc["host"])}
                )  # fmt: skip
    cache[key] = out
    _save_cache(paths, day, cache)
    return {t: out.get(t, []) for t in themes}


def md(p: dict[str, Any]) -> str:
    """``[title](url) (host)`` for Markdown pages."""
    return f"[{p['title']}]({p['url']}) ({p['host']})"


def line(p: dict[str, Any]) -> str:
    """``title  url`` for terminal output."""
    tier = f" [{p['tier']}]" if p.get("tier") else ""
    return f"{p['title']}{tier}  {p['url']}"

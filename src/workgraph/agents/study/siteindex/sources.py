# SPDX-License-Identifier: Apache-2.0
"""Sources beyond your bookmarks: discovered sites and seed packs (§39.4).

- **Discovery**: the goal crawl keeps, for every relevant page, the other
  websites it links to (``cites``). ``discover`` counts them across all
  your indexes: a site cited by ``MIN_SITES`` of your sites or
  ``MIN_PAGES`` relevant pages, whose link texts look relevant to a goal,
  and that you have not indexed, bookmarked or skipped, is *suggested*. It is
  never crawled until you ``approve`` it, or until ``auto_decide``
  (``site_sources_auto``) approves it on its own pages (``admit``).
- **Seed packs** (``siteindex_seedpacks``): added per preset with ``add_pack``.

``extra_sites`` gives the approved and pack sites in the shape of
``siteindex_crawl.candidates`` rows, which appends them after your
bookmarked sites. State: ``siteindex/sources.json``.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.study.siteindex import score, store
from workgraph.agents.study.siteindex.goal import Goal
from workgraph.agents.study.siteindex.seedpacks import PACKS
from workgraph.state import write_text_atomic

MIN_SITES = 2
MIN_PAGES = 3
SEEDS_PER_SITE = 5
EXTRA_BUDGET = 60
STATES = ("suggested", "approved", "rejected")


def path(paths: HubPaths) -> Path:
    return store.root(paths) / "sources.json"


def load(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(path(paths).read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("discovered", {})
    data.setdefault("packs", [])
    data.setdefault("packs_extra", {})
    data.setdefault("daily", [])
    return data


def daily(paths: HubPaths) -> set[str]:
    """Hosts with new pages every day (interview experiences, forums): read
    first in every run, their start pages read again each day."""
    return {str(h) for h in load(paths)["daily"]}


def set_daily(paths: HubPaths, host: str, on: bool = True) -> list[str]:
    """Mark ``host`` daily (or not); the daily hosts. A daily host you never
    bookmarked is approved as a source too."""
    host = host.lower().removeprefix("www.")
    data = load(paths)
    hosts = sorted(
        [str(h) for h in data["daily"] if h != host] + ([host] if on else [])
    )
    data["daily"] = hosts
    _save(paths, data)
    if on and host not in _known(paths):
        decide(paths, host, "approved")
    return hosts


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    p = path(paths)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(data, indent=1, sort_keys=True))


def _known(paths: HubPaths) -> set[str]:
    """Hosts already indexed, bookmarked or skipped."""
    from workgraph.agents.study.browser import bookmarks
    from workgraph.agents.study.siteindex.extract import host_of

    have = {h.removeprefix("www.") for h in store.hosts(paths)}
    for url, row in bookmarks.items(paths):
        have.add(str(row.get("host") or host_of(url)).removeprefix("www."))
    from workgraph.agents.study.siteindex.signin import choices

    have |= {h.removeprefix("www.") for h, c in choices(paths).items() if c == "skip"}
    return have


SITEWIDE = 0.5  # cited from this share of a site's pages: its menu or footer


def _cited(paths: HubPaths) -> dict[str, dict[str, Any]]:
    """Host -> citing pages, citing sites, links. Platforms are left out; a
    host linked from most of one site's pages (its menu) counts once."""
    from workgraph.agents.study.siteindex.quality import _not_source

    out: dict[str, dict[str, Any]] = {}
    for h in store.hosts(paths):
        try:
            with store.connect(paths, h, create=False) as con:
                rows = con.execute(
                    "SELECT src, url, host, anchor FROM cites"
                ).fetchall()
        except (OSError, sqlite3.Error):
            continue
        srcs = {r["src"] for r in rows}
        per: dict[str, set[str]] = {}
        for r in rows:
            per.setdefault(str(r["host"]), set()).add(r["src"])
        menu = {
            x
            for x, s in per.items()
            if len(srcs) >= 5 and len(s) / len(srcs) >= SITEWIDE
        }
        for r in rows:
            host = str(r["host"])
            if _not_source(host.removeprefix("www.")):
                continue
            if host in menu and r["src"] != min(per[host]):
                continue  # a menu link: one citing page per site
            c = out.setdefault(
                str(r["host"]).removeprefix("www."),
                {"pages": set(), "sites": set(), "links": {}},
            )
            c["pages"].add(r["src"])
            c["sites"].add(h)
            c["links"].setdefault(r["url"], r["anchor"] or "")
    return out


def discover(
    paths: HubPaths, goals: list[Goal], today: dt.date | None = None
) -> list[dict[str, Any]]:
    """Suggest new sources (kept in sources.json); the suggestions, best first."""
    data = load(paths)
    known = _known(paths)
    found: list[dict[str, Any]] = []
    for host, c in _cited(paths).items():
        if host in known or (data["discovered"].get(host) or {}).get("status") in (
            "approved",
            "rejected",
        ):
            continue
        n_sites, n_pages = len(c["sites"]), len(c["pages"])
        if n_sites < MIN_SITES and n_pages < MIN_PAGES:
            continue
        links = list(c["links"].items())
        rel = [score.link(goals, u, a).best for u, a in links] if goals else [0.5]
        good = sorted((x for x in zip(rel, links, strict=True)), key=lambda x: -x[0])
        mean = sum(rel) / len(rel)
        if goals and good[0][0] < score.QUEUE_MIN:
            continue
        found.append(
            {
                "host": host,
                "sites": n_sites,
                "pages": n_pages,
                "relevance": round(mean, 2),
                "value": round(2 * n_sites + n_pages + 5 * mean, 2),
                "seeds": [link[0] for _, link in good[:SEEDS_PER_SITE]],
                "anchors": [link[1] for _, link in good[:3] if link[1]],
                "cited_by": sorted(c["sites"])[:5],
            }
        )
    found.sort(key=lambda x: (-x["value"], x["host"]))
    day = (today or clock.today()).isoformat()
    for f in found:
        old = data["discovered"].get(f["host"]) or {}
        data["discovered"][f["host"]] = {
            **f,
            "status": "suggested",
            "day": old.get("day", day),
            **({"own": old["own"]} if old.get("own") else {}),  # pages read before
        }
    _save(paths, data)
    return found


def decide(paths: HubPaths, host: str, status: str) -> bool:
    """Approve or reject a suggested (or any) host; False if unknown."""
    if status not in STATES:
        raise ValueError(f"status is one of {', '.join(STATES)}")
    data = load(paths)
    host = host.lower().removeprefix("www.")
    row = data["discovered"].get(host)
    if row is None:
        if status != "approved":
            return False
        row = {"host": host, "seeds": [f"https://{host}/"]}
    data["discovered"][host] = {**row, "status": status}
    _save(paths, data)
    return True


AUTO_PER_RUN = 20  # suggested sites judged per job run
# hosts that are never learning sources (the host itself, not its
# subdomains: engineering.linkedin.com is a blog): social, news, shops,
# link shorteners, identifiers ...
NOT_SOURCE_HOSTS = frozenset(
    [
        "twitter.com",
        "x.com",
        "threads.net",
        "facebook.com",
        "instagram.com",
        "linkedin.com",
        "lnkd.in",
        "reddit.com",
        "tiktok.com",
        "pinterest.com",
        "t.co",
        "bit.ly",
        "goo.gl",
        "tinyurl.com",
        "techcrunch.com",
        "theverge.com",
        "wired.com",
        "nytimes.com",
        "venturebeat.com",
        "bloomberg.com",
        "reuters.com",
        "cnbc.com",
        "forbes.com",
        "businessinsider.com",
        "wsj.com",
        "ft.com",
        "zdnet.com",
        "g2.com",
        "capterra.com",
        "amazon.com",
        "amazon.in",
        "unsplash.com",
        "imgur.com",
        "giphy.com",
        "doi.org",
        "web.archive.org",
        "archive.org",
        "patreon.com",
        "buymeacoffee.com",
        "ko-fi.com",
        "eventbrite.com",
        "meetup.com",
        "lu.ma",
    ]
)
# ... and file hosts, CDNs, status and sign-in pages, with any subdomain
NOT_SOURCE = re.compile(
    r"(^|\.)(gstatic\.com|googleusercontent\.com|substackcdn\.com|"
    r"cloudfront\.net|amazonaws\.com|githubusercontent\.com)$|^status\.|^accounts\."
)


def not_source(host: str) -> bool:
    """A host that is never a learning source."""
    from workgraph.agents.study.siteindex.never import never

    host = host.lower().removeprefix("www.")
    return host in NOT_SOURCE_HOSTS or bool(NOT_SOURCE.search(host)) or never(host)


def _evidence(row: dict[str, Any]) -> str:
    """Link texts and the words of the linked paths ("pubs/paxos-simple")."""
    words = [str(a) for a in row.get("anchors") or []]
    for u in row.get("seeds") or []:
        path = urllib.parse.urlsplit(str(u)).path
        words.append(re.sub(r"[/_.\-]+", " ", path).strip())
    return " ".join(w for w in words if w)[:600]


def auto_decide(
    paths: HubPaths,
    judge: Any,
    today: dt.date | None = None,
    limit: int = AUTO_PER_RUN,
    stop: Callable[[], bool] | None = None,
    own: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Approve or reject the best suggested sites by meaning (``judge.fit``
    with ``meaning_only``); hosts matching ``NOT_SOURCE`` are rejected
    without a model. Without a judge, or while no model may run, the rest
    wait (``goal-check``). Decisions carry ``by: auto``. ``stop()`` true:
    no more model checks this run (the scheduled run's time is up).

    With ``own`` (``admit.sample``) no model is asked: a site joins when enough
    of its own pages fit a goal, else it stays suggested with what was read."""
    from workgraph.agents.study.siteindex import admit

    now = today or clock.today()
    counts = {"approved": 0, "rejected": 0, "waiting": 0}
    data = load(paths)
    rows = sorted(
        (r for r in data["discovered"].values() if r.get("status") == "suggested"),
        key=lambda r: (-float(r.get("value") or 0), str(r.get("host"))),
    )
    day = now.isoformat()
    judged, wait = 0, False
    for row in rows:
        host = str(row.get("host") or "")
        if not_source(host):
            verdict = "off-goal"
        elif own is not None:
            if judged >= limit or admit.fresh(row, now) or (stop and stop()):
                continue
            judged += 1
            _save(paths, data)
            read = own(row)
            data = load(paths)  # you may have decided while the pages were read
            if (data["discovered"].get(host) or {}).get("status") != "suggested":
                continue
            row = data["discovered"][host] = {**row, "own": read}
            if not admit.enough(read):
                counts["waiting"] += 1
                continue
            verdict = "keep"
        elif judge is None or wait or judged >= limit or (stop and stop()):
            continue
        else:
            judged += 1
            text = _evidence(row)
            seed = (row.get("seeds") or [f"https://{host}/"])[0]
            verdict = judge.fit(seed, host, text, "page", meaning_only=True)["verdict"]
        if verdict not in ("keep", "off-goal"):
            counts["waiting"] += 1
            wait = True  # no model now: the rest wait too (non-sources go on)
            continue
        status = "approved" if verdict == "keep" else "rejected"
        data["discovered"][host] = {**row, "status": status, "by": "auto",
                                    "decided": day}  # fmt: skip
        counts[status] += 1
    _save(paths, data)
    return counts


def add_pack(paths: HubPaths, name: str, remove: bool = False) -> list[str]:
    """Add (or remove) a seed pack; the packs in use."""
    if name not in PACKS and name not in load(paths)["packs_extra"]:
        raise ValueError(f"unknown pack {name!r} (one of {', '.join(PACKS)})")
    data = load(paths)
    packs = [p for p in data["packs"] if p != name]
    if not remove:
        packs.append(name)
    data["packs"] = packs
    _save(paths, data)
    return packs


PACK_GAP = 0.7  # a track below this completeness gets its pack suggested


def pack_of(goal: str) -> str:
    """The seed pack for a goal ("offer/fde" -> "fde"), or ""."""
    name = goal.rsplit("/", 1)[-1]
    return name if name in PACKS else ""


def gap_packs(paths: HubPaths, grid: dict[str, Any]) -> list[dict[str, Any]]:
    """Seed packs not in use whose goal is below ``PACK_GAP`` complete,
    biggest gap first (``siteindex_grid.build`` order): your bookmarks do not
    cover that track, and better crawling of them cannot fix it."""
    used = set(load(paths)["packs"])
    out, seen = [], set()
    for g in grid.get("goals") or []:
        p = pack_of(str(g["goal"]))
        if p and p not in used and p not in seen and g["completeness"] < PACK_GAP:
            seen.add(p)
            out.append(
                {"pack": p, "goal": g["goal"], "completeness": g["completeness"]}
            )
    return out


def hint(packs: list[dict[str, Any]]) -> str:
    """One line naming the packs and the command that adds them, or ""."""
    if not packs:
        return ""
    names = ", ".join(f"{p['pack']} ({p['completeness']:.0%})" for p in packs)
    return (
        f"seed packs would fill thin tracks: {names}; add them with "
        "`workgraph agents study site sources --gaps`"
    )


def _row(url: str, whole: bool, source: str) -> dict[str, Any]:
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    return {
        "host": host.removeprefix("www."),
        "url": f"{p.scheme}://{p.netloc}/",
        "bookmarks": 0,
        "home": whole and p.path in ("", "/"),
        "priority": 0,
        "seeds": [] if whole and p.path in ("", "/") else [url],
        "whole": whole,
        "budget": EXTRA_BUDGET,
        "score": 0,
        "source": source,
    }


def extra_sites(paths: HubPaths) -> list[dict[str, Any]]:
    """Approved discovered sites and seed-pack sites, as candidate rows."""
    data = load(paths)
    by: dict[str, dict[str, Any]] = {}
    for name in data["packs"]:
        entries = PACKS.get(name) or [
            (str(u), bool(w)) for u, w in data["packs_extra"].get(name) or []
        ]
        for url, whole in entries:
            r = _row(url, whole, f"pack:{name}")
            r["packs"] = [name]  # the planner pulls it by its track's gap
            old = by.get(r["host"])
            if old is None:
                by[r["host"]] = r
            else:  # two packs name the same site: one row, all seeds
                old["seeds"] = list(dict.fromkeys(old["seeds"] + r["seeds"]))
                old["whole"] = old["whole"] or r["whole"]
                old["packs"] = list(dict.fromkeys(old["packs"] + [name]))
    for host, row in data["discovered"].items():
        if row.get("status") != "approved" or host in by:
            continue
        seeds = list(row.get("seeds") or [f"https://{host}/"])
        r = _row(seeds[0], True, "discovered")
        r["host"] = host
        r["seeds"] = seeds
        by[host] = r
    return list(by.values())


def skipped_pack_sites(paths: HubPaths) -> list[dict[str, Any]]:
    """Seed-pack sites in use that your sign-in choices skip: they never run.

    A skip is your decision (``study site signin --skip``), so it is reported,
    never overridden; ``study site signin --undo HOST`` brings the pack's
    pages back."""
    from workgraph.agents.study.siteindex import signin

    picked = signin.choices(paths)
    out = []
    for r in extra_sites(paths):
        if picked.get(r["host"]) == "skip" and r.get("packs"):
            out.append({"host": r["host"], "packs": r["packs"], "seeds": r["seeds"]})
    return out

# SPDX-License-Identifier: Apache-2.0
"""Public postmortems to drill in STAR form (ADR-0093 §9).

"Tell me about a production incident" needs practice beyond your own few
incidents. Public postmortem lists hold hundreds of real ones; this module
reads two of them, keeps a local copy and picks the next one to practise
(``postmortems_drill.py`` runs the drill).

Sources (both public, free, plain Markdown; verified 2026-12-01):

- Dan Luu's list (``danluu/post-mortems`` on GitHub, default branch
  ``master``): ``## Category`` headings (Config Errors, Hardware/Power
  Failures, Conflicts, Time, Database, Uncategorized), then one paragraph
  per incident: ``[Company](link). One or more summary sentences.`` The
  sections "Table of Contents", "Other lists of postmortems", "Analysis" and
  "Contributors" are not incidents and are skipped.
- Kubernetes Failure Stories (k8s.af): the GitHub repository
  ``hjacobs/kubernetes-failure-stories`` is archived and its README only
  says the list moved to Codeberg; the Codeberg copy (branch ``main``) has
  ``* [Title - Company - kind year](link)`` items with nested
  ``* involved: ...`` and ``* impact: ...`` lines. Category "Kubernetes".

The list is cached in ``~/.agents/career/postmortems-cache.json`` with the
day it was fetched and refreshed weekly; offline, the cache is used. Your
practice (drills, last score, card number) is in
``~/.agents/career/postmortems.json``.

The pick is weighted toward the goal: distributed systems, databases,
config and deploy, network partitions and capacity, plus the failure
patterns ``study.siteindex_star_pair`` already knows (no second list).
Unpractised incidents first.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.career import store
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks

Fetch = Callable[[str], bytes]


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    parse: Callable[[str], list[dict[str, str]]]


@dataclass(frozen=True)
class Entry:
    key: str
    source: str
    category: str
    company: str
    url: str
    summary: str


REFRESH_DAYS = 7
SUMMARY_CAP = 900  # characters kept of one summary
SKIP_SECTIONS = {"table of contents", "other lists of postmortems", "analysis",
                 "contributors"}  # fmt: skip
_LINK = re.compile(r"^\[([^\]]+)\]\((\S+?)\)[.:,]?\s*(.*)$", re.S)
_ITEM = re.compile(r"^\*\s+\[([^\]]+)\]\((\S+?)\)\s*$")
_SUB = re.compile(r"^\s+\*\s+(involved|impact|impace)\s*:\s*(.*)$", re.I)

# Goal topics: what a senior distributed-systems loop asks about.
GOALS: dict[str, re.Pattern[str]] = {
    name: re.compile(rx, re.I)
    for name, rx in (
        ("distributed systems", r"distributed|replica\w*|consensus|quorum|leader|"
         r"split[- ]brain|raft|paxos|zookeeper|etcd|kafka|queue|cascad\w*|"
         r"failover|thundering herd|retr(?:y|ies)"),
        ("databases", r"database|postgres\w*|mysql|mongo\w*|redis|\bsql\b|"
         r"index|schema|migration|replication|cassandra|dynamo\w*"),
        ("config and deploy", r"config\w*|deploy\w*|rollout|release|"
         r"roll(?:ed)? ?back|feature flag|upgrade"),
        ("network partitions", r"partition|\bbgp\b|\bdns\b|network|router|"
         r"routing|packet|connectivity|latency"),
        ("capacity", r"capacity|overload\w*|traffic|spike|throttl\w*|exhaust\w*|"
         r"out of memory|\bcpu\b|disk|rate limit\w*|load"),
    )
}  # fmt: skip
CATEGORY_WEIGHT = {"config errors": 3, "database": 3, "conflicts": 2,
                   "kubernetes": 2, "time": 1,
                   "hardware/power failures": 1}  # fmt: skip


# ------------------------------------------------------------------ parsing
def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip().strip('"').strip()
    return text[:SUMMARY_CAP]


def parse_danluu(md: str) -> list[dict[str, str]]:
    """Entries of Dan Luu's README: one per ``[Company](link). text``
    paragraph under a category heading."""
    out: list[dict[str, str]] = []
    category = ""
    for block in re.split(r"\n\s*\n", md):
        block = block.strip()
        head = re.match(r"^#{2,3}\s+(.+)$", block.splitlines()[0]) if block else None
        if head:
            category = head[1].strip()
            block = "\n".join(block.splitlines()[1:]).strip()
        if not category or category.lower() in SKIP_SECTIONS or not block:
            continue
        m = _LINK.match(block)
        if not m or not m[3].strip():
            continue  # a link with no summary, or prose
        out.append(
            {
                "category": category,
                "company": m[1].strip(),
                "url": m[2].strip(),
                "summary": _clean(m[3]),
            }
        )
    return out


def parse_k8s(md: str) -> list[dict[str, str]]:
    """Entries of the Kubernetes Failure Stories README."""
    out: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for line in md.splitlines():
        if line.startswith("# ") and out:
            break  # "# Why", "# Contributing": the list is over
        item = _ITEM.match(line.rstrip())
        if item:
            parts = [p.strip() for p in item[1].split(" - ")]
            company = parts[-2] if len(parts) >= 3 else parts[-1]
            cur = {
                "category": "Kubernetes",
                "company": company,
                "url": item[2],
                "summary": parts[0],
                "involved": "",
                "impact": "",
            }
            out.append(cur)
            continue
        sub = _SUB.match(line)
        if sub and cur is not None:
            key = "involved" if sub[1].lower() == "involved" else "impact"
            cur[key] = sub[2].strip().rstrip(",")
    rows = []
    for r in out:
        text = r["summary"] + "."
        if r["involved"]:
            text += f" Involved: {r['involved']}."
        if r["impact"]:
            text += f" Impact: {r['impact']}."
        rows.append({k: r[k] for k in ("category", "company", "url")} | {
            "summary": _clean(text)})  # fmt: skip
    return rows


SOURCES = (
    Source(
        "danluu",
        "https://raw.githubusercontent.com/danluu/post-mortems/master/README.md",
        parse_danluu,
    ),
    Source(
        "k8s.af",
        "https://codeberg.org/hjacobs/kubernetes-failure-stories/raw/branch/main/"
        "README.md",
        parse_k8s,
    ),
)


def entries_of(source: str, rows: list[dict[str, str]]) -> list[Entry]:
    return [
        Entry(
            store.short_id(source, r["url"], r["summary"][:80]),
            source,
            r["category"],
            r["company"],
            r["url"],
            r["summary"],
        )
        for r in rows
    ]


# -------------------------------------------------------------------- cache
def cache_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "postmortems-cache.json"


def practice_path(paths: HubPaths) -> Path:
    return store.career_dir(paths) / "postmortems.json"


def _default_fetch(url: str) -> bytes:
    from workgraph.agents.hub.feeds import fetch

    return fetch(url)


def stale(cache: dict[str, Any], now: dt.datetime) -> bool:
    try:
        got = dt.datetime.fromisoformat(str(cache.get("fetched") or ""))
    except ValueError:
        return True
    return now - got >= dt.timedelta(days=REFRESH_DAYS)


def load(
    paths: HubPaths,
    now: dt.datetime | None = None,
    fetch: Fetch | None = None,
    refresh: bool = False,
    log: Callable[[str], None] = lambda _m: None,
) -> list[Entry]:
    """Every entry, fetched again when the cache is a week old (or
    ``refresh``); a source that cannot be read keeps its cached entries."""
    now = now or clock.local()
    cache = store.read_obj(cache_path(paths))
    sources: dict[str, Any] = dict(cache.get("sources") or {})
    if refresh or stale(cache, now) or not sources:
        got_any = False
        for src in SOURCES:
            try:
                md = (fetch or _default_fetch)(src.url).decode("utf-8", "replace")
                rows = src.parse(md)
            except (OSError, ValueError) as exc:
                log(f"{src.name}: not refreshed ({str(exc)[:100]}); using the cache")
                continue
            if not rows:
                log(f"{src.name}: no entries found (format changed?); using the cache")
                continue
            sources[src.name] = {"fetched": store.now_iso(now), "entries": rows}
            got_any = True
        if got_any:
            store.write_obj(
                cache_path(paths),
                {"fetched": store.now_iso(now), "sources": sources},
            )
    out: list[Entry] = []
    for name, data in sources.items():
        rows = [r for r in (data or {}).get("entries") or [] if isinstance(r, dict)]
        out += entries_of(name, rows)
    if not out:
        raise ValueError(
            "no postmortem list yet and it could not be fetched: connect to the "
            "internet once and run `career stories postmortem --list`"
        )
    return out


# ----------------------------------------------------------------- practice
def practice(paths: HubPaths) -> dict[str, Any]:
    data = store.read_obj(practice_path(paths))
    if not isinstance(data.get("done"), dict):
        data["done"] = {}
    return data


def save_practice(paths: HubPaths, data: dict[str, Any]) -> None:
    store.write_obj(practice_path(paths), data)


def goals_of(e: Entry) -> list[str]:
    text = f"{e.category} {e.summary}"
    return [g for g, rx in GOALS.items() if rx.search(text)]


def weight(e: Entry) -> float:
    """1 + the category's weight + 2 per goal topic + 1 per failure pattern."""
    patterns = feature_hooks.load("study.siteindex_star_pair").patterns

    w = 1.0 + CATEGORY_WEIGHT.get(e.category.lower(), 0)
    w += 2 * len(goals_of(e))
    return w + len(patterns(e.summary))


def in_category(entries: list[Entry], category: str) -> list[Entry]:
    want = category.strip().lower()
    return [e for e in entries if want in e.category.lower()] if want else entries


def pick(
    entries: list[Entry], done: dict[str, Any], rng: random.Random
) -> Entry | None:
    """An entry never practised, weighted toward the goal; when all were,
    one of the least practised."""
    if not entries:
        return None
    fresh = [e for e in entries if e.key not in done]
    if not fresh:
        least = min(int((done.get(e.key) or {}).get("drills", 0)) for e in entries)
        fresh = [
            e for e in entries if int((done.get(e.key) or {}).get("drills", 0)) == least
        ]
    return rng.choices(fresh, weights=[weight(e) for e in fresh], k=1)[0]


def categories(
    entries: list[Entry], done: dict[str, Any]
) -> list[tuple[str, int, int]]:
    """(category, entries, practised) in first-seen order."""
    seen: dict[str, list[int]] = {}
    for e in entries:
        row = seen.setdefault(e.category, [0, 0])
        row[0] += 1
        row[1] += int(e.key in done)
    return [(c, n, p) for c, (n, p) in seen.items()]


def to_json(e: Entry) -> dict[str, str]:
    return asdict(e)

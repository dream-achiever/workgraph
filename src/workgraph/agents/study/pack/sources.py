# SPDX-License-Identifier: Apache-2.0
"""Source registry that keeps itself working and gets better (ADR-0077 §13).

- *Registry*: ``sources.toml`` (ships with workgraph, so it updates with
  releases) + ``~/.agents/study/sources.toml`` (add, override, ``enabled =
  false``) + sources discovered on their own (below).
- *Self-healing*: each read updates ``sources-state.json``. After
  ``HEAL_AFTER`` failures in a row the site's home page is asked for its
  advertised feed (``<link rel=alternate>``); a different working URL replaces
  the old one. Without one the source rests ``REST_DAYS`` days, then is tried
  again. A source that answers but has had no item for ``STALE_DAYS`` is shown
  as stale.
- *Self-tuning*: every fact-check of an answer grounded in a source is in the
  quality ledger; a source whose answers needed many confirmed fixes ranks
  lower (``quality``), one with clean answers ranks higher.
- *Self-updating*: a site that the aggregator (Hacker News, 200+ points) links
  ``DISCOVER_MIN`` times in the window and that advertises a feed is added as a
  ``community`` source (never enough alone: see ``fresh.corroborated``), at
  most ``DISCOVER_MAX`` in total; ``study sources`` lists them.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import tomllib
import urllib.parse
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.study import feeds
from workgraph.agents.study.config import read_obj, read_rows, study_dir
from workgraph.state import write_text_atomic

# in the study folder (ADR-0110)
BUILTIN = Path(__file__).parent.parent / "sources.toml"
TIERS = ("official", "papers", "expert", "aggregator", "community")
TRUST = {"official": 1.0, "papers": 0.8, "expert": 0.9, "aggregator": 0.7,
         "community": 0.5}  # fmt: skip
HEAL_AFTER = 3
REST_DAYS = 7
STALE_DAYS = 90
DISCOVER_MIN = 3
DISCOVER_MAX = 20
WORKERS = 8

Log = Callable[[str], None]


def state_path(paths: HubPaths) -> Path:
    return study_dir(paths) / "sources-state.json"


def load_state(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(state_path(paths))
    for key in ("health", "discovered"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def save_state(paths: HubPaths, state: dict[str, Any]) -> None:
    path = state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, indent=2) + "\n")


def _read(path: Path) -> dict[str, dict[str, Any]]:
    """``[sources.<name>]`` tables of ``path``; a file with a typo is reported
    and skipped, so one bad edit never stops every feed."""
    if not path.is_file():
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8")).get("sources")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        print(f"study: {path} skipped: {exc}", file=sys.stderr)
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def registry(
    paths: HubPaths, state: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Enabled sources: built-in, then discovered, then the developer's file."""
    merged: dict[str, dict[str, Any]] = {}
    found = (state or load_state(paths)).get("discovered") or {}
    for layer in (_read(BUILTIN), found, _read(study_dir(paths) / "sources.toml")):
        for name, raw in layer.items():
            merged[name] = {**merged.get(name, {}), **dict(raw), "name": name}
    out = []
    for src in merged.values():
        src.setdefault("kind", "rss")
        src.setdefault("tier", "community")
        src.setdefault("topics", ["ai"])
        if src.get("enabled", True) and src["tier"] in TIERS and src.get("url"):
            out.append(src)
    return out


def _resting(h: dict[str, Any], today: dt.date) -> bool:
    until = h.get("rest_until")
    return bool(until) and today < dt.date.fromisoformat(str(until))


def quality(paths: HubPaths) -> dict[str, float]:
    """Per source: 1 / (1 + confirmed errors per answer), from the ledger."""
    from workgraph.agents.study.pack.improve import ledger_path

    answers: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    path = ledger_path(paths)
    if not path.is_file():
        return {}
    seen: set[tuple[str, str, str]] = set()
    for row in read_rows(path):
        key = (str(row.get("at")), str(row.get("pack")), str(row.get("q")))
        if key in seen:  # one row per reviewer: count each answer once
            continue
        seen.add(key)
        for name in row.get("sources") or []:
            answers[name] += 1
            errors[name] += int(row.get("confirmed") or 0)
    return {n: 1.0 / (1.0 + errors[n] / answers[n]) for n in answers if answers[n]}


def _site(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    return f"{u.scheme}://{u.netloc}/"


def _heal(
    src: dict[str, Any], h: dict[str, Any], today: dt.date, get: feeds.Fetch, log: Log
) -> None:
    if int(h.get("fail_streak", 0)) < HEAL_AFTER or src.get("kind") != "rss":
        return
    found = feeds.discover_feed(_site(src["url"]), get)
    if found and found != src["url"] and found != h.get("url"):
        h["url"], h["fail_streak"] = found, 0
        log(f"sources: {src['name']} moved its feed; now {found}")
        return
    h["rest_until"] = (today + dt.timedelta(days=REST_DAYS)).isoformat()
    streak = h["fail_streak"]
    log(f"sources: {src['name']} failing {streak}x; rests {REST_DAYS} days")


def _read_one(
    src: dict[str, Any], today: dt.date, days: int, get: feeds.Fetch
) -> tuple[list[feeds.Item], str]:
    try:
        return feeds.read_source(src, today, days, get), ""
    except Exception as exc:
        _report.exception("study", "_read_one", exc, expected=_report.READ_ERRORS)
        return [], f"{type(exc).__name__}: {str(exc)[:120]}"


def collect(
    paths: HubPaths,
    topics: set[str],
    today: dt.date,
    days: int,
    log: Log,
    get: feeds.Fetch = feeds.fetch,
) -> list[feeds.Item]:
    """Items of the last ``days`` days from every usable source on ``topics``;
    with ``goal_only``, none that is promotional or paid (``siteindex_promo``:
    a pricing page, a launch sale), so no pack is grounded or re-checked on
    one."""
    from workgraph.agents.study.core import promo
    from workgraph.agents.study.learnsites import sites

    drop = sites.no_promo(paths)
    state = load_state(paths)
    health: dict[str, dict[str, Any]] = state["health"]
    todo = []
    for src in registry(paths, state):
        if not topics & set(src["topics"]):
            continue
        h = health.setdefault(src["name"], {})
        if _resting(h, today):
            continue
        todo.append({**src, "url": h.get("url") or src["url"]})
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(lambda s: _read_one(s, today, days, get), todo))
    items: list[feeds.Item] = []
    for src, (got, err) in zip(todo, results, strict=True):
        h = health[src["name"]]
        h["checked"] = today.isoformat()
        if err:
            h["fail_streak"] = int(h.get("fail_streak", 0)) + 1
            h["last_error"] = err
            _heal(src, h, today, get, log)
            continue
        h.update(fail_streak=0, last_ok=today.isoformat(), items=len(got))
        h.pop("last_error", None)
        h.pop("rest_until", None)
        if got:
            h["last_item"] = max(i.date for i in got).isoformat()
        items += [i for i in got if not (drop and promo.why(i.url, i.title))]
    _discover(state, registry(paths, state), items, get, log)
    save_state(paths, state)
    log(f"sources: {len(items)} item(s) from {len(todo)} source(s) in {days} day(s)")
    return items


def _discover(
    state: dict[str, Any],
    known: list[dict[str, Any]],
    items: list[feeds.Item],
    get: feeds.Fetch,
    log: Log,
) -> None:
    found: dict[str, Any] = state["discovered"]
    if len(found) >= DISCOVER_MAX:
        return
    hosts = {urllib.parse.urlsplit(s["url"]).netloc.removeprefix("www.") for s in known}
    tried = set(state.setdefault("discover_tried", []))
    counts = Counter(
        urllib.parse.urlsplit(i.url).netloc.removeprefix("www.")
        for i in items
        if i.tier == "aggregator"
    )
    for host, n in counts.most_common():
        if n < DISCOVER_MIN or len(found) >= DISCOVER_MAX:
            break
        if not host or host in hosts or host in tried:
            continue
        tried.add(host)
        url = feeds.discover_feed(f"https://{host}/", get)
        if url:
            name = host.split(":")[0].replace(".", "-")
            found[name] = {"url": url, "tier": "community", "topics": ["ai", "backend"],
                           "discovered_from": "aggregator"}  # fmt: skip
            log(f"sources: discovered {name} ({url}) from {n} top links")
    state["discover_tried"] = sorted(tried)[-500:]


def report(paths: HubPaths, today: dt.date) -> list[str]:
    """One line per source: tier, health, last item, learned quality."""
    state = load_state(paths)
    q = quality(paths)
    lines = []
    for src in sorted(
        registry(paths, state), key=lambda s: (TIERS.index(s["tier"]), s["name"])
    ):
        h = state["health"].get(src["name"], {})
        if _resting(h, today):
            status = f"resting until {h['rest_until']} ({h.get('last_error', '')})"
        elif h.get("last_error"):
            status = f"failing x{h.get('fail_streak')}: {h['last_error']}"
        elif not h:
            status = "not read yet"
        else:
            last = h.get("last_item")
            stale = last and (today - dt.date.fromisoformat(last)).days > STALE_DAYS
            status = f"ok, newest {last or '-'}" + (" (stale)" if stale else "")
        extra = f", quality {q[src['name']]:.2f}" if src["name"] in q else ""
        found = " [discovered]" if src.get("discovered_from") else ""
        lines.append(f"{src['tier']:10} {src['name']}{found}: {status}{extra}")
    return lines

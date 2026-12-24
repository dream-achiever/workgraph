# SPDX-License-Identifier: Apache-2.0
"""Learning sites that look after themselves (``--sites-auto``, default on).

The daily study run calls ``run`` after it syncs the due sites:

- **find**: about once a week your browser bookmarks are read again
  (``sites_bookmarks.py``); a few new candidates are checked for a readable
  article and the ones that pass are added. A site you bookmark today is
  studied from next week without a command.
- **repair**: every sync result goes into a health ledger. A site limited to
  some paths that gives nothing twice is widened to the whole site (blogs
  move); a site added here that gives nothing four syncs in a row is removed
  and tried again after ``RETRY_DAYS``. Sites you added are never removed: you
  get one note in the repair journal instead. Offline runs count for nothing.
- **improve**: the pages that back the answers are counted per site
  (``record_use``). A site added here that backs no answer in ``UNUSED_DAYS``
  is retired, and new candidates in the fields that proved useful are checked
  first. Rejected hosts are remembered, so the same noise is not checked again.

Every action is a line in ``study heal`` (``heal.jsonl``); ``study sites
health`` shows the ledger.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph import clock, report
from workgraph.agents.context import HubPaths
from workgraph.agents.study.config import read_obj, write_json
from workgraph.agents.study.feeds import Fetch, fetch
from workgraph.agents.study.learnsites import sites

Log = Callable[[str], None]
FIND_DAYS = 7  # bookmarks read again after this many days
CHECKS_PER_RUN = 6  # new candidates checked per run (in parallel)
WIDEN_AFTER = 2  # empty syncs before a path-limited site is widened
DROP_AFTER = 4  # empty syncs before a site added here is removed
RETRY_DAYS = 60  # a rejected or removed host is checked again after this
UNUSED_DAYS = 90  # a site added here that backs no answer is retired
AUTO = "bookmarks"  # source of the sites this module adds (and may remove)
HOME: Callable[[], Path] = Path.home  # where the browsers keep bookmarks (tests)


def ledger_path(paths: HubPaths) -> Path:
    return sites.library_dir(paths) / "health.json"


def load(paths: HubPaths) -> dict[str, Any]:
    data = read_obj(ledger_path(paths))
    if not isinstance(data.get("hosts"), dict):  # missing or damaged: start over
        data["hosts"] = {}
    return data


def _save(paths: HubPaths, data: dict[str, Any]) -> None:
    write_json(ledger_path(paths), data)


def _note(paths: HubPaths, kind: str, msg: str, log: Log) -> None:
    from workgraph.agents.study.core import upcall

    heal = upcall.module("workgraph.agents.study.pack.heal")

    heal.note(paths, kind, msg)
    log(f"self-repair: {msg}")


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


# --------------------------------------------------------------------- usage
def record_use(paths: HubPaths, hosts: set[str], today: dt.date | None = None) -> None:
    """Sites whose saved pages back an answer today."""
    if not hosts:
        return
    today = today or clock.today()
    data = load(paths)
    for host in hosts:
        row = data["hosts"].setdefault(host, {"source": "you"})
        row["used"] = int(row.get("used") or 0) + 1
        row["last_used"] = today.isoformat()
    _save(paths, data)


def field_weights(data: dict[str, Any]) -> Counter[str]:
    """Fields of the sites that backed answers, by how often."""
    out: Counter[str] = Counter()
    for row in data["hosts"].values():
        for topic in row.get("topics") or []:
            out[str(topic)] += int(row.get("used") or 0)
    return +out


# -------------------------------------------------------------------- repair
def _remove(
    paths: HubPaths, data: dict[str, Any], host: str, why: str, today: dt.date
) -> None:
    for s in sites.load(paths):
        if sites.host_of(s["url"]) == host:
            sites.remove(paths, s["url"])
    row = data["hosts"].setdefault(host, {})
    row.update(verdict="rejected", reason=why, retry=_later(today, RETRY_DAYS))


def _later(today: dt.date, days: int) -> str:
    return (today + dt.timedelta(days=days)).isoformat()


def _widen(paths: HubPaths, host: str) -> bool:
    rows = sites.load(paths)
    changed = False
    for s in rows:
        if sites.host_of(s["url"]) == host and s["paths"] and s["kind"] == "sitemap":
            s["paths"], changed = [], True
    if changed:
        sites.save(paths, rows)
        state = read_obj(sites._state_path(paths))
        state.pop(host, None)  # due again: read it whole on the next run
        write_json(sites._state_path(paths), state)
    return changed


def after_sync(
    paths: HubPaths,
    results: dict[str, dict[str, int]],
    today: dt.date | None = None,
    log: Log = lambda m: None,
) -> list[str]:
    """Judge one sync's results; the repairs made."""
    today = today or clock.today()
    data = load(paths)
    done = []
    for host, counts in results.items():
        row = data["hosts"].setdefault(host, {"source": "you"})
        if counts.get("kept") or counts.get("unchanged"):
            row["fails"] = 0
            continue
        row["fails"] = fails = int(row.get("fails") or 0) + 1
        if fails >= WIDEN_AFTER and not row.get("widened") and _widen(paths, host):
            row["widened"] = today.isoformat()
            _note(paths, "site-widened",
                  f"{host} gave no readable page {fails} times; reading the "
                  "whole site instead of its paths", log)  # fmt: skip
            done.append(f"widened {host}")
        elif fails >= DROP_AFTER and row.get("source") == AUTO:
            _remove(paths, data, host, f"no readable page in {fails} syncs", today)
            _note(paths, "site-removed",
                  f"{host} gave no readable page in {fails} syncs; removed, "
                  f"checked again after {RETRY_DAYS} days", log)  # fmt: skip
            done.append(f"removed {host}")
        elif fails == DROP_AFTER:  # yours: tell once, never remove
            _note(paths, "site-empty",
                  f"{host} gave no readable page in {fails} syncs; check it "
                  "or `study sites remove` it", log)  # fmt: skip
    _save(paths, data)
    return done


def retire_unused(
    paths: HubPaths, today: dt.date | None = None, log: Log = lambda m: None
) -> list[str]:
    """Sites added here that backed no answer in ``UNUSED_DAYS``."""
    today = today or clock.today()
    data = load(paths)
    have = {sites.host_of(s["url"]) for s in sites.load(paths)}
    out = []
    for host, row in list(data["hosts"].items()):
        added = _date(row.get("added"))
        if row.get("source") != AUTO or row.get("verdict") != "added" or not added:
            continue
        last = _date(row.get("last_used")) or added
        if host in have and (today - last).days >= UNUSED_DAYS:
            why = f"backed no answer in {UNUSED_DAYS} days"
            _remove(paths, data, host, why, today)
            _note(paths, "site-retired", f"{host} {why}; retired", log)
            out.append(host)
    _save(paths, data)
    return out


# ---------------------------------------------------------------------- find
def _decided(row: dict[str, Any], today: dt.date) -> bool:
    if row.get("verdict") == "added":
        return True
    retry = _date(row.get("retry"))
    return bool(retry and retry > today)


def find(
    paths: HubPaths,
    today: dt.date | None = None,
    log: Log = lambda m: None,
    get: Fetch = fetch,
    home: Path | None = None,
    resolves: Callable[[str], bool] = sites._resolves,
    checks: int = CHECKS_PER_RUN,
) -> list[str]:
    """New learning sites from the bookmarks (at most every ``FIND_DAYS``)."""
    from workgraph.agents.study.learnsites import sites_bookmarks as bm
    from workgraph.agents.study.learnsites import sites_catalog as cat

    today = today or clock.today()
    data = load(paths)
    last = _date(data.get("found"))
    if last and (today - last).days < FIND_DAYS:
        return []
    marks = [b for _, f in bm.files(home or HOME()) for b in bm.read(f)]
    skip = {sites.host_of(s["url"]) for s in sites.load(paths)}
    skip |= sites.removed(paths)  # you removed them: never suggest them again
    skip |= {sites.host_of(r["url"]) for r in cat.load()}
    skip |= {h for h, row in data["hosts"].items() if _decided(row, today)}
    found = bm.suggest(marks, cat.fields(), skip)
    weights = field_weights(data)
    total = sum(weights.values()) or 1
    found.sort(  # fields that backed answers before go first
        key=lambda s: -s.score * (1 + sum(weights[f] for f in s.fields) / total)
    )
    todo = found[: max(0, checks)]
    if todo and not any(resolves(s.host) for s in todo[:2]):
        log("sites auto: offline; bookmarks are checked on a later run")
        return []
    kept = {s.host for s in bm.check_all(todo, get, log=log)}
    added = []
    for s in todo:
        row = data["hosts"].setdefault(s.host, {})
        row.update(source=AUTO, checked=today.isoformat(), topics=s.row()["topics"])
        if s.host in kept:
            sites.add(paths, s.url, s.paths, "expert")
            row.update(verdict="added", added=today.isoformat(), reason=s.readable)
            added.append(s.host)
        else:
            row.update(verdict="rejected", reason="no readable article",
                       retry=_later(today, RETRY_DAYS))  # fmt: skip
    data["found"] = today.isoformat()
    _save(paths, data)
    if added:
        _note(paths, "sites-found",
              f"added {len(added)} learning site(s) from your bookmarks: "
              + ", ".join(added), log)  # fmt: skip
    return added


def run(
    paths: HubPaths,
    results: dict[str, dict[str, int]],
    today: dt.date | None = None,
    log: Log = lambda m: None,
    **find_kw: Any,
) -> None:
    """Repair, retire and find; one failing step never stops the others.
    ``find_kw`` goes to ``find`` (``home``, ``get``, ``resolves``)."""
    steps: list[Callable[[], Any]] = [
        lambda: after_sync(paths, results, today, log),
        lambda: retire_unused(paths, today, log),
        lambda: find(paths, today, log, **find_kw),
    ]
    for step in steps:
        try:
            step()
        except Exception as exc:  # the day's pack matters more than the library
            report.exception("study-sites", "run", exc, expected=report.READ_ERRORS)
            log(f"sites auto: {type(exc).__name__}: {str(exc)[:120]}")

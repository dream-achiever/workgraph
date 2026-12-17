# SPDX-License-Identifier: Apache-2.0
"""Site index log by period: hour, day, week, month, year.

The site index already writes a lot (job log, feature spans, schedule
history, each site's pages, the doctor's daily snapshot), but none of it
lasts: the feature log keeps 30 days, the schedule history is cut, and a
page counts only on the day it was *last* read. So a week, a month or a
year of the index could not be judged. This module folds every closed
hour and day into a small JSON summary that stays (hours 30 days, days for
good); weeks and months are built from days, years from months
(period keys and bounds: ``health.periods``).

A summary of the site index holds:

- ``jobs``: runs of each site job by status (schedule history);
- ``subs``: each sub-feature (crawl, goal upkeep, cards, site doctor, its
  goal and page audits, sign-in, alive check, heal, status) with runs,
  failed, stopped at a time limit, seconds and the longest run (spans);
- ``fps``: each failure kind (sub-feature + error, numbers taken out);
- days only: ``pages`` read / failed by kind / healed, idle hours by cause,
  slice stop reasons, unreachable sites and sign-in timeouts
  (``siteindex_daily``), and the index totals the doctor saw that day.

Reading files only; nothing is changed but the summaries.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.health import periods as P
from workgraph.agents.study import siteindex_store as store

JOBS = ("study-sites", "study-sites-status", "study-sites-alive")
INDEX_JOB = "study-sites"
FAILED = ("fail", "timeout")  # plus every ``exit:N``
STOPPED = "stopped"
MAX_FPS = 20
TEXT_CHARS = 200
TOTAL_KEYS = ("ok", "queued", "failed", "fixable", "refused")

Summary = dict[str, Any]


def folder(paths: HubPaths, kind: str = "") -> Path:
    base = store.root(paths) / "watch"
    return base / kind if kind else base


def file(paths: HubPaths, kind: str, key: str, ext: str = "json") -> Path:
    return folder(paths, kind) / f"{key}.{ext}"


def empty(kind: str, key: str) -> Summary:
    start, end = P.bounds(kind, key)
    return {
        "v": 1,
        "kind": kind,
        "key": key,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "partial": False,
        "jobs": {},  # job -> {status: n}
        "subs": {},  # sub-feature -> {runs, failed, stopped, secs, max_secs}
        "fps": {},  # fingerprint -> {sub, text, count, first, last}
        "pages": {"read": 0, "failed": {}, "healed": 0},
        "idle": {},  # offline / held / asleep -> hours
        "stops": {},  # slice stop reason -> n
        "unreachable": 0,
        "signin_timeouts": 0,
        "totals": {},  # the doctor's snapshot of the last day in the period
        "days_with_pages": 0,
        "fail_days": [],
        "parts": 0,
        "missing": [],
    }


# ---- what an event says ----------------------------------------------------------
def sub_of(event: dict[str, Any]) -> str:
    """``study-sites/agents.study.site.index/crawl`` -> ``index/crawl``; the
    scheduler's own line (no span) -> ``<job> (scheduler)``."""
    job = str(event.get("job") or "")
    path = str(event.get("path") or "")
    if path == job or not path.startswith(job + "/"):
        return f"{job} (scheduler)"
    return path[len(job) + 1 :].replace("agents.study.site.", "")


def failed(outcome: str) -> bool:
    return outcome in FAILED or outcome.startswith("exit:")


def _fp(sub: str, text: str) -> str:
    import hashlib

    from workgraph.agents.health import issues

    raw = f"{sub}|{issues.normalise(text)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:8]


STOP_NEAR_S = 120  # a stopped span this close before a timeout line is its run


def _where_stopped(events: list[dict[str, Any]], timeout: dict[str, Any]) -> str:
    """The innermost sub-feature the scheduler stopped (its timeout line
    carries no run id: the stopped spans of the same job just before it)."""
    try:
        at = dt.datetime.fromisoformat(str(timeout.get("at")))
    except ValueError:
        return sub_of(timeout)
    best = ""
    for e in events:
        if e.get("outcome") != STOPPED or e.get("job") != timeout.get("job"):
            continue
        try:
            gap = (at - dt.datetime.fromisoformat(str(e.get("at")))).total_seconds()
        except ValueError:
            continue
        if 0 <= gap <= STOP_NEAR_S and sub_of(e).count("/") >= best.count("/"):
            best = sub_of(e)
    return best or sub_of(timeout)


def _in(at: object, start: dt.datetime, end: dt.datetime) -> bool:
    try:
        t = dt.datetime.fromisoformat(str(at))
    except ValueError:
        return False
    return start <= t < end


# ---- one hour or day from the raw files -------------------------------------------
def summarise(
    kind: str,
    key: str,
    events: Iterable[dict[str, Any]],
    history: Iterable[dict[str, Any]],
    now: dt.datetime,
) -> Summary:
    """Jobs, sub-features and failure kinds of one hour or day."""
    out = empty(kind, key)
    start, end = P.bounds(kind, key)
    if end > now:
        end, out["partial"] = now, True
    mine = [
        e
        for e in events
        if e.get("job") in JOBS
        and e.get("ev") == "end"
        and _in(e.get("at"), start, end)
    ]
    subs: dict[str, dict[str, Any]] = out["subs"]
    for e in mine:
        sub, outcome = sub_of(e), str(e.get("outcome") or "")
        row = subs.setdefault(
            sub, {"runs": 0, "failed": 0, "stopped": 0, "secs": 0.0, "max_secs": 0.0}
        )
        row["runs"] += 1
        secs = float(e.get("secs") or 0.0)
        row["secs"] = round(row["secs"] + secs, 1)
        row["max_secs"] = max(row["max_secs"], round(secs, 1))
        row["stopped"] += outcome == STOPPED
        if not failed(outcome):
            continue
        row["failed"] += 1
        if e.get("inner"):
            continue  # the same error, raised again by a parent span
        where = sub
        if outcome == "timeout":  # the scheduler's line: name where it stopped
            where = _where_stopped(mine, e)
        msg = str(e.get("msg") or e.get("kind") or outcome)
        text = f"{where}: {e.get('kind') or outcome}: {msg}"[:TEXT_CHARS]
        fp = _fp(where, f"{e.get('kind') or outcome} {msg}")
        got = out["fps"].setdefault(
            fp,
            {"sub": where, "text": text, "count": 0, "first": e["at"], "last": ""},
        )
        got["count"] += 1
        got["last"] = max(got["last"], str(e["at"]))
    for r in history:
        if r.get("job") in JOBS and _in(r.get("started"), start, end):
            job = out["jobs"].setdefault(str(r["job"]), {})
            st = str(r.get("status") or "unknown")
            job[st] = job.get(st, 0) + 1
    out["fps"] = _top(out["fps"])
    out["parts"] = 1
    if kind == "day" and bad_runs(out):
        out["fail_days"] = [key]
    return out


def add_day(s: Summary, day: Any, totals: dict[str, int]) -> Summary:
    """Pages, idle causes and index totals of a closed day (``day`` is a
    ``siteindex_daily.Day``; ``totals`` the doctor's snapshot sums)."""
    s["pages"] = {
        "read": int(day.read),
        "failed": dict(day.failed),
        "healed": int(day.healed),
    }
    s["idle"] = {k: round(v, 1) for k, v in day.idle.items()}
    s["stops"] = dict(day.stops)
    s["unreachable"] = len(day.unreachable)
    s["signin_timeouts"] = len(day.signin_timeouts)
    s["totals"] = dict(totals)
    s["days_with_pages"] = 1
    if (
        s["pages"]["read"] == 0
        and index_runs(s, "ok")
        and s["key"] not in s["fail_days"]
    ):
        s["fail_days"].append(s["key"])
    return s


def totals_of(snapshot: dict[str, dict[str, Any]]) -> dict[str, int]:
    """Index totals from one doctor snapshot (``doctor/days/<day>.json``)."""
    if not snapshot:
        return {}
    out = {k: 0 for k in TOTAL_KEYS}
    for row in snapshot.values():
        for k in TOTAL_KEYS:
            try:
                out[k] += int(row.get(k) or 0)
            except (TypeError, ValueError):
                continue
    out["sites"] = len(snapshot)
    return out


def snapshot(paths: HubPaths, day: str) -> dict[str, dict[str, Any]]:
    from workgraph.agents.study import siteindex_doctor as doctor

    try:
        data = json.loads(
            (doctor.folder(paths) / "days" / f"{day}.json").read_text("utf-8")
        )
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ---- counts used by the audit and the report ---------------------------------------
def index_runs(s: Summary, status: str = "") -> int:
    runs = s["jobs"].get(INDEX_JOB, {})
    return int(runs.get(status, 0)) if status else sum(runs.values())


def bad_runs(s: Summary) -> int:
    """Job runs that failed, and sub-features that failed (not stopped)."""
    jobs = sum(v.get("failed", 0) for v in s["jobs"].values())
    subs = sum(v["failed"] for k, v in s["subs"].items() if "(scheduler)" not in k)
    return int(jobs + subs)


def failed_pages(s: Summary) -> int:
    return sum(s["pages"]["failed"].values())


def _top(fps: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    keep = sorted(fps.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:MAX_FPS]
    return dict(keep)


def _add_counts(a: dict[str, Any], b: dict[str, Any]) -> None:
    for k, v in b.items():
        a[k] = round(a.get(k, 0) + v, 1) if isinstance(v, float) else a.get(k, 0) + v


def combine(kind: str, key: str, parts: list[Summary], missing: list[str]) -> Summary:
    """A week or month from days, a year from months."""
    out = empty(kind, key)
    for p in parts:  # oldest first: the last day's totals win
        out["partial"] = out["partial"] or bool(p.get("partial"))
        out["parts"] += int(p.get("parts", 1))
        for job, sts in p.get("jobs", {}).items():
            _add_counts(out["jobs"].setdefault(job, {}), sts)
        for sub, row in p.get("subs", {}).items():
            mine = out["subs"].setdefault(
                sub,
                {"runs": 0, "failed": 0, "stopped": 0, "secs": 0.0, "max_secs": 0.0},
            )
            for k in ("runs", "failed", "stopped", "secs"):
                mine[k] = round(mine[k] + row.get(k, 0), 1)
            mine["max_secs"] = max(mine["max_secs"], row.get("max_secs", 0))
        for fp, row in p.get("fps", {}).items():
            mine = out["fps"].get(fp)
            if mine is None:
                out["fps"][fp] = dict(row)
                continue
            mine["count"] += row["count"]
            mine["first"] = min(mine["first"], row["first"])
            mine["last"] = max(mine["last"], row["last"])
        pages = p.get("pages", {})
        out["pages"]["read"] += int(pages.get("read", 0))
        out["pages"]["healed"] += int(pages.get("healed", 0))
        _add_counts(out["pages"]["failed"], pages.get("failed", {}))
        _add_counts(out["idle"], p.get("idle", {}))
        _add_counts(out["stops"], p.get("stops", {}))
        for n in ("unreachable", "signin_timeouts", "days_with_pages"):
            out[n] += int(p.get(n, 0))
        if p.get("totals"):
            out["totals"] = dict(p["totals"])
        out["fail_days"] += [
            d for d in p.get("fail_days", []) if d not in out["fail_days"]
        ]
        out["missing"] += list(p.get("missing", []))
    out["fps"] = _top(out["fps"])
    out["missing"] += missing
    return out


# ---- storage --------------------------------------------------------------------
def load(paths: HubPaths, kind: str, key: str) -> Summary | None:
    try:
        data = json.loads(file(paths, kind, key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("key") == key else None


def save(paths: HubPaths, s: Summary) -> Path:
    path = file(paths, s["kind"], s["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(s, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return path


def prune_hours(paths: HubPaths, now: dt.datetime) -> int:
    cutoff = P.key_of("hour", now - dt.timedelta(days=P.HOUR_KEEP_DAYS))
    gone = 0
    d = folder(paths, "hour")
    for f in d.glob("*.*") if d.is_dir() else []:
        if f.stem < cutoff:
            f.unlink(missing_ok=True)
            gone += 1
    return gone

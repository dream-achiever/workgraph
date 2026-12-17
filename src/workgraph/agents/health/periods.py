# SPDX-License-Identifier: Apache-2.0
"""Period summaries: hour, day, week, month, year (ADR-0100).

The raw evidence does not last: the feature log keeps 30 days
(``featurelog.KEEP_DAYS``) and the schedule history is cut in half past
512 KB. A month or a year can only be judged from what is kept, so every
closed hour and day is folded into a small JSON summary that stays
(hours for :data:`HOUR_KEEP_DAYS` days, days for good). Weeks and months
are built from day summaries, years from month summaries.

A summary counts runs and failed runs per feature (the feature log), runs
per job and status (the schedule history), the failure kinds by
fingerprint, the issues the ledger opened, reopened and fixed, and the
automatic fixes made. Building one reads files only; nothing is changed.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

KINDS = ("hour", "day", "week", "month", "year")
MAX_FPS = 30  # failure kinds kept per summary, most frequent first
TEXT_CHARS = 200
HOUR_KEEP_DAYS = 30
ISSUE_STATES = ("open", "reopened", "fixed", "quiet")

Summary = dict[str, Any]


# ---- keys and bounds ------------------------------------------------------------
def start_of(kind: str, t: dt.datetime) -> dt.datetime:
    day = dt.datetime.combine(t.date(), dt.time())
    if kind == "hour":
        return t.replace(minute=0, second=0, microsecond=0)
    if kind == "day":
        return day
    if kind == "week":
        return day - dt.timedelta(days=t.weekday())
    if kind == "month":
        return day.replace(day=1)
    if kind == "year":
        return day.replace(month=1, day=1)
    raise ValueError(f"no period {kind!r}; use one of {', '.join(KINDS)}")


def next_start(kind: str, start: dt.datetime) -> dt.datetime:
    if kind == "hour":
        return start + dt.timedelta(hours=1)
    if kind == "day":
        return start + dt.timedelta(days=1)
    if kind == "week":
        return start + dt.timedelta(days=7)
    if kind == "month":
        y, m = (
            (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
        )
        return start.replace(year=y, month=m, day=1)
    if kind == "year":
        return start.replace(year=start.year + 1, month=1, day=1)
    raise ValueError(f"no period {kind!r}; use one of {', '.join(KINDS)}")


def key_of(kind: str, t: dt.datetime) -> str:
    s = start_of(kind, t)
    if kind == "hour":
        return s.strftime("%Y-%m-%dT%H")
    if kind == "day":
        return s.date().isoformat()
    if kind == "week":
        y, w, _ = s.isocalendar()
        return f"{y}-W{w:02d}"
    if kind == "month":
        return s.strftime("%Y-%m")
    return s.strftime("%Y")


FORMATS = {  # key shapes, shown when a key is refused
    "hour": "YYYY-MM-DDTHH (2026-12-17T09)",
    "day": "YYYY-MM-DD (2026-12-17)",
    "week": "YYYY-Www (2026-W51)",
    "month": "YYYY-MM (2026-12)",
    "year": "YYYY (2026)",
}


def bounds(kind: str, key: str) -> tuple[dt.datetime, dt.datetime]:
    """[start, end) of the period ``key``; ValueError for a bad key."""
    try:
        if kind == "hour":
            s = dt.datetime.strptime(key, "%Y-%m-%dT%H")
        elif kind == "day":
            s = dt.datetime.strptime(key, "%Y-%m-%d")
        elif kind == "week":
            y, w = key.split("-W")
            s = dt.datetime.combine(
                dt.date.fromisocalendar(int(y), int(w), 1), dt.time()
            )
        elif kind == "month":
            s = dt.datetime.strptime(key, "%Y-%m")
        elif kind == "year":
            s = dt.datetime.strptime(key, "%Y")
        else:
            raise ValueError(f"no period {kind!r}")
    except ValueError as exc:
        shape = FORMATS.get(kind)
        hint = f"; use {shape}" if shape else ""
        raise ValueError(f"bad {kind} key {key!r} ({exc}){hint}") from exc
    return s, next_start(kind, s)


def prev_key(kind: str, key: str) -> str:
    return key_of(kind, bounds(kind, key)[0] - dt.timedelta(seconds=1))


def last_closed(kind: str, now: dt.datetime) -> str:
    return key_of(kind, start_of(kind, now) - dt.timedelta(seconds=1))


def closed_since(kind: str, last: str | None, now: dt.datetime, cap: int) -> list[str]:
    """Closed periods after ``last`` (oldest first, at most ``cap``, the
    newest kept); with no ``last`` only the latest closed one."""
    newest = last_closed(kind, now)
    if not last:
        return [newest]
    out: list[str] = []
    key = newest
    while key > last and len(out) < cap:  # keys of one kind sort as time
        out.append(key)
        key = prev_key(kind, key)
    return out[::-1]


# ---- summaries ------------------------------------------------------------------
def empty(kind: str, key: str) -> Summary:
    start, end = bounds(kind, key)
    return {
        "v": 1,
        "kind": kind,
        "key": key,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "partial": False,
        "runs": 0,
        "failed_runs": 0,
        "failures": 0,
        "stalls": 0,
        "features": {},  # feature -> {runs, failed}
        "jobs": {},  # job -> {status: n}
        "fps": {},  # fingerprint -> {feature, text, count, first, last}
        "issues": {s: [] for s in ISSUE_STATES},
        "fixes": 0,
        "fail_days": [],
        "parts": 0,
        "missing": [],
    }


def _in(at: object, start: dt.datetime, end: dt.datetime) -> bool:
    try:
        t = dt.datetime.fromisoformat(str(at))
    except ValueError:
        return False
    return start <= t < end


def summarise(
    kind: str,
    key: str,
    events: list[dict[str, Any]],
    history: list[dict[str, Any]],
    ledger: dict[str, Any],
    fixes_at: list[str],
    now: dt.datetime,
) -> Summary:
    """One hour or day from the raw evidence (already loaded by the caller)."""
    from workgraph.agents.health import feature_events as fe

    out = empty(kind, key)
    start, end = bounds(kind, key)
    if end > now:
        end, out["partial"] = now, True
    mine = [e for e in events if _in(e.get("at"), start, end)]
    feats: dict[str, dict[str, int]] = out["features"]
    for e in mine:  # one root span ends once per command run
        if e.get("ev") == "end" and not e.get("parent"):
            f = feats.setdefault(fe.feature_of(e), {"runs": 0, "failed": 0})
            f["runs"] += 1
            out["runs"] += 1
    failed_runs: dict[str, set[str]] = {}
    for e in fe.failures(mine, now):
        if not _in(e.get("at"), start, end):
            continue
        feat = fe.feature_of(e)
        out["failures"] += 1
        out["stalls"] += e.get("ev") == "stall"
        failed_runs.setdefault(feat, set()).add(str(e.get("run") or e.get("span")))
        fp = str(e.get("fp") or "") or fe._fp(str(e["path"]), "", str(e.get("kind")))
        row = out["fps"].setdefault(
            fp,
            {
                "feature": feat,
                "text": fe.text_of(e)[:TEXT_CHARS],
                "count": 0,
                "first": str(e["at"]),
                "last": str(e["at"]),
            },
        )
        row["count"] += 1
        row["last"] = max(row["last"], str(e["at"]))
    for feat, runs in failed_runs.items():
        f = feats.setdefault(feat, {"runs": 0, "failed": 0})
        f["failed"] = len(runs)
        f["runs"] = max(f["runs"], f["failed"])
        out["failed_runs"] += len(runs)
    out["runs"] = max(out["runs"], sum(f["runs"] for f in feats.values()))
    for r in history:
        if _in(r.get("started"), start, end):
            job = out["jobs"].setdefault(str(r.get("job")), {})
            st = str(r.get("status") or "unknown")
            job[st] = job.get(st, 0) + 1
    for iid, e in ledger.items():
        for line in getattr(e, "history", []) or []:
            stamp, _, state = str(line).partition(" ")
            known = out["issues"].get(state)
            if known is not None and iid not in known and _in(stamp, start, end):
                known.append(iid)
    out["fixes"] = sum(1 for at in fixes_at if _in(at, start, end))
    out["fps"] = _top(out["fps"])
    out["parts"] = 1
    if kind == "day" and (out["failed_runs"] or _job_fails(out)):
        out["fail_days"] = [key]
    return out


def _job_fails(s: Summary) -> int:
    return sum(j.get("failed", 0) for j in s["jobs"].values())


def _top(fps: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    keep = sorted(fps.items(), key=lambda kv: (-kv[1]["count"], kv[0]))[:MAX_FPS]
    return dict(keep)


def combine(kind: str, key: str, parts: list[Summary], missing: list[str]) -> Summary:
    """A longer period from shorter ones (days -> week/month, months -> year)."""
    out = empty(kind, key)
    for p in parts:
        out["partial"] = out["partial"] or bool(p.get("partial"))
        for n in ("runs", "failed_runs", "failures", "stalls", "fixes"):
            out[n] += int(p.get(n, 0))
        out["parts"] += int(p.get("parts", 1))
        for feat, f in p.get("features", {}).items():
            mine = out["features"].setdefault(feat, {"runs": 0, "failed": 0})
            mine["runs"] += f.get("runs", 0)
            mine["failed"] += f.get("failed", 0)
        for job, sts in p.get("jobs", {}).items():
            mine = out["jobs"].setdefault(job, {})
            for st, n in sts.items():
                mine[st] = mine.get(st, 0) + n
        for fp, row in p.get("fps", {}).items():
            mine = out["fps"].get(fp)
            if mine is None:
                out["fps"][fp] = dict(row)
                continue
            mine["count"] += row["count"]
            mine["first"] = min(mine["first"], row["first"])
            mine["last"] = max(mine["last"], row["last"])
        for st in ISSUE_STATES:
            for iid in p.get("issues", {}).get(st, []):
                if iid not in out["issues"][st]:
                    out["issues"][st].append(iid)
        out["fail_days"] += [
            d for d in p.get("fail_days", []) if d not in out["fail_days"]
        ]
        out["missing"] += list(p.get("missing", []))
    out["fps"] = _top(out["fps"])
    out["missing"] += missing
    return out


def children(kind: str, key: str, now: dt.datetime) -> tuple[str, list[str]]:
    """(child kind, child keys up to now) a week, month or year is built from."""
    start, end = bounds(kind, key)
    child = "month" if kind == "year" else "day"
    keys: list[str] = []
    t = start
    while t < min(end, now):
        keys.append(key_of(child, t))
        t = next_start(child, t)
    return child, keys


# ---- storage --------------------------------------------------------------------
def folder(paths: HubPaths, kind: str) -> Path:
    return paths.agents_dir / "health" / "periods" / kind


def file(paths: HubPaths, kind: str, key: str, ext: str = "json") -> Path:
    return folder(paths, kind) / f"{key}.{ext}"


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
    cutoff = key_of("hour", now - dt.timedelta(days=HOUR_KEEP_DAYS))
    gone = 0
    d = folder(paths, "hour")
    for f in d.glob("*.*") if d.is_dir() else []:
        if f.stem < cutoff:
            f.unlink(missing_ok=True)
            gone += 1
    return gone

# SPDX-License-Identifier: Apache-2.0
"""Hourly health watch with day, week, month and year reports (ADR-0100).

``health watch`` runs every hour (built-in job ``health-watch``):

1. **log** - every hour and day that closed since the last tick gets a
   summary (``periods.py``); weeks, months and years are built from them, so
   a year can be judged after the raw logs are gone;
2. **audit** - each period is compared with the one before it: failed-run
   rate, new failure kinds, kinds that stopped, features that got worse,
   issues opened / reopened / fixed and the issues still open;
3. **monitor** - the reports go to ``~/.agents/health/periods/<kind>/<key>.md``
   and an index of the latest ones to ``~/.agents/pending/health-periods.md``;
4. **alert** - one banner at most per closed period, only for news: a new
   failure kind or a burst this hour, a worse day, and a report for each
   closed week, month and year;
5. **fix** - the rule fixes of the daily run (``autofix``: allow-listed
   repairs and requeues of transient failures, once per failure a day) run
   every hour, so a failure is repaired within the hour, not at 21:45.
   Code changes stay with the developer: ``health sweep`` writes the fix
   session (ADR-0092: no cloud model, no headless agent).

Nothing here edits code or config; every tick is in the audit trail.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from workgraph import clock
from workgraph import report as _report
from workgraph.agents.context import HubPaths
from workgraph.agents.health import periods as P
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic

CAPS = {"hour": 48, "day": 31, "week": 5, "month": 2, "year": 1}  # catch-up per tick
HOUR_BURST = 5  # failed runs of one feature in an hour that alert
NEW_KIND_DAYS = 7  # a failure kind not seen in this many days is "new"
WORSE_MIN = 3  # failed runs a period needs before "worse" is said
WORSE_RATIO = 1.5
OPEN_LISTED = 15
ALWAYS_TELL = ("week", "month", "year")

Post = Callable[[str, str], bool]


@dataclass
class Evidence:
    """The raw files, read once per tick."""

    events: list[dict[str, Any]]
    history: list[dict[str, Any]]
    ledger: dict[str, Any]
    fixes_at: list[str]
    oldest: str = field(default="", init=False)
    _days: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = field(
        default_factory=dict, repr=False
    )

    def __post_init__(self) -> None:
        for e in self.events:  # one pass; a day or hour then reads its slice
            self._days.setdefault(str(e.get("at"))[:10], ([], []))[0].append(e)
        for r in self.history:
            self._days.setdefault(str(r.get("started"))[:10], ([], []))[1].append(r)
        firsts = [str(e.get("at")) for e in self.events[:1]]
        firsts += [str(r.get("started")) for r in self.history[:1]]
        self.oldest = min(firsts, default="")  # both files are oldest first

    def day(self, d: dt.date) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return self._days.get(d.isoformat(), ([], []))

    @classmethod
    def read(cls, paths: HubPaths, since: dt.date) -> Evidence:
        from workgraph.agents.health import feature_events, fixes, issues
        from workgraph.agents.schedule.runner import history_file

        hist: list[dict[str, Any]] = []
        try:
            lines = history_file(paths).read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (
                isinstance(row, dict)
                and str(row.get("started", "")) >= since.isoformat()
            ):
                hist.append(row)
        return cls(
            feature_events.load(paths, since),
            hist,
            issues.load(paths),
            [f.at for f in fixes.load(paths)],
        )


def build(
    paths: HubPaths,
    kind: str,
    key: str,
    now: dt.datetime,
    ev: Evidence,
    save: bool = True,
) -> P.Summary:
    """The summary of one period: stored if closed and kept, else built.

    Hours and days come from the raw evidence; a closed one is saved. Weeks
    and months combine day summaries, years month summaries; a day that is
    neither stored nor still in the raw logs is listed as ``missing``."""
    start, end = P.bounds(kind, key)
    closed = end <= now
    if closed:
        got = P.load(paths, kind, key)
        if got is not None:
            return got
    if kind in ("hour", "day"):
        events, history = ev.day(start.date())
        s = P.summarise(kind, key, events, history, ev.ledger, ev.fixes_at, now)
        quiet = not s["runs"] and not s["jobs"]
        if quiet and (not ev.oldest or ev.oldest > start.isoformat()):
            s["missing"] = [key]  # older than the kept raw logs
    else:
        child, keys = P.children(kind, key, now)
        parts, missing = [], []
        for k in keys:
            got = build(paths, child, k, now, ev, save)
            if got.get("missing") == [k]:
                missing.append(k)
            else:
                parts.append(got)
        s = P.combine(kind, key, parts, missing)
        s["partial"] = s["partial"] or not closed
    if closed and save and not s.get("missing"):
        P.save(paths, s)
    return s


# ---- audit: compare with the period before ----------------------------------------
def rate(s: P.Summary) -> float:
    return s["failed_runs"] / s["runs"] if s["runs"] else 0.0


def compare(
    cur: P.Summary,
    prev: P.Summary | None,
    seen_before: set[str],
    logged_before: bool = False,
) -> dict[str, Any]:
    """What changed: ``seen_before`` = failure kinds of the earlier days
    (a kind is new only when none of them had it); ``logged_before`` = the
    logs reach back before this period (a quiet night hour still counts)."""
    prev_fps = set((prev or {}).get("fps", {}))
    known = logged_before or bool(prev and (prev.get("runs") or prev.get("jobs")))
    # with nothing logged before, every kind would be "new": say nothing
    new = [
        fp
        for fp in cur["fps"]
        if known and fp not in prev_fps and fp not in seen_before
    ]
    gone = [fp for fp in prev_fps if fp not in cur["fps"]]
    worse = []
    for feat, f in cur["features"].items():
        before = (prev or {}).get("features", {}).get(feat, {}).get("failed", 0)
        if f["failed"] >= WORSE_MIN and f["failed"] >= WORSE_RATIO * max(before, 1):
            worse.append((feat, before, f["failed"]))
    worse.sort(key=lambda w: w[2] - w[1], reverse=True)
    return {
        "rate": rate(cur),
        "prev_rate": rate(prev) if prev else None,
        "prev_runs": (prev or {}).get("runs", 0),
        "new": new,
        "gone": gone,
        "worse": worse,
        "burst": [
            (feat, f["failed"])
            for feat, f in cur["features"].items()
            if cur["kind"] == "hour" and f["failed"] >= HOUR_BURST
        ],
    }


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def headline(s: P.Summary, c: dict[str, Any]) -> str:
    trend = ""
    if c["prev_rate"] is not None and c.get("prev_runs"):
        d = c["rate"] - c["prev_rate"]
        trend = f" ({'+' if d >= 0 else ''}{d * 100:.1f} pts vs previous)"
    jobs_failed = P._job_fails(s)
    return (
        f"{s['kind']} {s['key']}: {s['failed_runs']}/{s['runs']} runs failed "
        f"({_pct(c['rate'])}){trend}, {jobs_failed} failed job run(s), "
        f"{len(c['new'])} new failure kind(s), {len(s['issues']['fixed'])} issue(s) "
        f"fixed, {s['fixes']} automatic fix(es)"
    )


def alerts(s: P.Summary, c: dict[str, Any]) -> list[str]:
    """Lines worth a banner (empty = stay quiet)."""
    out = []
    if c["new"]:
        first = s["fps"][c["new"][0]]
        out.append(
            f"{len(c['new'])} new failure kind(s), e.g. {first['feature']}: "
            f"{first['text'][:90]}"
        )
    out += [f"{feat}: {n} failed runs this hour" for feat, n in c["burst"]]
    if s["kind"] != "hour":
        out += [
            f"{feat} worse: {a} -> {b} failed runs" for feat, a, b in c["worse"][:3]
        ]
    if s["issues"]["reopened"]:
        out.append(f"{len(s['issues']['reopened'])} issue(s) came back after a fix")
    return out


# ---- monitor: the report ------------------------------------------------------------
def render(
    s: P.Summary, prev: P.Summary | None, c: dict[str, Any], ledger: dict[str, Any]
) -> str:
    part = " (so far)" if s.get("partial") else ""
    lines = [f"# Health {s['kind']} {s['key']}{part}", "", headline(s, c), ""]
    if s.get("missing"):
        lines += [
            f"No logs kept for: {', '.join(s['missing'][:10])}"
            + (" ..." if len(s["missing"]) > 10 else ""),
            "",
        ]
    if s["kind"] in ("week", "month", "year"):
        lines += [f"Days with a failure: {len(s['fail_days'])} of {s['parts']}.", ""]
    lines += [
        "## Features",
        "",
        "| feature | runs | failed | before |",
        "|---|---|---|---|",
    ]
    feats = sorted(s["features"].items(), key=lambda kv: (-kv[1]["failed"], kv[0]))
    for feat, f in feats[:20]:
        before = (prev or {}).get("features", {}).get(feat, {}).get("failed", "-")
        lines.append(f"| {feat} | {f['runs']} | {f['failed']} | {before} |")
    if not feats:
        lines.append("| (no runs) | 0 | 0 | - |")
    bad_jobs = {j: v for j, v in s["jobs"].items() if v.get("failed")}
    if bad_jobs:
        lines += ["", "## Scheduled jobs that failed", ""]
        lines += [
            f"- {j}: " + ", ".join(f"{k} {n}" for k, n in sorted(v.items()))
            for j, v in sorted(bad_jobs.items())
        ]
    lines += ["", "## New failure kinds", ""]
    lines += [
        f"- `{fp}` {s['fps'][fp]['feature']} x{s['fps'][fp]['count']}: "
        f"{s['fps'][fp]['text']}"
        for fp in c["new"]
    ] or ["(none)"]
    lines += ["", "## Most frequent failure kinds", ""]
    lines += [
        f"- `{fp}` {r['feature']} x{r['count']} (last {r['last'][:16]}): {r['text']}"
        for fp, r in list(s["fps"].items())[:10]
    ] or ["(none)"]
    if c["gone"]:
        lines += [
            "",
            f"Stopped since the period before: {len(c['gone'])} failure kind(s).",
        ]
    iss = s["issues"]
    lines += [
        "",
        "## Issues",
        "",
        f"- opened {len(iss['open'])}, reopened {len(iss['reopened'])}, "
        f"fixed {len(iss['fixed'])}, went quiet {len(iss['quiet'])}",
    ]
    live = [e for e in ledger.values() if e.state in ("open", "reopened", "contained")]
    live.sort(key=lambda e: (e.state != "reopened", -e.seen, e.last))
    if live:
        lines += [
            "",
            f"Still open now ({len(live)}; `workgraph agents health brief ID`):",
            "",
        ]
        lines += [
            f"- {e.id} [{e.state}] {e.feature} {e.name} x{e.seen}, since "
            f"{e.first[:10]}: {e.text[:120]}"
            for e in live[:OPEN_LISTED]
        ]
    lines += [
        "",
        "## What happens next",
        "",
        "- Transient failures and allow-listed repairs are fixed every hour "
        "(`workgraph agents health fixes`; each has an undo).",
        "- Steps only you can do are `workgraph agents todo` items.",
        "- Code changes: paste the fix session in "
        "`~/.agents/pending/health-sweep.md` into your agent.",
    ]
    return "\n".join(lines) + "\n"


def index_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "pending" / "health-periods.md"


def state_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "watch.json"


def _state(paths: HubPaths) -> dict[str, Any]:
    try:
        data = json.loads(state_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    data.setdefault("last", {})
    data.setdefault("told", {})
    data.setdefault("heads", {})
    return data


def _save_state(paths: HubPaths, data: dict[str, Any]) -> None:
    path = state_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=1, sort_keys=True))


def seen_before(
    paths: HubPaths, s: P.Summary, now: dt.datetime, ev: Evidence, save: bool = True
) -> set[str]:
    """Failure kinds of the :data:`NEW_KIND_DAYS` days before the period."""
    start = P.bounds(s["kind"], s["key"])[0]
    out: set[str] = set()
    for n in range(1, NEW_KIND_DAYS + 1):
        day = P.key_of("day", start - dt.timedelta(days=n))
        out |= set(build(paths, "day", day, now, ev, save).get("fps", {}))
    if s["kind"] == "hour":  # and the earlier hours of the same day
        day_start = P.start_of("day", start)
        t = day_start
        while t < start:
            out |= set(
                build(paths, "hour", P.key_of("hour", t), now, ev, save).get("fps", {})
            )
            t += dt.timedelta(hours=1)
    return out


# ---- one tick -----------------------------------------------------------------------
@dataclass
class Tick:
    built: dict[str, list[str]] = field(default_factory=dict)
    alerts: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    heads: dict[str, str] = field(default_factory=dict)


def report(
    paths: HubPaths,
    kind: str,
    key: str,
    now: dt.datetime,
    ev: Evidence,
    write: bool = True,
) -> tuple[P.Summary, dict[str, Any], str]:
    """Summary, comparison and report text of one period (written if closed)."""
    s = build(paths, kind, key, now, ev, save=write)
    prev = build(paths, kind, P.prev_key(kind, key), now, ev, save=write)
    start = P.bounds(kind, key)[0].isoformat()
    logged = bool(ev.oldest) and ev.oldest < start
    c = compare(s, prev, seen_before(paths, s, now, ev, write), logged)
    text = render(s, prev, c, ev.ledger)
    if write and not s.get("partial"):
        path = P.file(paths, kind, key, "md")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, text)
    return s, c, text


def tick(
    paths: HubPaths,
    now: dt.datetime | None = None,
    *,
    fix: bool = True,
    post: Post | None = None,
    autofix_run: Callable[[HubPaths, dt.datetime], list[Any]] | None = None,
) -> Tick:
    """Log, audit, report, alert and fix: one hourly pass (see the module doc)."""
    from workgraph.agents.health import audit

    now = now or clock.local()
    out = Tick()
    if fix:  # first, so this hour's report already shows the repairs
        out.fixes = _fix(paths, now, autofix_run)
    st = _state(paths)
    todo = {k: P.closed_since(k, st["last"].get(k), now, CAPS[k]) for k in P.KINDS}
    # back to the period before the oldest one due, and the days before it
    oldest = min(
        (P.bounds(k, P.prev_key(k, keys[0]))[0] for k, keys in todo.items() if keys),
        default=P.start_of("hour", now),
    )
    since = (oldest - dt.timedelta(days=NEW_KIND_DAYS + 1)).date()
    ev = Evidence.read(paths, since)
    for kind in P.KINDS:  # short to long: a week reads the days just built
        keys = todo[kind]
        for key in keys:
            s, c, _ = report(paths, kind, key, now, ev)
            out.built.setdefault(kind, []).append(key)
            st["last"][kind] = key
            head = headline(s, c)
            st["heads"][kind] = {"key": key, "line": head}
            out.heads[kind] = head
            if key != keys[-1] or st["told"].get(kind) == key:
                continue  # catch-up periods are logged, not announced
            if s.get("missing") and not s["runs"] and not s["jobs"]:
                continue  # all before the logs began: nothing to tell
            lines = alerts(s, c)
            if lines or kind in ALWAYS_TELL:
                out.alerts.append(f"{kind} {key}: " + "; ".join(lines or [head]))
                st["told"][kind] = key
    out.alerts += _sites(paths, now, fix, out)
    P.prune_hours(paths, now)
    _write_index(paths, st)
    _save_state(paths, st)
    if out.alerts and post is not None:
        post(
            "workgraph health watch",
            " | ".join(out.alerts)[:240] + " -> ~/.agents/pending/health-periods.md",
        )
    audit.record(
        paths,
        "watch",
        built={k: len(v) for k, v in out.built.items()},
        alerts=len(out.alerts),
        fixes=out.fixes,
    )
    return out


def _fix(
    paths: HubPaths,
    now: dt.datetime,
    run: Callable[[HubPaths, dt.datetime], list[Any]] | None,
) -> list[str]:
    """The daily run's rule fixes, every hour; never stops the tick."""
    if run is None:
        from workgraph.agents.health import autofix

        run = autofix.run
    try:
        return [f.id for f in run(paths, now)]
    except Exception:  # c) the logs and reports must still land: record it
        from workgraph import report

        report.exception(
            "health-watch", "run rule fixes", handled=report.Handled.ISOLATE
        )
        return []


def _sites(paths: HubPaths, now: dt.datetime, fix: bool, out: Tick) -> list[str]:
    """The site index's own periods (``study.siteindex_watch``): its alerts
    join this tick's one banner; a fault there never stops the tick."""
    try:
        siteindex_watch = feature_hooks.load("study.siteindex_watch")

        got = siteindex_watch.tick(paths, now, fix=fix)
    except Exception:  # c) a site-index fault never stops the tick: record it
        from workgraph import report

        report.exception(
            "health-watch", "site index periods", handled=report.Handled.ISOLATE
        )
        return []
    out.fixes += got.fixes
    return cast("list[str]", got.alerts)


def _write_index(paths: HubPaths, st: dict[str, Any]) -> None:
    lines = [
        "# Health by period",
        "",
        "Latest closed period of each kind (`workgraph agents health period KIND`):",
        "",
    ]
    for kind in P.KINDS:
        h = st["heads"].get(kind)
        if h:
            path = P.file(paths, kind, h["key"], "md")
            lines.append(f"- {h['line']} -> {path}")
    try:  # the site index's latest periods, when it has any
        siteindex_watch = feature_hooks.load("study.siteindex_watch")

        sites = (
            siteindex_watch.index_lines(paths) if siteindex_watch.enabled(paths) else []
        )
    except Exception:
        _report.exception("health", "_write_index")
        sites = []
    if sites:
        lines += ["", "Site index (`workgraph agents study site watch`):", ""]
        lines += [f"- {line}" for line in sites]
    path = index_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, "\n".join(lines) + "\n")

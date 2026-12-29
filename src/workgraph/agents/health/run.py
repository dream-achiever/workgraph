# SPDX-License-Identifier: Apache-2.0
"""One health run: evidence -> checks -> causes -> tier B fixes -> checks
again -> ``health.md`` -> a notification only for what needs you (once)."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.health import causes as causes_mod
from workgraph.agents.health import (
    checks,
    evidence,
    fixes,
    issues,
    playbook,
    providers,
    report,
)
from workgraph.agents.health import status as status_mod
from workgraph.agents.health.causes import Cause
from workgraph.agents.health.checks import Cell
from workgraph.agents.health.fixes import Fix
from workgraph.agents.hub import feature_hooks
from workgraph.state import write_text_atomic
from workgraph.wiring import load_ref

DOCTOR = "workgraph.agents.doctor:run_doctor"  # resolved at call time

DAYS = 14
LOOKBACK_EXTRA = 2  # days of history before the window (previous attempts)


@dataclass
class Result:
    cells: list[Cell]
    causes: list[Cause]
    fixes: list[Fix]
    needs_you: list[str]
    path: Path
    told: list[str] = field(default_factory=list)


_WFH_LOG = re.compile(r"work from home on \w{3} (\d{4}-\d\d-\d\d)")


def wfh_days_logged(blocks: list[evidence.Block]) -> set[dt.date]:
    """Days the logs say were work-from-home days (the settings file drops
    past dates, the logs keep them)."""
    return {dt.date.fromisoformat(d) for b in blocks for d in _WFH_LOG.findall(b.body)}


def _office(
    paths: HubPaths, logged_wfh: set[dt.date] | None = None
) -> Callable[[dt.date], str]:
    from workgraph.agents.hub import holidays, wfh
    from workgraph.agents.hub import model_hours as hours

    h, w = hours.load_safe(paths), wfh.load_safe(paths)
    off = holidays.load_safe(paths)
    names = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    logged = logged_wfh or set()

    def why_not(day: dt.date) -> str:
        if day.weekday() >= 5:
            return "weekend"
        if w.on(day) or day in logged:
            return "work-from-home day"
        if off.on(day):
            return "holiday"
        if not h.any_time and names[day.weekday()] not in h.days:
            return "no model hours"
        return ""

    return why_not


def _close(paths: HubPaths) -> dt.time | None:
    from workgraph.agents.hub import model_hours as hours

    h = hours.load_safe(paths)
    return None if h.any_time else dt.time.fromisoformat(h.end)


def _gate(paths: HubPaths) -> dict[str, list[str]]:
    gate = feature_hooks.load("study.gate")

    folder = paths.agents_dir / "study" / "packs"
    try:
        rows, _ = gate.report(folder, days=100_000)
    except (OSError, ValueError):
        return {}
    return {r["pack"]: [x.check for x in r["results"] if not x.ok] for r in rows}


def _jobs(paths: HubPaths) -> dict:  # type: ignore[type-arg]
    from workgraph.agents.schedule.model import load_jobs

    try:
        return load_jobs(paths)
    except (OSError, ValueError):
        return {}


def _state_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "state.json"


def _tell(
    paths: HubPaths, items: list[str], post: Callable[[str, str], bool]
) -> list[str]:
    """Notify once per item ever seen; returns what was told now."""
    path = _state_file(paths)
    try:
        told = set(json.loads(path.read_text(encoding="utf-8")).get("told", []))
    except (OSError, ValueError):
        told = set()
    new = [i for i in items if i not in told]
    if new:
        head = new[0] if len(new) == 1 else f"{len(new)} items; first: {new[0]}"
        post("workgraph health: needs you", head[:220])
        path.parent.mkdir(parents=True, exist_ok=True)
        keep = sorted(told | set(new))[-500:]
        write_text_atomic(path, json.dumps({"told": keep}, indent=1))
    return new


def _default_post(title: str, message: str) -> bool:
    from workgraph.agents.hub.macos import notify

    return notify(title, message)


def _default_online() -> bool:
    internet_up = feature_hooks.load("study.siteindex_outage").internet_up

    return cast(bool, internet_up())


def _default_resolves(host: str) -> bool:
    _resolves = feature_hooks.load("study.sites")._resolves

    return cast(bool, _resolves(host))


@dataclass
class Assessment:
    """Phases 1-2 without side effects: what ``health status`` reads."""

    window: list[dt.date]
    runs: list[evidence.Run]
    blocks: list[evidence.Block]
    cells: list[Cell]
    causes: list[Cause]


def _window(now: dt.datetime, days: int) -> list[dt.date]:
    return [now.date() - dt.timedelta(days=i) for i in range(days - 1, -1, -1)]


def _check(
    paths: HubPaths,
    now: dt.datetime,
    window: list[dt.date],
    runs: list[evidence.Run],
    blocks: list[evidence.Block],
) -> tuple[list[Cell], list[Cause]]:
    ctx = checks.Ctx(
        paths,
        now,
        runs,
        blocks,
        _jobs(paths),
        _office(paths, wfh_days_logged(blocks)),
        _close(paths),
        _gate(paths),
    )
    cells = checks.run_all(ctx, window)
    in_window = [b for b in blocks if b.at.date() >= window[0]]
    found = causes_mod.scan(
        paths,
        [r for r in runs if r.start.date() >= window[0]],
        in_window,
        [w for w in ctx.waits if w.started.date() >= window[0]],
        fixes.DEAD_MIN_DAYS,
    )
    return cells, found


def assess(
    paths: HubPaths, *, now: dt.datetime | None = None, days: int = DAYS
) -> Assessment:
    """Read the evidence and run the checks; changes nothing."""
    now = now or clock.local()
    window = _window(now, days)
    since = dt.datetime.combine(
        window[0] - dt.timedelta(days=LOOKBACK_EXTRA), dt.time()
    )
    runs, blocks = evidence.evidence(paths, since)
    cells, found = _check(paths, now, window, runs, blocks)
    return Assessment(window, runs, blocks, cells, found)


def run(
    paths: HubPaths,
    *,
    now: dt.datetime | None = None,
    days: int = DAYS,
    fix: bool = True,
    notify: bool = True,
    resolves: Callable[[str], bool] | None = None,
    online: Callable[[], bool] | None = None,
    post: Callable[[str, str], bool] | None = None,
) -> Result:
    now = now or clock.local()
    a = assess(paths, now=now, days=days)
    window, runs, blocks = a.window, a.runs, a.blocks

    def check() -> tuple[list[Cell], list[Cause]]:
        return _check(paths, now, window, runs, blocks)

    cells, found = a.cells, a.causes
    if fix:  # the hub checks (MCP, hooks, skills, models) for health status
        _snapshot_doctor(paths, now)
        _snapshot_steps(paths, now)
        providers.note_jobs(paths, now)  # when each job was first seen set up
    # every feature's issues, read before the fixes change what they see
    seen = [f for r in status_mod.build(paths, now=now, days=days, assessment=a).rows
            for f in r.found]  # fmt: skip
    dead = causes_mod.dead_hosts([b for b in blocks if b.at.date() >= window[0]])
    done: list[Fix] = []
    if fix:
        done = fixes.run(
            paths, dead, now, resolves or _default_resolves, online or _default_online
        )
        done += playbook.run(paths, now)
        done += _autofix(paths, now)
        if done:
            cells, found = check()  # phase 1 again after the fixes
    shown = fixes.recent(paths, dt.datetime.combine(window[0], dt.time()))
    fixes.recheck(paths, shown, dead, now.date())
    held = {f.id: f.held for f in done}
    for f in shown:  # a fix made this run keeps its own check
        f.held = held.get(f.id, f.held)
    ledger = issues.load(paths)
    was = {i: e.state for i, e in ledger.items()}
    hand, checks = status_mod.feature_runs(paths, window[0])
    changed = issues.update(
        ledger,
        seen,
        now,
        _contained(seen, [f for f in shown if f.held]),
        ok_runs=status_mod.ok_runs(runs, hand),
        live=(status_mod.LIVE if providers.doctor(paths)[1] else set())
        | providers.live_checks(paths)
        | providers.grid_checks(a.cells),
        passes=status_mod.passes(checks),
    )
    if fix:  # --no-fix changes nothing, the ledger included
        issues.save(paths, ledger)
        _audit_closed(paths, ledger, was)
    need = report.needs_you(cells, found, shown, now) + [
        report.reopened_line(e) for e in changed if e.state == "reopened"
    ]
    text = report.render(cells, found, shown, window, now)
    path = report.write(paths, text + report.issues_section(ledger))
    told = _tell(paths, need, post or _default_post) if notify else []
    return Result(cells, found, shown, need, path, told)


def _audit_closed(
    paths: HubPaths, ledger: dict[str, issues.Entry], was: dict[str, str]
) -> None:
    """One audit row per issue the evidence closed in this run."""
    from workgraph.agents.health import audit

    for e in ledger.values():
        if e.state == "quiet" and was.get(e.id) in issues.CLOSABLE and e.closed_by:
            audit.record(
                paths, "closed-by-evidence", issue=e.id, feature=e.feature,
                name=e.name, why=e.closed_by, evidence_at=e.closed_at,
            )  # fmt: skip


def _autofix(paths: HubPaths, now: dt.datetime) -> list[Fix]:
    """Feature-log failures fixed by rules (ADR-0098); never stops the run."""
    from workgraph.agents.health import autofix

    try:
        return autofix.run(paths, now)
    except Exception:  # c) health must report, not crash: record it
        from workgraph import report as _report

        _report.exception(
            "health", "run rule fixes (autofix)", handled=_report.Handled.ISOLATE
        )
        return []


def _snapshot_steps(paths: HubPaths, now: dt.datetime) -> None:
    """Once a day (and when the schedule changes): can every job step import
    what its script needs (``schedule.stepcheck``)? Read by health status."""
    from workgraph.agents.schedule import stepcheck

    try:
        stepcheck.daily(paths, now.date())
    except Exception:  # health must report, not crash: record it
        from workgraph import report as _report

        _report.exception(
            "health", "snapshot step imports", handled=_report.Handled.ISOLATE
        )


def _snapshot_doctor(paths: HubPaths, now: dt.datetime) -> None:
    """Save ``agents doctor`` findings; a failing check never stops the run."""
    # named, not imported: doctor reaches health through the features it
    # checks, so an import here closed a hub cycle (ADR-0105)
    run_doctor = load_ref(DOCTOR)

    try:
        providers.save_doctor(paths, run_doctor(paths), now)
    except Exception:  # c) health must report, not crash: record it
        from workgraph import report as _report

        _report.exception(
            "health", "snapshot agents doctor", handled=_report.Handled.ISOLATE
        )
        return


def _contained(seen: list[issues.Found], done: list[Fix]) -> dict[str, str]:
    """Issue id -> the automatic fix made for it this run."""
    out: dict[str, str] = {}
    for fx in done:
        for f in seen:
            if fx.kind in ("repair", "requeue-command"):
                hit = f.sig.startswith("featurelog ") and (
                    f.text.split(":", 1)[0] in fx.why
                )
            elif fx.kind == "requeue-talks":
                hit = f.name == "talk-failed" and bool(
                    playbook.TRANSIENT.search(f.text)
                )
            else:
                hit = bool(fx.target) and fx.target in f.text
            if hit:
                out[f.id] = fx.id
    return out

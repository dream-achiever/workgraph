# SPDX-License-Identifier: Apache-2.0
"""Tier B: the only changes the health check makes without asking.

* pause a learning-site domain that is dead (``cannot resolve`` on several
  days, and it still does not resolve while the internet works) for
  ``PAUSE_DAYS`` days;
* turn off a job-leads source whose status was an error on each of the last
  ``SOURCE_FAIL_DAYS`` lists.

Each fix is bounded per run, written to ``~/.agents/health/fixes.jsonl`` with
its undo command, and checked again right after: a fix whose result is not
there is reported as "not held". Nothing else is changed.
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths

PAUSE_DAYS = 7
DEAD_MIN_DAYS = 3  # days a domain failed to resolve before it is paused
SOURCE_FAIL_DAYS = 5
MAX_PAUSES = 5  # per run
MAX_SOURCES_OFF = 2  # per run


@dataclass
class Fix:
    id: str
    at: str
    kind: str  # pause-domain | source-off
    target: str
    why: str
    undo: str
    held: bool = False
    fp: str = ""  # the feature-log failure it answers (autofix, ADR-0099)

    def line(self) -> str:
        state = "held" if self.held else "NOT HELD"
        when = self.at[:16].replace("T", " ")
        return (
            f"{when} {self.kind} {self.target}: {self.why} - {state}. "
            f"Undo: `{self.undo}`"
        )


def fixes_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "fixes.jsonl"


def load(paths: HubPaths) -> list[Fix]:
    out: list[Fix] = []
    try:
        lines = fixes_file(paths).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            row = json.loads(line)
            out.append(Fix(**{k: row[k] for k in Fix.__dataclass_fields__ if k in row}))
        except (ValueError, TypeError, KeyError):
            continue
    return out


def _append(paths: HubPaths, fix: Fix) -> None:
    path = fixes_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(fix), sort_keys=True) + "\n")
    from workgraph.agents.health import audit

    audit.record(paths, "fix", **asdict(fix))


def _new(kind: str, target: str, why: str, undo: str, now: dt.datetime) -> Fix:
    fid = secrets.token_hex(4)
    return Fix(
        fid,
        now.isoformat(timespec="seconds"),
        kind,
        target,
        why,
        undo or f"workgraph agents health undo {fid}",
    )


# ------------------------------------------------------------- dead domains
def pause_dead(
    paths: HubPaths,
    dead: dict[str, set[dt.date]],
    now: dt.datetime,
    resolves: Callable[[str], bool],
    online: Callable[[], bool],
) -> list[Fix]:
    from workgraph.agents.study import heal, site_pause, sites

    known = {sites.host_of(s["url"]) for s in sites.load(paths)}
    held = site_pause.paused(paths, now.date())
    todo = [
        (h, d)
        for h, d in sorted(dead.items(), key=lambda x: -len(x[1]))
        if len(d) >= DEAD_MIN_DAYS and h in known and h not in held
    ]
    if not todo or not online():  # offline now: cannot tell dead from down
        return []
    out: list[Fix] = []
    for host, days in todo:
        if len(out) >= MAX_PAUSES:
            break
        if resolves(host):
            continue  # it is back
        why = f"did not resolve on {len(days)} day(s) and not now"
        fix = _new("pause-domain", host, why, "", now)
        site_pause.pause(paths, host, PAUSE_DAYS, why, now)
        fix.held = host in site_pause.paused(paths, now.date())  # check again
        heal.note(paths, "site-paused", f"{host}: {why}; undo: {fix.undo}", now)
        _append(paths, fix)
        out.append(fix)
    return out


# -------------------------------------------------------- job-leads sources
def failing_sources(paths: HubPaths, days: int = SOURCE_FAIL_DAYS) -> list[str]:
    """Sources whose status was an error on each of the last ``days`` lists."""
    from workgraph.agents.career.leads.config import leads_dir
    from workgraph.agents.study.config import read_obj

    folder = leads_dir(paths)
    files = sorted(folder.glob("????-??-??.json"))[-days:] if folder.is_dir() else []
    if len(files) < days:
        return []
    statuses = [read_obj(f).get("status") or {} for f in files]
    names = set(statuses[0])
    return sorted(
        n for n in names if all(str(s.get(n, "")).startswith("error") for s in statuses)
    )


def sources_off(paths: HubPaths, now: dt.datetime) -> list[Fix]:
    from workgraph.agents.career.leads import config as lcfg

    names = failing_sources(paths)
    if not names:
        return []
    cfg = lcfg.load(paths)
    out: list[Fix] = []
    for name in names:
        if len(out) >= MAX_SOURCES_OFF or cfg.sources.get(name) is False:
            continue
        why = f"failed on each of the last {SOURCE_FAIL_DAYS} lists"
        fix = _new(
            "source-off",
            name,
            why,
            f"workgraph agents career leads sources --on {name}",
            now,
        )
        cfg.sources[name] = False
        lcfg.save(paths, cfg)
        fix.held = lcfg.load(paths).sources.get(name) is False  # check again
        _append(paths, fix)
        out.append(fix)
    return out


# ------------------------------------------------------------------- undo
def undo(paths: HubPaths, fid: str) -> str:
    fix = next((f for f in load(paths) if f.id == fid), None)
    if fix is None:
        raise ValueError(f"no health fix {fid!r}; see `workgraph agents health fixes`")
    msg = _undo(paths, fix)
    from workgraph.agents.health import audit

    audit.record(paths, "undo", id=fix.id, kind=fix.kind, target=fix.target, result=msg)
    return msg


def _undo(paths: HubPaths, fix: Fix) -> str:
    if fix.kind == "pause-domain":
        from workgraph.agents.study import site_pause

        site_pause.unpause(paths, fix.target)
        return f"{fix.target} is read again from the next run"
    if fix.kind == "source-off":
        from workgraph.agents.career.leads import config as lcfg

        cfg = lcfg.load(paths)
        cfg.sources[fix.target] = True
        lcfg.save(paths, cfg)
        return f"job-leads source {fix.target} is on again"
    if fix.kind == "repair":
        return f"{fix.target}: nothing to undo (a local, reversible repair)"
    if fix.kind == "requeue-command":
        from workgraph.agents import officequeue

        iid = fix.undo.rsplit(" ", 1)[-1]
        officequeue._update(paths, iid, status="dropped")
        return f"office queue item {iid} dropped"
    if fix.kind == "requeue-talks":
        from workgraph.agents.health import playbook

        return playbook.undo_requeue_talks(paths, fix)
    raise ValueError(f"fix {fix.id}: unknown kind {fix.kind!r}")


def run(
    paths: HubPaths,
    dead: dict[str, set[dt.date]],
    now: dt.datetime,
    resolves: Callable[[str], bool],
    online: Callable[[], bool],
) -> list[Fix]:
    return pause_dead(paths, dead, now, resolves, online) + sources_off(paths, now)


def recheck(
    paths: HubPaths,
    fixes: list[Fix],
    dead: dict[str, set[dt.date]],
    today: dt.date | None = None,
) -> None:
    """Earlier fixes against what happened after them: a paused domain
    still tried while paused, or a source turned off that still ran with an
    error, did not hold. ``today``: the health run's own day (default: now)."""
    today = today or dt.date.today()
    from workgraph.agents.career.leads.config import leads_dir
    from workgraph.agents.study import site_pause
    from workgraph.agents.study.config import read_obj

    for f in fixes:
        try:
            at = dt.datetime.fromisoformat(f.at)
        except ValueError:
            continue
        if f.kind == "pause-domain":  # an undo or the pause's end is not a miss
            if f.target not in site_pause.paused(paths, today):
                continue  # undone or over: keep what was recorded
            f.held = not any(d > at.date() for d in dead.get(f.target, set()))
        elif f.kind == "source-off":
            later = [
                p
                for p in sorted(leads_dir(paths).glob("????-??-??.json"))
                if p.stem > at.date().isoformat()
            ]
            f.held = not any(
                str((read_obj(p).get("status") or {}).get(f.target, "")).startswith(
                    "error"
                )
                for p in later
            )


def recent(paths: HubPaths, since: dt.datetime) -> list[Fix]:
    out = []
    for f in load(paths):
        try:
            if dt.datetime.fromisoformat(f.at) >= since:
                out.append(f)
        except ValueError:
            continue
    return out


def as_json(fixes: list[Fix]) -> list[dict[str, Any]]:
    return [asdict(f) for f in fixes]

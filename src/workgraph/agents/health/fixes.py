# SPDX-License-Identifier: Apache-2.0
"""Tier B: the only changes the health check makes without asking.

* pause a learning-site domain that is dead (``cannot resolve`` on several
  days, and it still does not resolve while the internet works) for
  ``PAUSE_DAYS`` days;
* turn off a job-leads source that failed on each of the last
  ``SOURCE_FAIL_DAYS`` lists ONLY when the developer opted in (leads setting
  ``auto_source_off``, default off; ADR-0103). Whether to fetch a job board
  is the developer's decision (rule developer-decides-money): by default the
  health run records a todo with the facts and the exact command instead.
  Undo of a ``source-off`` fix works.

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
from typing import Any, cast

from workgraph import clock
from workgraph.agents.context import HubPaths
from workgraph.agents.hub import feature_hooks
from workgraph.state import append_text

PAUSE_DAYS = 7
DEAD_MIN_DAYS = 3  # days a domain failed to resolve before it is paused
SOURCE_FAIL_DAYS = 5
MAX_PAUSES = 5  # per run
MAX_SOURCES_OFF = 2  # per run, only with the opt-in ``auto_source_off``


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
    append_text(path, json.dumps(asdict(fix), sort_keys=True) + "\n")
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
    heal = feature_hooks.load("study.heal")
    site_pause = feature_hooks.load("study.site_pause")
    sites = feature_hooks.load("study.sites")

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
    leads_dir = feature_hooks.load("career.leads.config").leads_dir
    from workgraph.agents.hub.study_config import read_obj

    folder = leads_dir(paths)
    files = sorted(folder.glob("????-??-??.json"))[-days:] if folder.is_dir() else []
    if len(files) < days:
        return []
    statuses = [read_obj(f).get("status") or {} for f in files]
    names = set(statuses[0])
    return sorted(
        n for n in names if all(str(s.get(n, "")).startswith("error") for s in statuses)
    )


def source_facts(paths: HubPaths, name: str) -> tuple[int, str, str]:
    """``(failed lists in a row, day of the last good list or "", what that
    list found, e.g. "13 leads")`` for one source, newest list first."""
    leads_dir = feature_hooks.load("career.leads.config").leads_dir
    from workgraph.agents.hub.study_config import read_obj

    folder = leads_dir(paths)
    failed, last_ok, found = 0, "", ""
    for f in sorted(folder.glob("????-??-??.json"), reverse=True):
        status = str((read_obj(f).get("status") or {}).get(name, ""))
        if status.startswith("error"):
            if not last_ok:
                failed += 1
            continue
        if status:
            last_ok, found = f.stem, status
            break
    return failed, last_ok, found


def source_todos(paths: HubPaths) -> list[str]:
    """One todo per failing source that is still on: the facts and the exact
    command, nothing changed. Re-adding the same todo creates nothing."""
    from workgraph.agents import todo

    lcfg = feature_hooks.load("career.leads.config")

    names = failing_sources(paths)
    if not names:
        return []
    cfg = lcfg.load(paths)
    out = []
    for name in names:
        if cfg.sources.get(name) is False:
            continue  # the developer already turned it off
        failed, last_ok, found = source_facts(paths, name)
        lost = (
            f"its last good list ({last_ok}) had {found}"
            if last_ok
            else ("no good list kept, so the jobs it would bring are unknown")
        )
        iid, _ = todo.add_item(
            paths,
            f"Decide job-leads source {name}: failing, nothing was turned off",
            f"workgraph agents career leads sources --off {name}",
            f"{name} failed on each of the last {failed} lists; {lost}. Keep it, "
            "re-point it (`workgraph agents career leads config --add-company "
            "kind:NEWSLUG`) or stop it with the command. Health never turns a "
            "source off unless you set `career leads config --auto-source-off on`.",
        )
        out.append(iid)
    return out


def sources_off(paths: HubPaths, now: dt.datetime) -> list[Fix]:
    """Opt-in only (``auto_source_off``): turn off up to ``MAX_SOURCES_OFF``
    failing sources, each with its undo command."""
    lcfg = feature_hooks.load("career.leads.config")

    names = failing_sources(paths)
    if not names:
        return []
    cfg = lcfg.load(paths)
    out: list[Fix] = []
    for name in names:
        if len(out) >= MAX_SOURCES_OFF or cfg.sources.get(name) is False:
            continue
        why = f"failed on each of the last {SOURCE_FAIL_DAYS} lists (opt-in on)"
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


def _auto_source_off(paths: HubPaths) -> bool:
    lcfg = feature_hooks.load("career.leads.config")

    try:
        return cast(bool, lcfg.load(paths).auto_source_off)
    except ValueError:  # a broken leads config: never decide for the developer
        return False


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
        site_pause = feature_hooks.load("study.site_pause")

        site_pause.unpause(paths, fix.target)
        return f"{fix.target} is read again from the next run"
    if fix.kind == "source-off":
        lcfg = feature_hooks.load("career.leads.config")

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
    done = pause_dead(paths, dead, now, resolves, online)
    # a job-leads source is turned off only if the developer opted in
    # (``auto_source_off``); otherwise a todo names the command (ADR-0103)
    if _auto_source_off(paths):
        return done + sources_off(paths, now)
    try:
        source_todos(paths)
    except (OSError, ValueError) as exc:  # health must report, not crash
        from workgraph import report

        report.exception("health", "source todos", exc, handled=report.Handled.ISOLATE)
    return done


def recheck(
    paths: HubPaths,
    fixes: list[Fix],
    dead: dict[str, set[dt.date]],
    today: dt.date | None = None,
) -> None:
    """Earlier fixes against what happened after them: a paused domain
    still tried while paused, or a source turned off that still ran with an
    error, did not hold. ``today``: the health run's own day (default: now)."""
    today = today or clock.today()
    leads_dir = feature_hooks.load("career.leads.config").leads_dir
    from workgraph.agents.hub.study_config import read_obj

    site_pause = feature_hooks.load("study.site_pause")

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

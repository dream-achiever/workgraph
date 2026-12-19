# SPDX-License-Identifier: Apache-2.0
"""Fix feature-log failures automatically, by rules (ADR-0098).

For each failure fingerprint seen in the last :data:`LOOK_HOURS` hours:

1. name it: the remedies table, else a saved local-model triage, else ask
   a local model once (``triage.py``, model hours only);
2. act, at most once per fingerprint per day and :data:`MAX_ACTIONS` a run:

   * the cause has an allow-listed repair (``remedies.REPAIRS``: start the
     local model runtime, pull a local model) -> run it;
   * the cause is transient (network, 429, runtime down, reinstall, a
     passing outage) and the run's command may wait in the office queue ->
     queue it to run again (undo: ``workgraph agents office drop ID``);
   * anything else (a code bug, a setting, a stall) -> no change; the issue
     stays open with its file:line and ``health brief ID``.

Every action goes to ``fixes.jsonl`` with its undo. Nothing edits code or
config, deletes data or uses a cloud model.

ADR-0099: each fix carries the failure's fingerprint. A failure seen again
after its fix is ``recurred`` (the fix did not hold); after
:data:`MAX_TRIES` fixes in :data:`TRIES_DAYS` days the same fix is not
repeated (``escalated``: it needs a code or setting change, see
``health brief``). Every decision, also "no rule matched", goes to the
audit trail (``audit.py``).
"""

from __future__ import annotations

import datetime as dt
import json
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.health import audit, feature_events, fixes, triage
from workgraph.agents.health.fixes import Fix
from workgraph.state import write_text_atomic

LOOK_HOURS = 24
MAX_ACTIONS = 5  # per run
MAX_TRIES = 2  # fixes of one failure before it is escalated, not repeated
TRIES_DAYS = 7
TRANSIENT_NAMES = {
    "network",
    "http-429-loop",
    "local-model-runtime-down",
    "updated-mid-run",
    "transient-error",
}


def state_file(paths: HubPaths) -> Path:
    return paths.agents_dir / "health" / "autofix.json"


def _state(paths: HubPaths) -> dict[str, str]:
    try:
        data = json.loads(state_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(paths: HubPaths, data: dict[str, str], today: str) -> None:
    keep = {k: v for k, v in data.items() if v >= today[:8]}  # this month
    path = state_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(keep, indent=1, sort_keys=True))


def latest(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fingerprint -> its newest failure."""
    out: dict[str, dict[str, Any]] = {}
    for e in events:
        fp = str(e.get("fp") or "")
        if fp and str(e.get("at")) >= str(out.get(fp, {}).get("at", "")):
            out[fp] = e
    return out


def command_of(events: list[dict[str, Any]], e: dict[str, Any]) -> list[str]:
    """The ``workgraph ...`` command the failing run was started with."""
    run = e.get("run")
    for s in events:
        if s.get("ev") == "start" and run and s.get("span") == run:
            argv = str((s.get("ctx") or {}).get("argv") or "")
            try:
                return shlex.split(argv)
            except ValueError:
                return []
    return []


def transient(name: str, e: dict[str, Any]) -> bool:
    from workgraph.agents.health import playbook

    text = f"{e.get('kind', '')}: {e.get('msg', '')}"
    return name in TRANSIENT_NAMES or bool(playbook.TRANSIENT.search(text))


def _repair(
    paths: HubPaths, name: str, e: dict[str, Any], now: dt.datetime,
    runner: Callable[[list[str]], int] | None,
) -> Fix | None:  # fmt: skip
    from workgraph.agents.schedule import remedies

    r = remedies.named(paths, name)
    if r is None or not r.repair or not r.repair_allowed:
        return None
    ok, msg = remedies.run_repair(r, runner)
    fix = fixes._new(
        "repair",
        r.repair,
        f"{feature_events.subpath(e)}: {e.get('kind')} ({name}); {msg}",
        "nothing to undo (a local, reversible repair)",
        now,
    )
    fix.held = ok
    fix.fp = str(e.get("fp") or "")
    fixes._append(paths, fix)
    return fix


def _requeue(
    paths: HubPaths, argv: list[str], name: str, e: dict[str, Any], now: dt.datetime
) -> Fix | None:
    from workgraph.agents import officequeue

    if not argv or officequeue.refused(argv):
        return None
    why = f"autofix: {feature_events.subpath(e)} failed ({name}); run again"
    item = officequeue.add(paths, argv, why=why, now=now)
    fix = fixes._new(
        "requeue-command",
        " ".join(argv),
        why,
        f"workgraph agents office drop {item['id']}",
        now,
    )
    fix.held = any(i["id"] == item["id"] for i in officequeue.items(paths))
    fix.fp = str(e.get("fp") or "")
    fixes._append(paths, fix)
    return fix


def run(
    paths: HubPaths,
    now: dt.datetime,
    *,
    ask: triage.Ask | None = None,
    runner: Callable[[list[str]], int] | None = None,
    alive: Any = None,
) -> list[Fix]:
    since = now - dt.timedelta(hours=LOOK_HOURS)
    events = feature_events.load(paths, since.date())
    recent = [
        e for e in feature_events.failures(events, now, alive or feature_events._alive)
        if str(e.get("at")) >= since.isoformat()
    ]  # fmt: skip
    newest = latest(recent)
    unknown = [
        e for e in newest.values()
        if feature_events.name_for(paths, e)[0] == "feature-error"
    ]  # fmt: skip
    if unknown:
        triage.run(paths, unknown, now, ask)
    done_today = _state(paths)
    today = now.date().isoformat()
    out: list[Fix] = []
    earlier = tries(paths, now)
    escalated = False
    for fp, e in sorted(newest.items(), key=lambda kv: str(kv[1]["at"])):
        if len(out) >= MAX_ACTIONS:
            break
        if done_today.get(fp) == today:
            continue
        name, _ = feature_events.name_for(paths, e)
        tried = earlier.get(fp, [])
        facts = {"fp": fp, "path": feature_events.subpath(e), "name": name,
                 "kind": e.get("kind", ""), "where": e.get("where", "")}  # fmt: skip
        if tried and str(e.get("at")) <= tried[-1].at:
            continue  # fixed after this failure and not seen since: no repeat
        if tried:
            audit.record(paths, "autofix", decision="recurred", **facts,
                         after_fix=tried[-1].id)  # fmt: skip
        if len(tried) >= MAX_TRIES:
            audit.record(paths, "autofix", decision="escalated", **facts,
                         why=f"{len(tried)} fixes in {TRIES_DAYS} days did not hold; "
                         "needs a code or setting change (health brief)")  # fmt: skip
            done_today[fp] = today
            escalated = True
            continue
        fix = _repair(paths, name, e, now, runner)
        decision = "repair"
        if fix is None and transient(name, e):
            fix = _requeue(paths, command_of(events, e), name, e, now)
            decision = "requeue"
        if fix is not None:
            audit.record(paths, "autofix", decision=decision, fix=fix.id, **facts)
            out.append(fix)
            done_today[fp] = today
        else:
            audit.record(paths, "autofix", decision="no-rule", **facts,
                         why="no allow-listed repair and not transient; "
                         "the issue stays open with its file:line")  # fmt: skip
    if out or escalated:
        _save_state(paths, done_today, today)
    return out


def tries(paths: HubPaths, now: dt.datetime) -> dict[str, list[Fix]]:
    """Fingerprint -> its fixes of the last :data:`TRIES_DAYS` days, oldest
    first (fixes made before ADR-0099 have no fingerprint and are left out)."""
    since = (now - dt.timedelta(days=TRIES_DAYS)).isoformat()
    out: dict[str, list[Fix]] = {}
    for f in fixes.load(paths):
        if f.fp and f.at >= since:
            out.setdefault(f.fp, []).append(f)
    return out

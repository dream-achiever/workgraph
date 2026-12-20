# SPDX-License-Identifier: Apache-2.0
"""Feedback events and their scoring: config, the event log, cluster scores with a
half-life, autonomy tiers and watched changes.

Split out of :mod:`workgraph.agents.feedback` (ADR-0105), which imports
these names back, so its old names keep working."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.state import write_text_atomic

AUTONOMY = ("none", "t0", "t1")


HALF_LIFE_DAYS = 7.0


DEFAULTS: dict[str, Any] = {
    "autonomy": "none",
    "watch_days": 14,
    "window_days": 30,
    "digest_size": 10,
    "max_apply_per_run": 5,
    # target prefix -> check command; {name} = skill name, {path} = its SKILL.md.
    # No entry = no change.
    "checks": {
        "skill:cmp-": "~/.agents/bin/component-skills check {name}",
        "skill:e2e-": "~/.agents/bin/agent-files-lint {path}",
        "skill:": "~/.agents/bin/agent-files-lint {path}",
    },
    "t0_prefixes": ["skill:cmp-", "skill:e2e-"],
    # process skills that only look like T0 by name
    "t0_exclude": ["skill:e2e-test-skill-author"],
    "t2_prefixes": ["rules", "hook:", "mcp:", "chain:", "agent:"],
}


@dataclass
class Event:
    id: str
    at: str
    source: str
    kind: str
    target: str
    evidence: str
    session: str = ""
    severity: int = 1


@dataclass
class Cluster:
    target: str
    tier: str
    score: float
    events: int
    sessions: int
    kinds: dict[str, int] = field(default_factory=dict)
    last: str = ""
    example: str = ""


def root(paths: HubPaths) -> Path:
    return paths.agents_dir / "feedback"


def config(paths: HubPaths) -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = root(paths) / "config.json"
    if path.is_file():
        with contextlib.suppress(ValueError):
            cfg.update(json.loads(path.read_text(encoding="utf-8")))
    if cfg.get("autonomy") not in AUTONOMY:
        cfg["autonomy"] = "none"
    return cfg


def load_events(paths: HubPaths) -> list[Event]:
    path = root(paths) / "events.jsonl"
    out: list[Event] = []
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(Event(**json.loads(line)))
        except (ValueError, TypeError):
            continue
    return out


def _json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def tier(target: str, cfg: dict[str, Any]) -> str:
    if any(target.startswith(p) for p in cfg["t2_prefixes"]):
        return "T2"
    if target in cfg.get("t0_exclude", []):
        return "T1"
    if any(target.startswith(p) for p in cfg["t0_prefixes"]):
        return "T0"
    return "T1"


def _when(stamp: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return moment.replace(tzinfo=None)


def score(
    paths: HubPaths,
    now: dt.datetime | None = None,
    events: Iterable[Event] | None = None,
) -> list[Cluster]:
    """Targets ranked by severity x recency x blast radius over the window."""
    cfg = config(paths)
    now = (now or clock.local()).replace(tzinfo=None)
    cutoff = now - dt.timedelta(days=int(cfg["window_days"]))
    groups: dict[str, list[Event]] = {}
    for event in load_events(paths) if events is None else events:
        when = _when(event.at)
        if when is None or when < cutoff:
            continue
        groups.setdefault(event.target, []).append(event)
    out = []
    for target, evs in groups.items():
        t = tier(target, cfg)
        blast = {"T0": 1.0, "T1": 1.5, "T2": 2.0}[t]
        total = 0.0
        for e in evs:
            age = (now - (_when(e.at) or now)).total_seconds() / 86400
            total += e.severity * math.pow(0.5, age / HALF_LIFE_DAYS)
        kinds: dict[str, int] = {}
        for e in evs:
            kinds[e.kind] = kinds.get(e.kind, 0) + 1
        latest = max(evs, key=lambda e: e.at)
        out.append(
            Cluster(
                target=target,
                tier=t,
                score=round(total * blast, 2),
                events=len(evs),
                sessions=len({e.session for e in evs if e.session}),
                kinds=kinds,
                last=latest.at,
                example=latest.evidence,
            )
        )
    return sorted(out, key=lambda c: -c.score)


def _watches(paths: HubPaths) -> list[dict[str, Any]]:
    return list(_json(root(paths) / "watches.json", []))


def watch(paths: HubPaths, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Judge applied changes whose watch window ended.

    Recurred (the lesson was seen again after it was applied): rolled back
    when autonomy is ``t1``, else marked ``escalate`` for the digest. Not
    recurred: ``keep``. Lessons promoted by a human are watched too.
    """
    from workgraph.agents import lessons as les

    cfg = config(paths)
    now = (now or clock.local()).replace(tzinfo=None)
    watches = _watches(paths)
    known = {w["lesson"] for w in watches}
    ledger = dict(les.list_lessons(paths))
    for lid, e in ledger.items():  # human-promoted lessons join the watch list
        if e.get("status") == "applied" and lid not in known:
            watches.append(
                {
                    "lesson": lid,
                    "target": e["component"],
                    "tier": tier(e["component"], cfg),
                    "applied_at": now.isoformat(timespec="seconds"),
                    "count_at_apply": int(e.get("count", 1)),
                    "check": "",
                    "verdict": "watching",
                    "by": "human",
                }
            )
    changed = []
    for w in watches:
        if w.get("verdict") != "watching":
            continue
        entry = ledger.get(w["lesson"])
        if entry is None:
            w["verdict"] = "gone"
            changed.append(w)
            continue
        applied = _when(w["applied_at"]) or now
        recurred = int(entry.get("count", 1)) > int(w["count_at_apply"])
        if recurred:
            if (
                cfg["autonomy"] == "t1"
                and w.get("by") != "human"
                and entry.get("status") == "applied"
            ):
                les.unapply_lesson(SyncContext(paths), w["lesson"])
                w["verdict"] = "rolled-back"
            else:
                w["verdict"] = "escalate"
        elif now - applied >= dt.timedelta(days=int(cfg["watch_days"])):
            w["verdict"] = "keep"
        else:
            continue
        w["judged_at"] = now.isoformat(timespec="seconds")
        changed.append(w)
    _write_json(root(paths) / "watches.json", watches)
    return changed

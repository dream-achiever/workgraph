# SPDX-License-Identifier: Apache-2.0
"""The feedback loop: every signal in one ledger, acted on by risk tier, measured.

Stages (``feedback run`` does them in order; each is also its own command)::

    collect -> score -> apply (tier, autonomy) -> watch -> digest -> scorecard

- **collect**: adapters turn existing stores into one ledger
  (``~/.agents/feedback/events.jsonl``): lessons, MCP gate refusals, prod
  audit refusals, developer corrections seen by the handoff hook, evolve
  probe failures and stale component skills. Event ids are content hashes,
  so collecting twice adds nothing.
- **score**: events grouped by target (``rules``, ``skill:X``, ``mcp:X``,
  ``tool:X``); score = severity x recency (7-day half-life) x blast radius.
- **tiers**: T0 = additive knowledge in component/e2e skills; T1 = other
  skills; T2 = rules, hooks, MCP, guards (always a human).
- **apply**: promotes pending lessons of the allowed tiers. No configured
  check for the target means no change ("no check, no change"); a failing
  check rolls the change back at once.
- **watch**: every applied change is re-judged after ``watch_days``: kept
  when the mistake did not come back, rolled back (autonomy ``t1``) or put in
  the digest when it did.
- **digest**: the top items a human must decide, ranked
  (``~/.agents/pending/feedback-digest.md``).
- **scorecard**: loop health over time (``scorecards.jsonl``).

``autonomy`` defaults to ``none``: nothing is applied until the developer
chooses ``t0`` or ``t1`` (``feedback config --autonomy``). No model is
called; every number comes from files.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from workgraph import clock
from workgraph.agents.context import HubPaths, SyncContext
from workgraph.state import append_text, write_text_atomic

AUTONOMY = ("none", "t0", "t1")
KINDS = ("mistake", "refusal", "correction", "failure", "stale")
SEVERITY = {"mistake": 2, "refusal": 1, "correction": 2, "failure": 2, "stale": 1}
GATE_REFUSALS = {"write_blocked": 2, "breaker_open": 1, "throttled": 1}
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
CORRECTION_RE = re.compile(
    r"\b(wrong|incorrect|not what i (asked|meant)|you (said|missed|forgot|ignored)|"
    r"still (not|broken|failing)|doesn'?t work|didn'?t work|"
    r"that'?s not (?:right|true|correct|what))",
    re.I,
)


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


# ---------------------------------------------------------------- storage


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


def save_config(paths: HubPaths, changes: dict[str, Any]) -> dict[str, Any]:
    path = root(paths) / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    current: dict[str, Any] = {}
    if path.is_file():
        current = json.loads(path.read_text(encoding="utf-8"))
    current.update(changes)
    write_text_atomic(path, json.dumps(current, indent=2, sort_keys=True) + "\n")
    return config(paths)


def _eid(*parts: object) -> str:
    return hashlib.sha1("\x1f".join(map(str, parts)).encode()).hexdigest()[:12]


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


# ---------------------------------------------------------------- adapters


def from_lessons(paths: HubPaths) -> list[Event]:
    """One event per sighting: a lesson seen 3x yields 3 events (recurrence)."""
    from workgraph.agents import lessons as les

    out = []
    for lid, e in les.list_lessons(paths):
        for n in range(1, int(e.get("count", 1)) + 1):
            when = (
                e.get("first_seen")
                if n == 1
                else e.get("last_seen", e.get("first_seen"))
            )
            out.append(
                Event(
                    id=_eid("lesson", lid, n),
                    at=str(when or ""),
                    source="lessons",
                    kind="mistake",
                    target=str(e["component"]),
                    evidence=f"lesson {lid}: {e['mistake'][:160]}",
                    session=(e.get("sessions") or [""])[
                        min(n, len(e.get("sessions") or [""])) - 1
                    ],
                    severity=SEVERITY["mistake"],
                )
            )
    return out


def _recent_files(folder: Path, pattern: str, days: int, today: dt.date) -> list[Path]:
    cutoff = today - dt.timedelta(days=days)
    out = []
    for path in sorted(folder.glob(pattern)):
        try:
            if dt.date.fromisoformat(path.stem[:10]) >= cutoff:
                out.append(path)
        except ValueError:
            continue
    return out


def from_gate(paths: HubPaths, days: int, today: dt.date) -> list[Event]:
    """MCP gate refusals (write blocked, breaker open, throttled)."""
    folder = paths.home / ".mcp" / "gate" / "audit"
    out = []
    for path in _recent_files(folder, "*.jsonl", days, today):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if '"call"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            sev = GATE_REFUSALS.get(str(e.get("decision")))
            if e.get("event") != "call" or sev is None:
                continue
            out.append(
                Event(
                    id=_eid("gate", e.get("hash") or line),
                    at=str(e.get("ts", ""))[:19],
                    source="gate",
                    kind="refusal",
                    target=f"mcp:{e.get('server', '?')}",
                    evidence=(
                        f"{e.get('decision')} {e.get('tool', '')} "
                        f"({e.get('env', '?')}, {e.get('client', '?')}) "
                        f"{e.get('note', '')}"
                    ).strip(),
                    session=str(e.get("session", "")),
                    severity=sev,
                )
            )
    return out


def from_prod_audit(paths: HubPaths) -> list[Event]:
    """Refusals the prod read-only proxies logged (rewrites are not refusals)."""
    path = paths.home / ".mcp" / "prod-audit.log"
    out: list[Event] = []
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        reason = e.get("refused") or e.get("blocked") or e.get("denied")
        if not reason:
            continue
        out.append(
            Event(
                id=_eid("prod-audit", line),
                at=str(e.get("ts", ""))[:19],
                source="prod-audit",
                kind="refusal",
                target=f"mcp:fmp-{e.get('server', '?')}",
                evidence=(
                    f"{e.get('layer', '')} {e.get('tool', '')}: {str(reason)[:120]}"
                ),
                severity=2,
            )
        )
    return out


def from_corrections(paths: HubPaths, days: int, today: dt.date) -> list[Event]:
    """Developer corrections in prompts the handoff hook kept (text is not copied)."""
    folder = paths.home / ".local" / "share" / "context-handoff" / ".state"
    out: list[Event] = []
    if not folder.is_dir():
        return out
    cutoff = dt.datetime.combine(today - dt.timedelta(days=days), dt.time())
    for path in sorted(folder.glob("*.json")):
        mtime = clock.local_at(path.stat().st_mtime)
        if mtime < cutoff:
            continue
        prompts = _json(path, {}).get("prompts") or []
        for n, prompt in enumerate(prompts):
            match = CORRECTION_RE.search(str(prompt))
            if match:
                out.append(
                    Event(
                        id=_eid("correction", path.stem, n),
                        at=mtime.isoformat(timespec="seconds"),
                        source="handoff",
                        kind="correction",
                        target="rules",
                        evidence=f"prompt {n + 1} matched '{match.group(0).lower()}'",
                        session=path.stem,
                        severity=SEVERITY["correction"],
                    )
                )
    return out


def from_evolve(paths: HubPaths, days: int, today: dt.date) -> list[Event]:
    """Failed evolve probes (the daily self-checks)."""
    out = []
    for path in _recent_files(
        paths.agents_dir / "evolve" / "runs", "*.json", days, today
    ):
        run = _json(path, {})
        for probe in run.get("probes", []):
            if probe.get("status") in ("pass", "skip", "skipped"):
                continue
            out.append(
                Event(
                    id=_eid("evolve", path.stem, probe.get("name")),
                    at=str(run.get("at", path.stem)),
                    source="evolve",
                    kind="failure",
                    target=f"tool:{probe.get('name', '?')}",
                    evidence=f"probe {probe.get('status')} exit {probe.get('exit')}",
                    severity=SEVERITY["failure"],
                )
            )
    return out


def from_components(paths: HubPaths, today: dt.date) -> list[Event]:
    from workgraph.agents import components

    return [
        Event(
            id=_eid("stale", s.name, s.ref, today.isoformat()),
            at=today.isoformat(),
            source="components",
            kind="stale",
            target=f"skill:{s.name}",
            evidence="; ".join(s.reasons)[:200],
            severity=SEVERITY["stale"],
        )
        for s in components.stale(paths)
    ]


def collect(
    paths: HubPaths, today: dt.date | None = None
) -> tuple[int, dict[str, int]]:
    """Run every adapter; append new events. Returns (added, added per source)."""
    today = today or clock.today()
    days = int(config(paths)["window_days"])
    adapters: tuple[Callable[[], list[Event]], ...] = (
        lambda: from_lessons(paths),
        lambda: from_gate(paths, days, today),
        lambda: from_prod_audit(paths),
        lambda: from_corrections(paths, days, today),
        lambda: from_evolve(paths, days, today),
        lambda: from_components(paths, today),
    )
    seen = {e.id for e in load_events(paths)}
    new: list[Event] = []
    for adapter in adapters:
        try:
            batch = adapter()
        except (OSError, ValueError):
            continue
        for event in batch:
            if event.id not in seen:
                seen.add(event.id)
                new.append(event)
    if new:
        path = root(paths) / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        append_text(
            path,
            "".join(json.dumps(asdict(event), sort_keys=True) + "\n" for event in new),
        )
    per: dict[str, int] = {}
    for event in new:
        per[event.source] = per.get(event.source, 0) + 1
    return len(new), per


# ---------------------------------------------------------------- scoring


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


# ---------------------------------------------------------------- apply / watch


def check_command(
    target: str, cfg: dict[str, Any], paths: HubPaths | None = None
) -> str:
    name = target.partition(":")[2]
    skill = (
        (paths.skills_dir if paths else Path("~/.agents/skills")) / name / "SKILL.md"
    )
    for prefix, cmd in sorted(cfg["checks"].items(), key=lambda kv: -len(kv[0])):
        if target.startswith(prefix):
            return (
                str(cmd)
                .replace("{name}", name)
                .replace("{path}", shlex.quote(str(skill)))
            )
    return ""


def run_check(cmd: str) -> tuple[bool, str]:
    """Run a configured check as an argv (no shell); pass = exit 0."""
    argv = [os.path.expanduser(a) for a in shlex.split(cmd)]
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "check timed out"
    except OSError as exc:
        return False, f"check could not start: {exc}"
    return out.returncode == 0, (out.stdout + out.stderr).strip()[-300:]


def _watches(paths: HubPaths) -> list[dict[str, Any]]:
    return list(_json(root(paths) / "watches.json", []))


def candidates(
    paths: HubPaths, cfg: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Pending lessons with their tier and check (what apply would consider)."""
    from workgraph.agents import lessons as les

    cfg = cfg or config(paths)
    out = []
    for lid, e in les.list_lessons(paths, "pending"):
        target = str(e["component"])
        out.append(
            {
                "lesson": lid,
                "target": target,
                "tier": tier(target, cfg),
                "check": check_command(target, cfg, paths),
                "count": int(e.get("count", 1)),
                "rolled_back": int(e.get("rolled_back", 0)),
                "mistake": str(e["mistake"])[:120],
            }
        )
    return out


def apply(
    paths: HubPaths,
    *,
    autonomy: str | None = None,
    dry_run: bool = False,
    now: dt.datetime | None = None,
) -> list[dict[str, Any]]:
    """Promote pending lessons of the tiers the autonomy allows; verify each.

    T2 never applies here. A lesson that was rolled back before is not tried
    again automatically. Returns one row per attempt with its outcome.
    """
    from workgraph.agents import lessons as les

    cfg = config(paths)
    level = autonomy or cfg["autonomy"]
    allowed = {"none": set(), "t0": {"T0"}, "t1": {"T0", "T1"}}[level]
    now = now or clock.local()
    rows: list[dict[str, Any]] = []
    watches = _watches(paths)
    for cand in candidates(paths, cfg):
        if len([r for r in rows if r["outcome"] == "applied"]) >= int(
            cfg["max_apply_per_run"]
        ):
            break
        if cand["tier"] not in allowed or cand["rolled_back"]:
            continue
        row = dict(cand)
        if not cand["check"]:
            row["outcome"] = "skipped: no check configured (no check, no change)"
            rows.append(row)
            continue
        target_file = les._target(paths, cand["target"])
        if not target_file.is_file():
            row["outcome"] = f"skipped: {paths.display(target_file)} missing"
            rows.append(row)
            continue
        if dry_run:
            row["outcome"] = "would apply"
            rows.append(row)
            continue
        ctx = SyncContext(paths)
        les.promote_lesson(ctx, cand["lesson"])
        ok, out = run_check(cand["check"])
        if not ok:
            les.unapply_lesson(SyncContext(paths), cand["lesson"])
            row["outcome"] = f"rolled back: check failed ({out[-120:]})"
        else:
            row["outcome"] = "applied"
            watches.append(
                {
                    "lesson": cand["lesson"],
                    "target": cand["target"],
                    "tier": cand["tier"],
                    "applied_at": now.isoformat(timespec="seconds"),
                    "count_at_apply": cand["count"],
                    "check": cand["check"],
                    "verdict": "watching",
                }
            )
        rows.append(row)
    if not dry_run:
        _write_json(root(paths) / "watches.json", watches)
    return rows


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


# ---------------------------------------------------------------- digest / scorecard


def digest(paths: HubPaths, now: dt.datetime | None = None) -> str:
    cfg = config(paths)
    clusters = score(paths, now)
    t2 = [c for c in clusters if c.tier == "T2"][: int(cfg["digest_size"])]
    escalated = [w for w in _watches(paths) if w.get("verdict") == "escalate"]
    waiting = [c for c in candidates(paths, cfg) if c["tier"] != "T2"]
    lines = [
        f"# Feedback digest ({(now or clock.local()).date().isoformat()})",
        "",
        f"Autonomy: `{cfg['autonomy']}`. Decide the items below; the loop handles "
        "the rest (`workgraph agents feedback status`).",
        "",
    ]
    lines += [f"## Top {len(t2)} for a human (rules, hooks, MCP)", ""]
    for n, c in enumerate(t2, 1):
        kinds = ", ".join(f"{k} {v}" for k, v in sorted(c.kinds.items()))
        lines.append(
            f"{n}. `{c.target}` score {c.score} ({kinds}; {c.sessions} session(s)) "
            f"last {c.last[:10]}: {c.example[:140]}"
        )
    if not t2:
        lines.append("Nothing.")
    lines += [
        "",
        f"## Applied changes that did not stop the mistake ({len(escalated)})",
        "",
    ]
    lines += [
        f"- lesson `{w['lesson']}` on `{w['target']}` (applied {w['applied_at'][:10]})"
        for w in escalated
    ] or ["Nothing."]
    lines += ["", f"## Waiting for autonomy ({len(waiting)} T0/T1 lesson(s))", ""]
    if cfg["autonomy"] == "none" and waiting:
        with_check = sum(1 for c in waiting if c["check"])
        lines.append(
            f"{with_check} have a check and would apply at `t0`/`t1`: "
            "`workgraph agents feedback config --autonomy t0`."
        )
    else:
        lines.append(
            "Nothing waits."
            if not waiting
            else "Applied by the loop when checks exist."
        )
    return "\n".join(lines) + "\n"


def scorecard(paths: HubPaths, now: dt.datetime | None = None) -> dict[str, Any]:
    """Loop health: is feedback turning into improvements, and do they hold?"""
    from workgraph.agents import components
    from workgraph.agents import lessons as les

    now = (now or clock.local()).replace(tzinfo=None)
    week = now - dt.timedelta(days=7)
    events = load_events(paths)
    never = dt.datetime.min  # noqa: DTZ901 - sentinel compared with naive stamps
    recent = [e for e in events if (_when(e.at) or never) >= week]
    pending = les.list_lessons(paths, "pending")
    oldest = min((str(e.get("first_seen", "")) for _, e in pending), default="")
    watches = _watches(paths)
    judged = [
        w for w in watches if w.get("verdict") in ("keep", "escalate", "rolled-back")
    ]
    lags = []
    ledger = dict(les.list_lessons(paths))
    for w in watches:
        first = _when(str(ledger.get(w["lesson"], {}).get("first_seen", "")))
        applied = _when(w["applied_at"])
        if first and applied and w.get("by") != "human":
            lags.append((applied - first).days)
    cfg = config(paths)
    cands = [c for c in candidates(paths, cfg) if c["tier"] != "T2"]
    sessions = {e.session for e in recent if e.session}
    try:
        harvest = components.stats(paths)
    except (OSError, ValueError):
        harvest = {}
    card = {
        "at": now.isoformat(timespec="seconds"),
        "autonomy": cfg["autonomy"],
        "events_7d": {k: sum(1 for e in recent if e.kind == k) for k in KINDS},
        "corrections_per_session_7d": round(
            sum(1 for e in recent if e.kind == "correction") / max(len(sessions), 1), 2
        ),
        "lessons_pending": len(pending),
        "oldest_pending_lesson": oldest,
        "applied_watched": len(watches),
        "kept": sum(1 for w in judged if w["verdict"] == "keep"),
        "recurred": sum(1 for w in judged if w["verdict"] != "keep"),
        "recurrence_rate": (
            round(sum(1 for w in judged if w["verdict"] != "keep") / len(judged), 2)
            if judged
            else None
        ),
        "signal_to_apply_days_median": sorted(lags)[len(lags) // 2] if lags else None,
        "check_coverage_t0_t1": (
            round(sum(1 for c in cands if c["check"]) / len(cands), 2)
            if cands
            else None
        ),
        "harvest_coverage": "{}/{}".format(
            harvest.get("closed_harvested", 0), harvest.get("closed_with_files", 0)
        ),
    }
    return card


def run(paths: HubPaths, now: dt.datetime | None = None) -> dict[str, Any]:
    """The whole loop once (what the scheduled job runs)."""
    added, per = collect(paths, (now or clock.local()).date())
    applied = apply(paths, now=now)
    judged = watch(paths, now)
    text = digest(paths, now)
    out = paths.agents_dir / "pending" / "feedback-digest.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    card = scorecard(paths, now)
    append_text(
        root(paths) / "scorecards.jsonl", json.dumps(card, sort_keys=True) + "\n"
    )
    return {
        "collected": added,
        "by_source": per,
        "applied": applied,
        "judged": judged,
        "digest": paths.display(out),
        "scorecard": card,
    }


def session_line(paths: HubPaths) -> str:
    """One line for the session block when the digest holds items."""
    path = paths.agents_dir / "pending" / "feedback-digest.md"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    top = len(re.findall(r"^\d+\. `", text, re.M))
    esc = len(re.findall(r"^- lesson `", text, re.M))
    if not top and not esc:
        return ""
    return (
        f"Feedback digest: {top} item(s) for a human, {esc} applied change(s) that did "
        f"not hold ({paths.display(path)})."
    )


# ---------------------------------------------------------------- CLI


def add_parser(asub: Any) -> None:
    fb = asub.add_parser(
        "feedback", help="Self-learning loop: signals -> fixes -> outcomes"
    )
    fsub = fb.add_subparsers(dest="feedback_command", required=True)
    for name, text in (
        ("collect", "Add new signals to the ledger"),
        ("top", "Targets ranked by score"),
        ("candidates", "Pending lessons with tier and check"),
        ("apply", "Apply allowed tiers now (uses configured autonomy)"),
        ("watch", "Judge applied changes whose window ended"),
        ("digest", "Print the human digest (--write saves it)"),
        ("scorecard", "Loop health numbers"),
        ("run", "The whole loop once (scheduled job)"),
        ("status", "Config, ledger size, last scorecard"),
        ("config", "Show or change settings"),
        ("rollback", "Roll back one applied lesson"),
    ):
        p = fsub.add_parser(name, help=text)
        p.add_argument("--json", action="store_true")
        if name == "top":
            p.add_argument("--tier", choices=["T0", "T1", "T2"])
            p.add_argument("--limit", type=int, default=15)
        if name == "apply":
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--autonomy", choices=AUTONOMY, help="Override for this run")
        if name == "digest":
            p.add_argument("--write", action="store_true")
        if name == "config":
            p.add_argument("--autonomy", choices=AUTONOMY)
            p.add_argument("--watch-days", type=int)
        if name == "rollback":
            p.add_argument("lesson")


def _print(data: Any, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, default=str) if as_json else text)


def cmd(args: argparse.Namespace, paths: HubPaths) -> int:
    sub = args.feedback_command
    as_json = bool(getattr(args, "json", False))
    if sub == "collect":
        added, per = collect(paths)
        _print(
            {"added": added, "by_source": per},
            as_json,
            f"added {added} event(s): {per or 'nothing new'}",
        )
    elif sub == "top":
        rows = [c for c in score(paths) if args.tier in (None, c.tier)][: args.limit]
        _print(
            [asdict(c) for c in rows],
            as_json,
            "\n".join(
                f"{c.score:7.2f} {c.tier} {c.target:40} {c.events:4} ev "
                f"{c.sessions:3} sess  {c.example[:60]}"
                for c in rows
            )
            or "no events",
        )
    elif sub == "candidates":
        cands = candidates(paths)
        _print(
            cands,
            as_json,
            "\n".join(
                f"{r['lesson']} {r['tier']} {r['target']:38} "
                f"check={'yes' if r['check'] else 'NO'}"
                for r in cands
            )
            or "no pending lessons",
        )
    elif sub == "apply":
        done = apply(paths, autonomy=args.autonomy, dry_run=args.dry_run)
        _print(
            done,
            as_json,
            "\n".join(f"{r['lesson']} {r['target']}: {r['outcome']}" for r in done)
            or "nothing to apply at autonomy "
            + str(args.autonomy or config(paths)["autonomy"]),
        )
    elif sub == "watch":
        judged = watch(paths)
        _print(
            judged,
            as_json,
            "\n".join(f"{w['lesson']} {w['target']}: {w['verdict']}" for w in judged)
            or "no verdict due",
        )
    elif sub == "digest":
        text = digest(paths)
        if args.write:
            out = paths.agents_dir / "pending" / "feedback-digest.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        _print({"digest": text}, as_json, text.rstrip())
    elif sub == "scorecard":
        card = scorecard(paths)
        _print(card, as_json, "\n".join(f"{k}: {v}" for k, v in card.items()))
    elif sub == "run":
        result = run(paths)
        _print(
            result,
            as_json,
            "\n".join(
                [
                    f"collected {result['collected']} {result['by_source']}",
                    "applied "
                    + str(sum(r["outcome"] == "applied" for r in result["applied"])),
                    f"judged {len(result['judged'])}",
                    f"digest {result['digest']}",
                ]
            ),
        )
    elif sub == "status":
        cfg = config(paths)
        cards = root(paths) / "scorecards.jsonl"
        last = (
            cards.read_text(encoding="utf-8").splitlines()[-1]
            if cards.is_file()
            else "{}"
        )
        data = {
            "config": cfg,
            "events": len(load_events(paths)),
            "watches": len(_watches(paths)),
            "last_scorecard": json.loads(last),
        }
        _print(data, as_json, json.dumps(data, indent=2, sort_keys=True))
    elif sub == "config":
        changes = {
            k: v
            for k, v in (("autonomy", args.autonomy), ("watch_days", args.watch_days))
            if v is not None
        }
        cfg = save_config(paths, changes) if changes else config(paths)
        _print(cfg, as_json, json.dumps(cfg, indent=2, sort_keys=True))
    elif sub == "rollback":
        from workgraph.agents import lessons as les

        target = les.unapply_lesson(SyncContext(paths), args.lesson)
        watches = _watches(paths)
        for w in watches:
            if w["lesson"] == args.lesson and w.get("verdict") == "watching":
                w["verdict"] = "rolled-back-manual"  # a human choice, not a recurrence
        _write_json(root(paths) / "watches.json", watches)
        print(
            f"lesson {args.lesson} back to pending; {paths.display(target)} re-rendered"
        )
    return 0

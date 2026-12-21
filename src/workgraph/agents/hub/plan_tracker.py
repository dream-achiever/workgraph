# SPDX-License-Identifier: Apache-2.0
"""Plan trackers: load, validate, check evidence in both directions (ADR-0073)."""

from __future__ import annotations

import datetime as dt
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from workgraph import clock
from workgraph.agents.hub.plan_evidence import run_check

TRACKER_NAME = "tracker.yaml"
STATUSES = ("done", "in-progress", "planned", "blocked", "dropped", "carried")
OPEN = ("in-progress", "planned", "blocked")
DEFAULT_MAX_AGE = 30


@dataclass
class Result:
    tracker: Path
    data: dict[str, Any]
    root: Path
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unverifiable: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)

    @property
    def version(self) -> str:
        return str(self.data.get("version") or "")

    @property
    def items(self) -> list[dict[str, Any]]:
        raw = self.data.get("items")
        return [i for i in raw if isinstance(i, dict)] if isinstance(raw, list) else []

    def to_json(self) -> dict[str, Any]:
        return {
            "tracker": str(self.tracker),
            "version": self.version,
            "ok": not self.errors,
            "errors": self.errors,
            "warnings": self.warnings,
            "unverifiable": self.unverifiable,
            "skipped": self.skipped,
            "stale": self.stale,
            "counts": {
                s: sum(1 for i in self.items if i.get("status") == s) for s in STATUSES
            },
        }


def repo_root(start: Path) -> Path:
    proc = subprocess.run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return Path(proc.stdout.strip()) if proc.returncode == 0 else start


def find_trackers(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_file() and p.name == TRACKER_NAME:
            out.append(p.resolve())
        elif p.is_dir():
            out.extend(sorted(t.resolve() for t in p.rglob(TRACKER_NAME)))
    return list(dict.fromkeys(out))


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: not a mapping")
    return data


def tracker_ids(paths: list[Path]) -> set[str]:
    """Every item id in the trackers under ``paths`` (unreadable ones skipped)."""
    ids: set[str] = set()
    for t in find_trackers(paths):
        try:
            items = load(t).get("items") or []
        except (OSError, ValueError, yaml.YAMLError):
            continue
        ids.update(str(i["id"]) for i in items if isinstance(i, dict) and i.get("id"))
    return ids


def _validate_item(item: dict[str, Any], seen: set[str], res: Result) -> None:
    iid = str(item.get("id") or "?")
    for key in ("id", "title", "status", "owner"):
        if not item.get(key):
            res.errors.append(f"{iid}: missing {key}")
    if iid in seen:
        res.errors.append(f"{iid}: duplicate id")
    seen.add(iid)
    status = item.get("status")
    if status not in STATUSES:
        res.errors.append(f"{iid}: status {status!r} not in {', '.join(STATUSES)}")
    if status == "blocked" and not item.get("blocked_by"):
        res.errors.append(f"{iid}: blocked needs blocked_by")
    if status in ("dropped", "carried") and not item.get("reason"):
        res.errors.append(f"{iid}: {status} needs reason")
    if status == "carried" and not item.get("carried_to"):
        res.errors.append(f"{iid}: carried needs carried_to")


def _check_evidence(
    item: dict[str, Any],
    res: Result,
    today: dt.date,
    max_age: int,
    tests: bool,
    strict: bool,
) -> None:
    iid, status = str(item.get("id") or "?"), item.get("status")
    checks = item.get("evidence") or []
    if not isinstance(checks, list):
        res.errors.append(f"{iid}: evidence must be a list")
        return
    if not checks:
        if status in ("dropped", "carried"):
            return
        if not item.get("manual_evidence") or not item.get("verified"):
            res.errors.append(
                f"{iid}: no evidence checks, so manual_evidence and verified "
                "are required"
            )
            return
        try:
            age = (today - dt.date.fromisoformat(str(item["verified"]))).days
        except ValueError:
            res.errors.append(f"{iid}: verified must be a date (YYYY-MM-DD)")
            return
        if age > max_age:
            msg = f"{iid}: manual evidence last verified {age} days ago; re-verify"
            (res.errors if strict else res.warnings).append(msg)
        return
    outcomes = [run_check(c, res.root, tests=tests) for c in checks]
    failed = [d for o, d in outcomes if o == "fail"]
    unknown = [d for o, d in outcomes if o == "unverifiable"]
    res.skipped += [f"{iid}: {d}" for o, d in outcomes if o == "skipped"]
    for d in unknown:
        (res.errors if strict else res.unverifiable).append(f"{iid}: {d}")
    if status == "done" and failed:
        res.errors.append(f"{iid}: marked done but evidence fails: {'; '.join(failed)}")
    decided = [o for o, _ in outcomes if o in ("pass", "fail")]
    if status in OPEN and decided and not failed and not unknown:
        res.stale.append(iid)
        res.errors.append(
            f"{iid}: evidence passes but status is {status}; mark it done or "
            "tighten the check"
        )


def validate(
    tracker: Path,
    *,
    today: dt.date | None = None,
    tests: bool = False,
    strict: bool = False,
    root: Path | None = None,
) -> Result:
    today = today or clock.today()
    try:
        data = load(tracker)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        res = Result(tracker, {}, root or tracker.parent)
        res.errors.append(f"cannot read tracker: {exc}")
        return res
    res = Result(tracker, data, root or repo_root(tracker.parent))
    if not data.get("version"):
        res.errors.append("tracker: missing version")
    if data.get("state", "open") not in ("open", "frozen"):
        res.errors.append("tracker: state must be open or frozen")
    raw = data.get("items")
    if not isinstance(raw, list) or not raw:
        res.errors.append("tracker: items must be a non-empty list")
        return res
    max_age = int(data.get("max_age_days") or DEFAULT_MAX_AGE)
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            res.errors.append(f"tracker: item {item!r} is not a mapping")
            continue
        _validate_item(item, seen, res)
        _check_evidence(item, res, today, max_age, tests, strict)
    open_ids = [str(i.get("id")) for i in res.items if i.get("status") in OPEN]
    if data.get("state") == "frozen" and open_ids:
        res.errors.append(
            f"tracker: frozen but open items remain: {', '.join(open_ids)}"
        )
    return res


def freeze_blockers(res: Result) -> list[str]:
    """Why this plan version cannot be frozen ([] means it can)."""
    blockers = [
        f"{i.get('id')} is {i.get('status')}"
        for i in res.items
        if i.get("status") in OPEN
    ]
    return blockers + [f"error: {e}" for e in res.errors]

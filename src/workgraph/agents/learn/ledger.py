# SPDX-License-Identifier: Apache-2.0
"""The learn ledger: one row per (source, commit), with a decision.

Stored in ``~/.agents/learn/ledger.json`` (written atomically). A row starts as
``new``; a person or agent decides it with ``learn decide``. ``adopted`` and
``planned`` must name a plan item (or ADR) so ``learn check`` can prove the
item exists in the plan.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

from workgraph.agents.context import HubPaths
from workgraph.agents.learn.config import state_dir

STATUSES = {
    "new": "not decided yet",
    "adopted": "workgraph already does this (name the feature/ADR as item)",
    "planned": "a plan item now covers it (name the item)",
    "site-specific": "only makes sense on this site/company; stays with the user",
    "duplicate": "same change as another commit (name it with --of)",
    "skipped": "no product signal (merge noise, typo, data refresh)",
}
NEEDS_ITEM = frozenset({"adopted", "planned"})


def ledger_path(paths: HubPaths) -> Path:
    return state_dir(paths) / "ledger.json"


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load(paths: HubPaths) -> dict[str, dict[str, dict[str, Any]]]:
    """``{source: {sha: row}}``."""
    path = ledger_path(paths)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    sources = data.get("sources", {}) if isinstance(data, dict) else {}
    if not isinstance(sources, dict):
        raise ValueError(f"{path}: 'sources' must be an object")
    return sources


def save(paths: HubPaths, ledger: dict[str, dict[str, dict[str, Any]]]) -> Path:
    path = ledger_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    body = {"version": 1, "sources": ledger}
    tmp.write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def rows(
    ledger: dict[str, dict[str, dict[str, Any]]],
    source: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    out = [
        row
        for name, entries in ledger.items()
        if source in (None, name)
        for row in entries.values()
        if status in (None, row.get("status"))
    ]
    return sorted(out, key=lambda r: (r.get("source", ""), r.get("date", ""), r["sha"]))


def find(
    ledger: dict[str, dict[str, dict[str, Any]]], ref: str, source: str | None = None
) -> list[dict[str, Any]]:
    """Rows whose sha starts with ``ref`` (at least 7 characters)."""
    if len(ref) < 7:
        raise ValueError("give at least 7 characters of the commit sha")
    return [r for r in rows(ledger, source) if r["sha"].startswith(ref.lower())]


def decide(
    paths: HubPaths,
    refs: list[str],
    status: str,
    *,
    item: str = "",
    note: str = "",
    of: str = "",
    by: str = "",
    source: str | None = None,
) -> list[dict[str, Any]]:
    """Record one decision for each ref; all or nothing."""
    if status not in STATUSES or status == "new":
        raise ValueError(
            f"status must be one of {', '.join(s for s in STATUSES if s != 'new')}"
        )
    if status in NEEDS_ITEM and not item:
        raise ValueError(
            f"'{status}' needs --item (plan item or ADR id, e.g. E10 or ADR-0063)"
        )
    if status == "duplicate" and not of:
        raise ValueError("'duplicate' needs --of SHA")
    if status in ("site-specific", "skipped") and not note:
        raise ValueError(f"'{status}' needs --note saying why")
    ledger = load(paths)
    chosen: list[dict[str, Any]] = []
    for ref in refs:
        hits = find(ledger, ref, source)
        if not hits:
            raise ValueError(
                f"{ref}: not in the ledger (run `workgraph agents learn scan`)"
            )
        if len({(h["source"], h["sha"]) for h in hits}) > 1 and source is None:
            names = ", ".join(sorted({h["source"] for h in hits}))
            raise ValueError(f"{ref}: in several sources ({names}); add --source")
        chosen.append(hits[0])
    if of:
        target = find(ledger, of, source)
        if not target:
            raise ValueError(f"--of {of}: not in the ledger")
        of = target[0]["sha"]
    stamp = now_iso()
    for row in chosen:
        row.update(
            status=status,
            item=item,
            note=note,
            duplicate_of=of,
            decided_by=by or os.environ.get("WORKGRAPH_AGENT", "") or "unknown",
            decided_at=stamp,
        )
        ledger[row["source"]][row["sha"]] = row
    save(paths, ledger)
    return chosen
